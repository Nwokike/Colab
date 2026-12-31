"""Terminal panel wiring (flet-terminal 0.5.2) — behavioral tests.

Drives the real handler builders against the 0.5.x Terminal API: output is
buffered until mount then written via ``Terminal.write``, resize maps the
ResizeEvent width/height to the client's columns/rows, and sticky modifier
reset clears the shared panel state.
"""

import asyncio
import sys
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(0, "src")


def _entry():
    import screens.session.terminal_panel as panel

    entry = panel.TerminalEntry(1)
    entry.__dict__["_handlers"] = None
    return entry


def _handlers(entry):
    import screens.session.terminal_panel as panel

    ps = NS(active_id=entry.id, zoom=11.0, ctrl=False, alt=False)
    page = MagicMock()
    page._session = None
    page.session = None
    colab_service = MagicMock()
    return panel._make_entry_handlers(
        entry, ps, page, colab_service, "s1", snack=None
    ), page, ps


def test_failed_write_requeues_chunk_and_stays_unmounted():
    entry = _entry()
    handlers, _, _ = _handlers(entry)
    entry.mt = MagicMock()
    entry.mt.write = AsyncMock(side_effect=RuntimeError("not mounted"))

    handlers["on_stdout"]("hello")
    asyncio.run(handlers["flush_pending"]())
    assert list(entry._pending) == ["hello"]
    assert entry.mounted is False

    # A later output is queued behind it in order.
    handlers["on_stdout"]("world")
    assert list(entry._pending) == ["hello", "world"]


def test_output_buffers_until_mount_then_writes():
    entry = _entry()
    handlers, page, _ = _handlers(entry)
    entry.mt = MagicMock()
    entry.mt.write = AsyncMock()

    handlers["on_stdout"]("hello")
    assert list(entry.scrollback) == [b"hello"]
    assert entry.mt.write.await_count == 0

    asyncio.run(handlers["flush_pending"]())
    entry.mt.write.assert_awaited_once_with("hello")
    assert entry.mounted is True

    # After mount, output goes straight to Terminal.write via page.run_task.
    page.session = object()
    handlers["on_stdout"]("more")
    page.run_task.assert_called_with(entry.mt.write, "more")


def test_resize_event_maps_to_client_rows_cols():
    entry = _entry()
    handlers, page, _ = _handlers(entry)
    entry.client = MagicMock()
    page.session = object()
    handlers["on_resize"](NS(width=80, height=24))
    page.run_task.assert_called_with(entry.client.set_size, 24, 80)


def test_on_output_and_modifier_reset():
    entry = _entry()
    handlers, page, ps = _handlers(entry)
    entry.client = MagicMock()
    page.session = object()
    handlers["on_output"](NS(data="ls\n"))
    page.run_task.assert_called_with(entry.client.send_input, b"ls\n")

    ps.ctrl = True
    ps.alt = True
    handlers["on_modifier_reset"](None)
    assert ps.ctrl is False
    assert ps.alt is False


def test_clipboard_instance_is_shared():
    import pathlib
    import re

    src = pathlib.Path("src/screens/session/terminal_panel.py").read_text(
        encoding="utf-8"
    )
    assert "ft.Clipboard().set(" not in src
    # Exactly one Clipboard() construction site (the shared holder) —
    # count assignments, not comment mentions.
    constructions = re.findall(r"=\s*ft\.Clipboard\(\)", src)
    assert len(constructions) == 1, constructions


def test_uses_flet_terminal_052_api():
    import pathlib

    src = pathlib.Path("src/screens/session/terminal_panel.py").read_text(
        encoding="utf-8"
    )
    assert "MobileTerminal" not in src
    assert "BUILTIN_THEMES" not in src
    assert "Terminal(" in src
    for kw in ("text_style=TerminalStyle", "on_output=", "on_resize="):
        assert kw in src, f"missing Terminal kwarg: {kw}"


def test_flet_terminal_modifier_fields_are_client_writable():
    """0.5.2 annotates the sticky modifier fields itself (no app shim)."""
    from flet_terminal import Terminal

    assert {"ctrl_active", "alt_active"} <= set(Terminal._client_writable)
