"""Native Colab Terminal panel — declarative component using flet_terminal.

Panel state (tabs, active tab, status) is an @ft.observable model
(`TerminalPanelState`); the `TerminalPanel` component re-renders
reactively on every change.

Architecture notes (v2.0.1):

* Each terminal tab's Colab WebSocket is owned by `TerminalEntry` and created
  by the PANEL — not by the widget host component. The socket therefore
  survives tab switches, widget remounts, and session-screen re-renders.
* Every stdout chunk is mirrored into a per-tab scrollback ring buffer. When
  the terminal widget remounts (Dart side fires a `mount` event whenever the
  xterm view is recreated) the buffer is replayed so no content is lost —
  this is what fixed "switching tabs loses terminal content".
* Clients reconnect automatically with exponential backoff after drops
  (app backgrounded, network blip), and can be force-reconnected from the
  app lifecycle hook via `app_state.terminal_reconnect`.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections import deque
from collections.abc import Callable

import flet as ft
from flet_terminal import (
    Terminal,
    TerminalCursorType,
    TerminalKey,
    TerminalStyle,
    TerminalTheme,
)

from components.native_ad import pooled_native_ad
from core import tokens
from core.markdown_safe import safe_markdown
from core.state import state as app_state
from core.theme import AppColors, is_light_theme
from state import ServiceCtx

logger = logging.getLogger("colab")


def _color(value: str) -> str:
    """Normalize a 6-digit hex color to xterm.dart's AARRGGBB form."""
    if value.startswith("#") and len(value) == 7:
        return f"#FF{value[1:]}"
    return value


def _theme(
    *,
    background: str,
    foreground: str,
    cursor: str,
    selection: str,
    black: str,
    red: str,
    green: str,
    yellow: str,
    blue: str,
    magenta: str,
    cyan: str,
    white: str,
) -> TerminalTheme:
    return TerminalTheme(
        cursor=_color(cursor),
        selection=_color(selection),
        foreground=_color(foreground),
        background=_color(background),
        black=_color(black),
        red=_color(red),
        green=_color(green),
        yellow=_color(yellow),
        blue=_color(blue),
        magenta=_color(magenta),
        cyan=_color(cyan),
        white=_color(white),
        bright_black=_color(black),
        bright_red=_color(red),
        bright_green=_color(green),
        bright_yellow=_color(yellow),
        bright_blue=_color(blue),
        bright_magenta=_color(magenta),
        bright_cyan=_color(cyan),
        bright_white=_color(white),
        search_hit_background="#FFFFFF2B",
        search_hit_background_current="#FF31FF26",
        search_hit_foreground="#FF000000",
    )


TERMINAL_THEMES: dict[str, TerminalTheme] = {
    "Dracula": _theme(
        background="#1E1F29",
        foreground="#F8F8F2",
        cursor="#FF79C6",
        selection="#44475A",
        black="#21222C",
        red="#FF5555",
        green="#50FA7B",
        yellow="#F1FA8C",
        blue="#BD93F9",
        magenta="#FF79C6",
        cyan="#8BE9FD",
        white="#F8F8F2",
    ),
    "JetBrains Dark": _theme(
        background="#1E1E2E",
        foreground="#CDD6F4",
        cursor="#F5E0DC",
        selection="#585B70",
        black="#45475A",
        red="#F38BA8",
        green="#A6E3A1",
        yellow="#F9E2AF",
        blue="#89B4FA",
        magenta="#F5C2E7",
        cyan="#94E2D5",
        white="#BAC2DE",
    ),
    "Matrix Green": _theme(
        background="#0D1117",
        foreground="#00FF66",
        cursor="#00FF66",
        selection="#163320",
        black="#0D1117",
        red="#FF5555",
        green="#00FF66",
        yellow="#FFFF00",
        blue="#0088FF",
        magenta="#FF00FF",
        cyan="#00FFFF",
        white="#FFFFFF",
    ),
    "Colab Light": _theme(
        background="#FFFFFF",
        foreground="#1F2430",
        cursor="#F97316",
        selection="#D6E4F0",
        black="#1F2430",
        red="#D93025",
        green="#188038",
        yellow="#B26A00",
        blue="#1A73E8",
        magenta="#C2185B",
        cyan="#00838F",
        white="#E8EAED",
    ),
}

_EXTRA_KEYS: tuple[tuple[str, TerminalKey | str], ...] = (
    ("ESC", TerminalKey.ESCAPE),
    ("TAB", TerminalKey.TAB),
    ("↑", TerminalKey.ARROW_UP),
    ("↓", TerminalKey.ARROW_DOWN),
    ("←", TerminalKey.ARROW_LEFT),
    ("→", TerminalKey.ARROW_RIGHT),
    ("-", "-"),
    ("/", "/"),
    ("|", "|"),
    ("~", "~"),
    ("^", "^"),
)

# Scrollback ring buffer kept per tab in Python so content can be replayed
# when the Dart xterm widget is recreated (tab switch, remount). Roughly
# 2000 chunks ⇒ several screens of output on a busy shell.
_SCROLLBACK_CHUNKS = 2000

# Live per-session bridges, published by TerminalPanel on every render and read
# by the assistant, which holds no component handle. Keyed by session name.
_SESSION_BRIDGES: dict[str, dict] = {}


def read_terminal_scrollback(session_name: str, lines: int = 60) -> str:
    """Recent terminal output for a session, as text.

    Decodes the per-tab UTF-8 scrollback ring buffers. Returns "" when the
    session has no terminal open.
    """
    bridges = _SESSION_BRIDGES.get(session_name)
    if not bridges:
        return ""
    reader = bridges.get("read_scrollback")
    if reader is None:
        return ""
    try:
        return reader(lines) or ""
    except Exception:
        logger.debug("terminal scrollback read failed", exc_info=True)
        return ""


def _compact_btn_style() -> ft.ButtonStyle:
    """Snug toolbar buttons — no Material 48dp minimum tap box."""
    return ft.ButtonStyle(
        padding=2,
        visual_density=ft.VisualDensity.COMPACT,
    )


def _active_theme_name(page: ft.Page | None = None) -> str:
    """Terminal theme that follows the app's light/dark mode."""
    return "Colab Light" if is_light_theme(page) else "JetBrains Dark"


async def _get_terminal_session(colab_service, session_name: str):
    """Retrieve endpoint, url, and token for session_name from Colab's store."""
    try:

        def _get():
            from services.colab.session_ops import _cli_state, load_session_fresh

            st = _cli_state()
            s = load_session_fresh(st, session_name)
            if not s:
                all_names = list(st.store.list().keys())
                logger.error(
                    "Session '%s' not found. Available: %s",
                    session_name,
                    all_names or "(none)",
                )
                return None
            return {
                "name": s.name,
                "url": s.url,
                "endpoint": s.endpoint,
                "token": s.token,
            }

        return await asyncio.to_thread(_get)
    except Exception:
        logger.exception("Failed to get session data")
        return None


@ft.observable
class TerminalEntry:
    """One terminal tab: its widget, WebSocket client, and readiness."""

    def __init__(self, tid: int):
        self.id = tid
        # Built during render by _TerminalHost — see that component's
        # docstring for why it must NOT be constructed in an async task.
        self.mt: Terminal | None = None
        self.client = None
        self.ready = False
        self.mounted = False
        self.focused_once = False
        self._pending: deque[str] = deque()
        self._pending_lock = threading.Lock()
        # Ring buffer of every stdout chunk (bytes) — replayed into the
        # Terminal once it mounts so early output is never lost.
        self.scrollback: deque[bytes] = deque(maxlen=_SCROLLBACK_CHUNKS)


@ft.observable
class TerminalPanelState:
    """Observable state driving the whole panel UI."""

    def __init__(self):
        self.terminals: list = []
        self.active_id = 1
        self.next_id = 1
        self.status = "Ready"
        self.status_ok = False
        self.connecting = False
        # Active terminal settings (drive the FAB menu; session/session_sync
        # bumps terminal_settings_rev after a change so checkmarks refresh).
        self.theme = "JetBrains Dark"
        self.zoom = 11.0
        # Sticky on-screen modifiers (flet-terminal 0.5.x client-writable fields).
        self.ctrl = False
        self.alt = False


def _make_entry_handlers(
    entry: TerminalEntry,
    ps: TerminalPanelState,
    page,
    colab_service,
    session_name: str,
    snack,
):
    """Build the per-tab WS callbacks. Called once, at WebSocket-creation time."""
    logger_ = logger

    def _safe_run_task(task_fn, *args):
        try:
            if getattr(page, "session", None) or getattr(page, "_session", None):
                page.run_task(task_fn, *args)
        except RuntimeError:
            logger_.exception("run_task failed")

    async def _connect():
        # If this tab already has a PTY (client with a term_name) that merely
        # died with the app session (VM restart, backgrounded socket), re-
        # attach to the SAME shell instead of minting a new PTY — otherwise
        # every resume spawns a fresh shell per tab (the 2,3,4,5,6 flood).
        existing = entry.client
        if (
            existing is not None
            and getattr(existing, "term_name", None)
            and not existing.alive
        ):
            if ps.active_id == entry.id:
                ps.status = f"Reconnecting Terminal {entry.id}…"
                ps.status_ok = False
                ps.connecting = True
            ok = await existing.reconnect()
            if ok:
                entry.ready = True
                return
            # reconnect() failed (PTY gone): fall through and mint a fresh one.
            entry.client = None

        session_info = await _get_terminal_session(colab_service, session_name)
        if not session_info:
            ps.status = "Session not found."
            ps.status_ok = False
            if snack:
                snack("Session not found in store.")
            return

        if ps.active_id == entry.id:
            ps.status = f"Connecting Terminal {entry.id}…"
            ps.status_ok = False
            ps.connecting = True
        try:
            client = colab_service.get_terminal_client(
                session_info["url"],
                session_info["token"],
                _on_stdout,
                _on_status,
                session_name=session_name,
            )
            entry.client = client

            await client.connect()
            entry.ready = True

            if entry.client:
                # Colab PTYs open in /root; move to the shared data dir.
                _safe_run_task(entry.client.send_input, "cd /content\r\n")

        except Exception as ex:
            # A 404 from POST /api/terminals usually means the cached
            # runtime-proxy token expired (they live for hours, not the
            # lifetime of the assignment). Re-mint it and retry once before
            # surfacing the failure.
            status = getattr(getattr(ex, "response", None), "status_code", None)
            healed = False
            if status == 404:
                try:
                    healed = await colab_service.refresh_session_token(
                        session_name, app_state.auth_method
                    )
                except Exception:
                    logger_.debug(
                        "token heal failed for %s", session_name, exc_info=True
                    )
            if healed:
                try:
                    session_info = await _get_terminal_session(
                        colab_service, session_name
                    )
                    if session_info:
                        client = colab_service.get_terminal_client(
                            session_info["url"],
                            session_info["token"],
                            _on_stdout,
                            _on_status,
                            session_name=session_name,
                        )
                        entry.client = client
                        await client.connect()
                        entry.ready = True
                        if entry.client:
                            _safe_run_task(entry.client.send_input, "cd /content\r\n")
                        logger_.info(
                            "Terminal %s connected after token refresh.",
                            entry.id,
                        )
                        return
                except Exception:
                    logger_.exception(
                        "Terminal %s retry after token refresh failed", entry.id
                    )
            logger_.exception("Terminal %s init failed", entry.id)
            if ps.active_id == entry.id:
                ps.status = f"Error: {ex}"
                ps.status_ok = False
                ps.connecting = False
            if snack:
                snack(f"Terminal {entry.id} error: {ex}")

    def _on_stdout(text: str):
        # Mirror into the ring buffer first — this is what survives widget
        # remounts and tab switches.
        data = text.encode("utf-8", errors="ignore")
        with entry._pending_lock:
            entry.scrollback.append(data)
            if not entry.mounted:
                entry._pending.append(text)
                return
        mt = entry.mt
        if mt is not None:
            _safe_run_task(mt.write, text)

    def _on_status(msg: str, ok: bool):
        if ps.active_id == entry.id:
            ps.status = msg
            ps.status_ok = ok
            ps.connecting = not ok

    async def _flush_pending():
        """Drain output buffered before the Terminal widget mounted."""
        while True:
            # Both the emptiness check and the mounted flag live under the
            # same lock: a producer either appends while mounted is False (and
            # this loop sees it) or sees mounted True and schedules directly.
            with entry._pending_lock:
                if not entry._pending:
                    entry.mounted = True
                    break
                chunk = entry._pending.popleft()
            mt = entry.mt
            if mt is None:
                with entry._pending_lock:
                    entry._pending.appendleft(chunk)
                break
            try:
                await mt.write(chunk)
            except Exception:
                logger_.debug("Terminal write failed", exc_info=True)
                with entry._pending_lock:
                    entry._pending.appendleft(chunk)
                break

    def _on_bytes(payload: bytes | str):
        if entry.client:
            data = (
                payload
                if isinstance(payload, bytes)
                else payload.encode("utf-8", errors="ignore")
            )
            _safe_run_task(entry.client.send_input, data)

    def _on_output(ev):
        payload = getattr(ev, "data", "")
        if isinstance(payload, str) and payload:
            _on_bytes(payload)

    def _on_resize(ev):
        if entry.client:
            try:
                _safe_run_task(
                    entry.client.set_size,
                    int(getattr(ev, "height", 0) or 0),
                    int(getattr(ev, "width", 0) or 0),
                )
            except Exception:
                logger_.exception("Error handling terminal resize")

    def _on_modifier_reset(ev=None):
        ps.ctrl = False
        ps.alt = False

    return {
        "connect": _connect,
        "on_stdout": _on_stdout,
        "on_status": _on_status,
        "on_bytes": _on_bytes,
        "on_output": _on_output,
        "on_resize": _on_resize,
        "on_modifier_reset": _on_modifier_reset,
        "flush_pending": _flush_pending,
    }


@ft.component
def _TerminalHost(
    entry: TerminalEntry,
    ps: TerminalPanelState,
    handlers: dict,
    focus_when_wired: bool = False,
) -> ft.Control:
    """Owns the Terminal widget and its extra-keys bar for one tab.

    Flet-terminal 0.5 is a 1:1 xterm.dart wrapper: the app composes the
    on-screen extra keys, themes and zoom itself. The Terminal is built during
    render (the upstream example pattern) so state changes update the same
    widget without clearing its buffer.
    """
    page = ft.context.page
    term = Terminal(
        max_lines=10000,
        theme=TERMINAL_THEMES.get(ps.theme, TERMINAL_THEMES["JetBrains Dark"]),
        text_style=TerminalStyle(
            font_family="JetBrains Mono",
            font_size=float(ps.zoom),
        ),
        cursor_type=TerminalCursorType.BLOCK,
        delete_detection=True,
        ctrl_active=bool(getattr(ps, "ctrl", False)),
        alt_active=bool(getattr(ps, "alt", False)),
        autofocus=False,
        expand=True,
        on_output=handlers.get("on_output"),
        on_resize=handlers.get("on_resize"),
        on_modifier_reset=handlers.get("on_modifier_reset"),
    )
    entry.mt = term

    def _on_mounted():
        page.run_task(handlers["flush_pending"])

    ft.use_effect(_on_mounted, [])

    def _focus_active():
        if not focus_when_wired or ps.active_id != entry.id:
            return
        if entry.focused_once:
            return
        try:
            if page.platform.is_mobile():
                return
        except Exception:
            return
        entry.focused_once = True
        try:
            page.run_task(term.focus)
        except RuntimeError:
            logger.debug("Initial terminal focus deferred")

    ft.use_effect(_focus_active, [ps.active_id, focus_when_wired])

    def _send_key(key: TerminalKey) -> None:
        try:
            page.run_task(term.key_input, key)
        except RuntimeError:
            logger.debug("Terminal key deferred", exc_info=True)

    def _send_text(text: str) -> None:
        try:
            page.run_task(term.text_input, text)
        except RuntimeError:
            logger.debug("Terminal text deferred", exc_info=True)

    def _toggle_mod(name: str) -> None:
        setattr(ps, name, not bool(getattr(ps, name, False)))

    def _mod_style(active: bool) -> ft.ButtonStyle:
        return ft.ButtonStyle(
            padding=ft.Padding(6, 0, 6, 0),
            bgcolor=ft.Colors.PRIMARY if active else ft.Colors.TRANSPARENT,
            color=ft.Colors.WHITE if active else ft.Colors.ON_SURFACE_VARIANT,
            visual_density=ft.VisualDensity.COMPACT,
            side=ft.BorderSide(width=0),
        )

    key_style = ft.ButtonStyle(
        padding=ft.Padding(6, 0, 6, 0),
        bgcolor=ft.Colors.TRANSPARENT,
        color=ft.Colors.ON_SURFACE_VARIANT,
        visual_density=ft.VisualDensity.COMPACT,
        side=ft.BorderSide(width=0),
    )
    keys: list[ft.Control] = [
        ft.TextButton(
            "CTRL",
            style=_mod_style(bool(getattr(ps, "ctrl", False))),
            on_click=lambda e: _toggle_mod("ctrl"),
        ),
        ft.TextButton(
            "ALT",
            style=_mod_style(bool(getattr(ps, "alt", False))),
            on_click=lambda e: _toggle_mod("alt"),
        ),
    ]
    for label, key in _EXTRA_KEYS:
        if isinstance(key, TerminalKey):
            keys.append(
                ft.TextButton(
                    label,
                    style=key_style,
                    on_click=lambda e, k=key: _send_key(k),
                )
            )
        else:
            keys.append(
                ft.TextButton(
                    label,
                    style=key_style,
                    on_click=lambda e, t=key: _send_text(t),
                )
            )
    extra_bar = ft.Container(
        content=ft.Row(
            controls=keys,
            spacing=tokens.SPACE_XXS,
            scroll=ft.ScrollMode.AUTO,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        padding=ft.Padding(tokens.SPACE_XS, 1, tokens.SPACE_XS, 1),
        bgcolor=ft.Colors.with_opacity(0.04, ft.Colors.ON_SURFACE),
    )

    return ft.Column(controls=[extra_bar, term], spacing=0, expand=True)


@ft.component
def TerminalPanel(
    ps: TerminalPanelState,
    session_name: str,
    colab_service,
    snack: Callable[[str], None] | None = None,
    register_actions: Callable[[dict], None] | None = None,
) -> ft.Control:
    """Multi-terminal panel with tab management, theming, and WS lifecycle.

    `ps` is passed as an observable argument so Flet auto-subscribes this
    component to it — any mutation re-renders the panel. The terminal color
    theme follows the app's light/dark mode.
    """
    page = ft.context.page

    # Read through the contexts rather than a new parameter: the panel already
    # resolves `snack` from the session that mounts it, and threading two more
    # kwargs through for one button would widen every call site.
    try:
        services_ctx = ft.use_context(ServiceCtx)
    except Exception:
        services_ctx = None

    def _active_entry():
        return next((t for t in ps.terminals if t.id == ps.active_id), None)

    # ── Terminal lifecycle (panel-owned WebSockets) ─────────────────────────
    async def _connect_entry(entry: TerminalEntry):
        await entry._handlers["connect"]()

    def _create_terminal():
        """Register a new terminal tab and start its WebSocket.

        Handlers are built synchronously here so the first render of
        _TerminalHost can wire them immediately; the socket connects from a
        task right after. The Terminal widget itself is built during render
        by _TerminalHost.
        """
        new_id = ps.next_id
        ps.next_id = new_id + 1
        ps.active_id = new_id
        entry = TerminalEntry(new_id)
        entry._handlers = _make_entry_handlers(
            entry, ps, page, colab_service, session_name, snack
        )
        ps.terminals.append(entry)
        ps.status = f"Opening Terminal {new_id}…"
        ps.status_ok = False
        ps.connecting = True
        page.run_task(entry._handlers["connect"])

    def _close_terminal(tid: int):
        idx = next((i for i, t in enumerate(ps.terminals) if t.id == tid), -1)
        if idx == -1:
            return
        entry = ps.terminals.pop(idx)
        if entry.client:
            try:
                entry.client.close()
            except Exception:
                logger.exception("Terminal client close failed")
        # Interstitial at the natural break (proot's close_session rule): the
        # shell closed, then the ad — the 60s global gap throttles repeats.
        ad_service = getattr(services_ctx, "ad_service", None)
        if ad_service is not None:
            page.run_task(ad_service.show_interstitial)
        if not ps.terminals:
            _create_terminal()
            return

        if ps.active_id == tid:
            new_idx = max(0, idx - 1)
            ps.active_id = ps.terminals[new_idx].id

    def _close_all_clients():
        for t in ps.terminals:
            if t.client:
                try:
                    t.client.close()
                except Exception:
                    logger.exception("Terminal client close failed")

    def _init_panel():
        _close_all_clients()
        for t in ps.terminals:
            t.mt = None  # widgets are owned per-panel-instance
        ps.terminals.clear()
        _create_terminal()

    async def _reconnect_dead():
        """Reconnect terminals whose sockets are no longer alive.

        Called from the app lifecycle resume hook — Colab's WS proxy closes
        idle sockets while the app is backgrounded but the PTY itself stays
        up, so ColabTerminalClient.reconnect() re-attaches to the same shell.
        """
        for entry in ps.terminals:
            client = entry.client
            if client is not None and not client.alive:
                logger.info("Reconnecting terminal %s on app resume", entry.id)
                await client.reconnect()

    async def _reconnect_active():
        """Manual reconnect for the active tab (top-bar / shortcut)."""
        entry = _active_entry()
        if entry is None:
            return
        if entry.client is None:
            ps.status = f"Connecting Terminal {entry.id}…"
            ps.connecting = True
            await entry._handlers["connect"]()
            return
        if entry.client.alive:
            if snack:
                snack(f"Terminal {entry.id} is already connected.")
            return
        ps.status = f"Reconnecting Terminal {entry.id}…"
        ps.connecting = True
        try:
            await entry.client.reconnect()
        except Exception as ex:
            logger.exception("Manual reconnect failed for terminal %s", entry.id)
            if snack:
                snack(f"Reconnect failed: {ex}", is_error=True)

    def _cycle_theme():
        names = list(TERMINAL_THEMES.keys())
        try:
            idx = names.index(ps.theme)
        except ValueError:
            idx = 0
        _set_theme(names[(idx + 1) % len(names)])

    def _refocus_terminal():
        """Return keyboard focus to the active terminal after a toolbar click.

        Desktop only — on mobile requestFocus pops the soft keyboard.
        """
        try:
            if page.platform.is_mobile():
                return
        except Exception:
            pass
        entry = _active_entry()
        if entry and entry.mt:
            try:
                page.run_task(entry.mt.focus)
            except RuntimeError:
                logger.debug("Terminal focus deferred (page not ready)")

    # ── Actions exposed to the SessionScreen FAB overflow menu ───────────────
    def _changed_settings():
        app_state.terminal_settings_rev += 1

    def _set_theme(name: str):
        ps.theme = name
        _changed_settings()

    def _zoom_in():
        ps.zoom = min(40.0, float(ps.zoom) + 1.0)
        _changed_settings()

    def _zoom_out():
        ps.zoom = max(6.0, float(ps.zoom) - 1.0)
        _changed_settings()

    def _zoom_reset():
        ps.zoom = 11.0
        _changed_settings()

    def _clear_terminal():
        entry = _active_entry()
        if entry and entry.client:
            # Ctrl+L: bash clears the screen and redraws the prompt at top.
            page.run_task(entry.client.send_input, b"\x0c")

    async def _copy_selection():
        entry = _active_entry()
        if not entry or not entry.mt:
            return
        try:
            text = await entry.mt.get_selection_text()
        except Exception as ex:
            logger.debug("Terminal selection read failed: %s", ex)
            text = None
        if not text:
            if snack:
                snack("Nothing selected — long-press or drag to select text.")
            return
        try:
            # One shared Clipboard service: constructing ft.Clipboard() per
            # copy auto-registers another instance on the page under Flet 1.0.
            await _clipboard().set(text)
            try:
                await entry.mt.clear_selection()
            except Exception:
                logger.debug("Terminal selection clear failed", exc_info=True)
            if snack:
                snack("📋 Copied to clipboard")
        except Exception as ex:
            if snack:
                snack(f"Copy failed: {ex}", is_error=True)

    async def _paste_clipboard():
        entry = _active_entry()
        if not entry or not entry.mt:
            return
        try:
            text = await _clipboard().get()
        except Exception as ex:
            if snack:
                snack(f"Paste failed: {ex}", is_error=True)
            return
        if text:
            await entry.mt.paste(text)

    def _clipboard() -> ft.Clipboard:
        """The single shared Clipboard instance (one construction site)."""
        if _clipboard.instance is None:
            _clipboard.instance = ft.Clipboard()
        return _clipboard.instance

    _clipboard.instance = None

    # proot's ANSI stripper (screens/terminal/menu.py): the scrollback is the
    # RAW PTY stream — CSI/OSC/charset escapes all sit in it; the readable copy
    # strips them.
    import re as _re

    _ANSI_RE = _re.compile(
        r"\x1b\[[0-?]*[ -/]*[@-~]"  # CSI … final byte
        r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"  # OSC … BEL or ST
        r"|\x1b[=>cNOM78]"  # keypad / charset / RIS singles
    )

    def _show_full_output_dialog() -> None:
        """Copy FULL OUTPUT — the whole scrollback, not just what's on screen.

        Ported from proot-distro's terminal menu ("Copy Full Output"): flet-
        terminal's native select_all only reaches the rendered viewport, but
        we own every byte in the per-tab scrollback ring buffer.
        """
        entry = _active_entry()
        if entry is None or not entry.scrollback:
            if snack:
                snack("Nothing in the terminal yet.")
            return
        raw = b"".join(entry.scrollback)
        text = _ANSI_RE.sub("", raw.decode("utf-8", "replace"))
        # Collapse the blank runs the stripped clears leave behind.
        text = _re.sub(r"\n{3,}", "\n\n", text).strip()

        def _copy(_e) -> None:
            page.run_task(_clipboard().set, text)
            if snack:
                snack(f"📋 Full output copied ({len(text):,} chars)")

        page.show_dialog(
            ft.AlertDialog(
                title=ft.Text(
                    f"Full output — terminal {entry.id}",
                    size=tokens.FONT_MD,
                    weight=ft.FontWeight.W_700,
                ),
                content=ft.Container(
                    content=ft.Text(
                        text or "(empty)",
                        font_family="RobotoMono",
                        size=tokens.FONT_XS,
                        selectable=True,
                    ),
                    width=420,
                    height=360,
                ),
                actions=[
                    ft.FilledButton(
                        f"Copy all ({len(text):,} chars)",
                        icon=ft.Icons.COPY_ALL_ROUNDED,
                        on_click=_copy,
                    ),
                    ft.TextButton("Close", on_click=lambda _e: page.pop_dialog()),
                ],
                actions_alignment=ft.MainAxisAlignment.END,
            )
        )

    if register_actions:
        register_actions(
            {
                "new_terminal": lambda: _create_terminal(),
                "close_terminal": lambda: _close_terminal(ps.active_id),
                "reconnect": lambda: page.run_task(_reconnect_active),
                "cycle_theme": _cycle_theme,
                "clear_terminal": _clear_terminal,
                "copy": lambda: page.run_task(_copy_selection),
                "copy_all": _show_full_output_dialog,
                "paste": lambda: page.run_task(_paste_clipboard),
                # Settings (consumed by the FAB menu, with live checkmarks)
                "theme": _set_theme,
                "zoom_in": _zoom_in,
                "zoom_out": _zoom_out,
                "zoom_reset": _zoom_reset,
                # Always offered: the FAB menu hides nothing, and an entry
                # that only opens a "turn it on" notice is worse than none.
                "explain": lambda: page.run_task(_explain_terminal),
                "font_size": lambda: ps.zoom,
            }
        )

    def _read_scrollback(lines: int) -> str:
        """Recent scrollback of the ACTIVE tab only.

        ``ps.terminals`` is a list of TerminalEntry (it was a dict once —
        ``(ps.terminals or {}).values()`` raised AttributeError on the list and
        every terminal AI read silently returned ""). Other tabs' output is
        deliberately excluded: mixing unrelated shells into one prompt made
        the "explain" answers nonsense.
        """
        entry = _active_entry()
        if entry is None or not entry.scrollback:
            return ""
        return b"".join(list(entry.scrollback)[-lines:]).decode(
            "utf-8", errors="replace"
        )

    # ── Explain with AI (4C) ───────────────────────────────────────────────
    # Same engine as the in-cell actions: one metered, tool-free turn, and the
    # answer goes in a dialog rather than a cell — a terminal has nowhere to
    # put prose. Failure is a notice, never an exception, because this runs
    # from a button press.

    def _ai_snack(message: str):
        from core.notifications import show_notification

        try:
            if snack:
                snack(message)
            else:
                show_notification(page, message, is_warning=True)
        except Exception:
            logger.debug("terminal AI notice failed")

    async def _explain_terminal():
        from services import ai_quick

        text = _read_scrollback(80).strip()
        if not text:
            _ai_snack("Nothing in the terminal to explain yet.")
            return

        # The snapshot every follow-up is asked against. Re-reading the
        # scrollback per question would change the subject mid-thread, so the
        # lines captured at ask time anchor the whole conversation.
        terminal_text = text[-4000:]
        first_question = (
            "This is output from a Linux shell on a Google Colab "
            "runtime.\n\n"
            "Explain what just happened and, if there is an error, "
            "what caused it and the exact command to fix it. Be "
            "specific about paths and exit codes.\n\n"
            f"```\n{terminal_text}\n```"
        )

        async def _ask(question: str | None) -> str:
            """One metered turn. Shared by the first ask and every follow-up,
            so both spend credits through exactly the same gate.

            `question is None` is the implicit first ask; everything after it
            replays the terminal snapshot plus the recent exchange.
            """
            return await ai_quick.ask(
                action="explain",
                state=app_state,
                credits=getattr(services_ctx, "credits", None),
                services=services_ctx,
                prompt=(
                    first_question
                    if question is None
                    else _followup_prompt(question)
                ),
                system=ai_quick.system_for(app_state),
            )

        # Loading indicator: the ask runs for seconds; without this the owner
        # saw the button "do nothing" until the answer appeared. The Cancel
        # button aborts the running ask — an ask you can watch is an ask you
        # can stop (the same rule as the cell AI and the chat's Stop).
        cancel_ref: dict = {}

        def _cancel(e=None):
            task = cancel_ref.get("task")
            if task is not None:
                task.cancel()

        page.show_dialog(
            ft.AlertDialog(
                modal=True,
                content=ft.Row(
                    [
                        ft.ProgressRing(width=20, height=20, stroke_width=2.5),
                        ft.Text("Assistant is working…", size=tokens.FONT_SM),
                        ft.TextButton("Cancel", on_click=_cancel),
                    ],
                    spacing=tokens.SPACE_SM,
                    tight=True,
                ),
            )
        )
        cancel_ref["task"] = asyncio.current_task()
        try:
            answer = await _ask(None)
        except asyncio.CancelledError:
            page.pop_dialog()
            _ai_snack("Cancelled.")
            return
        except ai_quick.OutOfCredits:
            page.pop_dialog()
            _ai_snack("Out of assistant credits — top up in Assistant settings.")
            return
        except ai_quick.CellAIDisabled:
            page.pop_dialog()
            _ai_snack("Assistant credits are unavailable in this build.")
            return
        except Exception as ex:
            page.pop_dialog()
            logger.warning("Terminal explain failed: %s", ex)
            _ai_snack("The Assistant could not answer just now.")
            return
        page.pop_dialog()

        if not answer.strip():
            _ai_snack("The Assistant returned nothing usable.")
            return

        # ── the live thread this dialog owns from here on ──────────────────
        # `history` is the ordered exchange: the first entry's question is the
        # implicit "explain this", and each follow-up appends one. The whole
        # thread is what "Continue in chat" hands to the conversation, so a
        # question asked here is never a dead end outside it.
        history: list[dict] = [{"question": None, "answer": answer}]
        flags = {"busy": False, "closed": False}

        def _user_bubble(question: str) -> ft.Control:
            # The chat's own user bubble shape — same colour, same tail
            # corner — so the two reads as one conversation.
            return ft.Column(
                horizontal_alignment=ft.CrossAxisAlignment.END,
                controls=[
                    ft.Container(
                        content=ft.Text(
                            question,
                            size=tokens.FONT_SM,
                            color=ft.Colors.WHITE,
                            selectable=True,
                        ),
                        padding=ft.Padding.all(tokens.SPACE_MD),
                        border_radius=ft.BorderRadius(
                            tokens.RADIUS_XL,
                            tokens.RADIUS_XL,
                            tokens.RADIUS_XS,
                            tokens.RADIUS_XL,
                        ),
                        bgcolor=ft.Colors.PRIMARY,
                        width=min(320, (page.width or 320) * 0.8),
                    )
                ],
            )

        def _assistant_block(text_body: str) -> ft.Control:
            return safe_markdown(
                text_body,
                selectable=True,
                extension_set=ft.MarkdownExtensionSet.GITHUB_WEB,
            )

        def _repaint() -> None:
            """Redraw the transcript and push only the transcript.

            The dialog stays mounted, so the field's caret and the scroll
            position survive; patching one Column also keeps this off the
            page's full update path.
            """
            if flags["closed"]:
                return
            controls: list[ft.Control] = []
            for index, item in enumerate(history):
                if index == 0:
                    # No question bubble for the implicit ask: the subject is
                    # stated once, above the first answer.
                    controls.append(
                        ft.Row(
                            [
                                ft.Icon(
                                    ft.Icons.TERMINAL_ROUNDED,
                                    size=tokens.ICON_XS,
                                    color=ft.Colors.ON_SURFACE_VARIANT,
                                ),
                                ft.Text(
                                    "Terminal output explained",
                                    size=tokens.FONT_XS,
                                    color=ft.Colors.ON_SURFACE_VARIANT,
                                ),
                            ],
                            spacing=tokens.SPACE_XS,
                            tight=True,
                        )
                    )
                else:
                    controls.append(_user_bubble(item["question"]))
                controls.append(_assistant_block(item["answer"]))
            transcript.controls = controls
            try:
                transcript.update()
            except Exception:
                logger.debug("terminal explain: transcript update failed")

        def _set_working(on: bool) -> None:
            if flags["closed"]:
                return
            working_row.visible = on
            ask_row.visible = not on
            for control in (working_row, ask_row):
                try:
                    control.update()
                except Exception:
                    logger.debug("terminal explain: ask row update failed")

        cancel_ref: dict = {}

        def _cancel_followup(e=None):
            task = cancel_ref.get("task")
            if task is not None:
                task.cancel()

        def _close_dialog() -> None:
            """Dismiss once, and stop every pending repaint from touching it.

            A follow-up in flight outlives the dialog it belongs to, so the
            flag (not the control's visibility) is what gates the updates.
            Nothing is adopted here: closing without "Continue in chat" is a
            deliberate discard, and the thread was already charged for the
            asks it contains.
            """
            if flags["closed"]:
                return
            flags["closed"] = True
            page.pop_dialog()

        def _followup_prompt(question: str) -> str:
            # Only the recent exchange rides along: an unbounded replay would
            # grow the prompt (and the spend) with every question asked.
            recent = history[-3:]
            prior = ""
            if recent:
                lines = [
                    f"You asked: {h['question']}\nYou answered:\n{h['answer']}"
                    for h in recent
                    if h["question"]
                ]
                if lines:
                    prior = "Earlier in this conversation:\n" + "\n\n".join(lines) + "\n\n"
            return (
                "This is output from a Linux shell on a Google Colab "
                "runtime.\n\n"
                f"```\n{terminal_text}\n```\n\n"
                f"{prior}"
                "Answer the owner's follow-up specifically and plainly. If "
                "there is an error behind it, give the exact command that "
                "fixes it.\n\n"
                f"Follow-up: {question}"
            )

        async def _ask_followup() -> None:
            if flags["busy"] or flags["closed"]:
                return
            question = (followup_field.value or "").strip()
            if not question:
                return
            flags["busy"] = True
            followup_field.value = ""
            cancel_ref["task"] = asyncio.current_task()
            _set_working(True)
            try:
                reply = await _ask(question)
            except asyncio.CancelledError:
                flags["busy"] = False
                followup_field.value = question
                _set_working(False)
                _ai_snack("Cancelled.")
                return
            except ai_quick.OutOfCredits:
                flags["busy"] = False
                # The question goes back in the field: a failed ask must not
                # eat what the owner typed.
                followup_field.value = question
                _set_working(False)
                _ai_snack("Out of assistant credits — top up in Assistant settings.")
                return
            except ai_quick.CellAIDisabled:
                flags["busy"] = False
                followup_field.value = question
                _set_working(False)
                _ai_snack("Assistant credits are unavailable in this build.")
                return
            except Exception as ex:
                flags["busy"] = False
                followup_field.value = question
                _set_working(False)
                logger.warning("Terminal follow-up failed: %s", ex)
                _ai_snack("The Assistant could not answer just now.")
                return

            flags["busy"] = False
            _set_working(False)
            if not reply.strip():
                _ai_snack("The Assistant returned nothing usable.")
                return
            history.append({"question": question, "answer": reply})
            _repaint()

        def _continue_in_chat() -> None:
            """Hand the thread to the conversation and open the assistant.

            The asks were already paid for here, so this adopts the exchange as
            history — no second metered turn, and the chat continues from
            exactly what was just discussed.
            """
            _close_dialog()
            exchanges = [
                {
                    "question": f"Explain this terminal output:\n```\n{terminal_text}\n```",
                    "answer": history[0]["answer"],
                }
            ]
            exchanges.extend(
                {"question": h["question"], "answer": h["answer"]}
                for h in history[1:]
            )
            from screens.assistant_view import open_assistant

            session = open_assistant(page, app_state, services_ctx)
            if session.adopt_transcript(exchanges):
                _ai_snack("Continued in chat")
                return
            _ai_snack(
                "The Assistant is answering right now — the thread will be "
                "waiting when it finishes."
            )

        transcript = ft.Column(
            controls=[],
            spacing=tokens.SPACE_SM,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            tight=False,
        )
        working_row = ft.Row(
            [
                ft.ProgressRing(width=16, height=16, stroke_width=2.5),
                ft.Text("Assistant is working…", size=tokens.FONT_SM),
                ft.TextButton("Cancel", on_click=_cancel_followup),
            ],
            spacing=tokens.SPACE_SM,
            tight=True,
            visible=False,
        )
        followup_field = ft.TextField(
            hint_text="Ask a follow-up…",
            border_radius=tokens.RADIUS_MD,
            dense=True,
            text_size=tokens.FONT_SM,
            expand=True,
            # Enter sends, the way every composer in the app does.
            on_submit=lambda e: page.run_task(_ask_followup),
        )
        ask_row = ft.Row(
            [
                followup_field,
                ft.FilledButton(
                    "Ask",
                    icon=ft.Icons.SEND_ROUNDED,
                    on_click=lambda e: page.run_task(_ask_followup),
                ),
            ],
            spacing=tokens.SPACE_SM,
        )

        dialog = ft.AlertDialog(
            modal=True,
            title=ft.Row(
                [
                    ft.Icon(tokens.ASSISTANT_ICON, size=tokens.ICON_SM),
                    # Contained: a long heading must wrap inside the
                    # dialog, not overflow it.
                    ft.Text(
                        "What the terminal is telling you",
                        size=tokens.FONT_MD,
                        weight=ft.FontWeight.W_700,
                        expand=True,
                    ),
                ],
                spacing=tokens.SPACE_SM,
            ),
            content=ft.Container(
                content=ft.Column(
                    controls=[transcript, working_row, ask_row],
                    spacing=tokens.SPACE_SM,
                    tight=True,
                ),
                width=440,
                height=380,
            ),
            actions=[
                ft.FilledTonalButton(
                    "Continue in chat",
                    icon=ft.Icons.FORUM_ROUNDED,
                    on_click=lambda e: _continue_in_chat(),
                ),
                ft.TextButton("Close", on_click=lambda e: _close_dialog()),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        dialog.on_dismiss = lambda e: flags.update({"closed": True})

        page.show_dialog(dialog)
        _repaint()

    # Publish the live bridge so the assistant (which holds no component handle)
    # can read terminal output for this session. Replaced every render.
    _SESSION_BRIDGES[session_name] = {"read_scrollback": _read_scrollback}

    # Self-initialize on mount; register the resume-reconnect hook globally
    # so main.py's lifecycle handler can reach it, and clear on unmount.
    def _on_mount():
        app_state.terminal_reconnect = _reconnect_dead
        _init_panel()

    def _cleanup():
        _close_all_clients()
        if getattr(app_state, "terminal_reconnect", None) is _reconnect_dead:
            app_state.terminal_reconnect = None
        # The session's tabs are gone; drop the bridge so the assistant cannot
        # read scrollback from a closed session.
        _SESSION_BRIDGES.pop(session_name, None)

    ft.on_mounted(_on_mount)
    ft.use_effect(lambda: None, [], cleanup=_cleanup)

    # Follow the app's light/dark mode: re-apply the terminal theme whenever
    # the requested mode changes or the OS flips brightness in SYSTEM mode.
    def _apply_app_theme():
        name = _active_theme_name(page)
        if ps.theme != name:
            ps.theme = name
            _changed_settings()

    ft.use_effect(_apply_app_theme, [app_state.theme_mode, app_state.theme_revision])

    # ── Render ────────────────────────────────────────────────────────────────
    status_bar = ft.Container(
        content=ft.Row(
            controls=[
                ft.ProgressRing(
                    width=14,
                    height=14,
                    stroke_width=2,
                    visible=ps.connecting,
                ),
                ft.Text(
                    ps.status,
                    size=tokens.FONT_XS,
                    color=(
                        AppColors.SUCCESS
                        if ps.status_ok
                        else ft.Colors.ON_SURFACE_VARIANT
                    ),
                    expand=True,
                ),
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=tokens.SPACE_SM,
        ),
        padding=ft.Padding(
            tokens.SPACE_MD, tokens.SPACE_XS, tokens.SPACE_MD, tokens.SPACE_XS
        ),
        bgcolor=ft.Colors.with_opacity(0.06, ft.Colors.ON_SURFACE),
    )

    tab_buttons = []
    for t in ps.terminals:
        is_active = t.id == ps.active_id
        tab_buttons.append(
            ft.Container(
                content=ft.Row(
                    controls=[
                        ft.Icon(
                            ft.Icons.TERMINAL_ROUNDED,
                            size=tokens.ICON_XS,
                            color=ft.Colors.PRIMARY
                            if is_active
                            else ft.Colors.ON_SURFACE_VARIANT,
                        ),
                        ft.Text(
                            f"Term {t.id}",
                            size=tokens.FONT_XS,
                            color=ft.Colors.PRIMARY
                            if is_active
                            else ft.Colors.ON_SURFACE,
                            weight=ft.FontWeight.W_600
                            if is_active
                            else ft.FontWeight.NORMAL,
                        ),
                        ft.GestureDetector(
                            content=ft.Icon(
                                ft.Icons.CLOSE_ROUNDED,
                                size=tokens.ICON_XS,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                            ),
                            on_tap=lambda e, x=t.id: _close_terminal(x),
                        ),
                    ],
                    spacing=tokens.SPACE_XXS,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                padding=ft.Padding(
                    tokens.SPACE_SM, tokens.SPACE_XXS, tokens.SPACE_XS, tokens.SPACE_XXS
                ),
                border_radius=tokens.RADIUS_SM,
                bgcolor=ft.Colors.with_opacity(0.12, ft.Colors.PRIMARY)
                if is_active
                else ft.Colors.TRANSPARENT,
                on_click=lambda e, x=t.id: setattr(ps, "active_id", x),
                ink=True,
            )
        )
    tab_buttons.append(
        ft.IconButton(
            icon=ft.Icons.ADD_ROUNDED,
            icon_size=tokens.ICON_SM,
            tooltip="New Terminal",
            style=_compact_btn_style(),
            on_click=lambda e: (_create_terminal(), _refocus_terminal()),
        )
    )

    # Compact action cluster: Material's default ~48dp tap box per IconButton
    # is what created the wide gaps; COMPACT density + tight padding keeps the
    # icons snug while staying comfortably tappable.
    reconnect_btn = ft.IconButton(
        icon=ft.Icons.SYNC_ROUNDED,
        icon_size=tokens.ICON_SM,
        tooltip="Reconnect Terminal",
        style=_compact_btn_style(),
        on_click=lambda e: (page.run_task(_reconnect_active), _refocus_terminal()),
    )
    theme_btn = ft.IconButton(
        icon=ft.Icons.PALETTE_ROUNDED,
        icon_size=tokens.ICON_SM,
        tooltip="Cycle Terminal Theme",
        style=_compact_btn_style(),
        on_click=lambda e: (_cycle_theme(), _refocus_terminal()),
    )
    zoom_out_btn = ft.IconButton(
        icon=ft.Icons.ZOOM_OUT,
        icon_size=tokens.ICON_SM,
        tooltip="Zoom Out",
        style=_compact_btn_style(),
        on_click=lambda e: (_zoom_out(), _refocus_terminal()),
    )
    zoom_in_btn = ft.IconButton(
        icon=ft.Icons.ZOOM_IN,
        icon_size=tokens.ICON_SM,
        tooltip="Zoom In",
        style=_compact_btn_style(),
        on_click=lambda e: (_zoom_in(), _refocus_terminal()),
    )

    switcher_box = ft.Container(
        content=ft.Row(
            controls=[
                ft.Container(
                    content=ft.Row(
                        controls=tab_buttons,
                        spacing=tokens.SPACE_XS,
                        scroll=ft.ScrollMode.AUTO,
                    ),
                    expand=True,
                ),
                reconnect_btn,
                theme_btn,
                zoom_out_btn,
                zoom_in_btn,
            ],
            spacing=0,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        padding=ft.Padding(tokens.SPACE_SM, 0, tokens.SPACE_SM, 0),
        bgcolor=ft.Colors.with_opacity(0.04, ft.Colors.ON_SURFACE),
    )

    # Each terminal gets a keyed _TerminalHost so the Terminal instance
    # re-renders from the shared panel state and keeps one tab's widgets.
    stack_children = [
        ft.Container(
            content=_TerminalHost(
                entry=t,
                ps=ps,
                handlers=t._handlers or {},
                focus_when_wired=True,
                key=ft.ValueKey(f"host_{t.id}"),
            ),
            visible=t.id == ps.active_id,
            expand=True,
            key=ft.ValueKey(f"term_{t.id}"),
        )
        for t in ps.terminals
    ]

    return ft.Column(
        controls=[
            status_bar,
            # Sticky banner directly under the status bar (the proot-distro
            # pattern): fresh control each render, never mutated while
            # mounted — mobile-only, 0x0 for premium/desktop.
            pooled_native_ad("terminal-1", size="small", page=page),
            switcher_box,
            ft.Stack(controls=stack_children, expand=True),
        ],
        spacing=0,
        expand=True,
    )


__all__ = ["TerminalPanel"]
