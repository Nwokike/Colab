"""Session → SSH access: the real `colab ssh` commands, plus a one-shot runner.

The app's Terminal tab is a PTY over Colab's /api/terminals, not SSH. This
dialog explains the difference, shows the exact CLI commands for connecting
from a computer/IDE, and runs one shell command on the VM through the app's
normal exec path (the `ssh -- CMD` equivalent, usable on Android too).
"""

from __future__ import annotations

import logging
import re
import shlex

import flet as ft

from core import tokens
from core.notifications import show_notification

logger = logging.getLogger("ssh_access")


def _mobile(page) -> bool:
    try:
        return bool(page.platform.is_mobile())
    except Exception:
        return getattr(page, "platform", None) in (
            ft.PagePlatform.ANDROID,
            ft.PagePlatform.IOS,
        )


def _code_block(page, text: str) -> ft.Control:
    async def _copy(_e=None):
        await ft.Clipboard().set(text)
        show_notification(page, "Copied to clipboard")

    return ft.Container(
        content=ft.Column(
            [
                ft.Text(
                    text,
                    selectable=True,
                    font_family="RobotoMono",
                    size=tokens.FONT_XS,
                ),
                ft.Row(
                    [
                        ft.TextButton(
                            "Copy",
                            icon=ft.Icons.COPY_ROUNDED,
                            on_click=lambda e: page.run_task(_copy, e),
                        )
                    ],
                    alignment=ft.MainAxisAlignment.END,
                ),
            ],
            spacing=tokens.SPACE_XXS,
        ),
        padding=tokens.SPACE_SM,
        bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.ON_SURFACE),
        border_radius=tokens.RADIUS_SM,
    )


def ssh_commands(
    session_name: str, config_path: str, auth_method: str = "oauth2"
) -> dict[str, str]:
    """The exact CLI commands for this session, ready to copy."""
    path = shlex.quote(config_path)
    name = shlex.quote(session_name)
    auth = shlex.quote(auth_method or "oauth2")
    host_label = re.sub(r"[^A-Za-z0-9_.-]+", "-", session_name).strip("-")
    host_label = host_label or "session"
    return {
        "interactive": f"colab --auth {auth} --config {path} ssh -s {name}",
        "one_shot": (
            f"colab --auth {auth} --config {path} ssh -s {name} -- <command>"
        ),
        "proxy": (
            f"Host colab-{host_label}\n"
            "  HostName colab-runtime\n"
            "  User root\n"
            f"  ProxyCommand colab --auth {auth} --config {path} "
            f"ssh --proxy-mode -s {name}\n"
            "  StrictHostKeyChecking no\n"
            "  UserKnownHostsFile /dev/null"
        ),
    }


def show_ssh_access(page, services, state, session_name: str) -> None:
    from services.colab.cli_state import sessions_path

    commands = ssh_commands(
        session_name,
        sessions_path(),
        getattr(state, "auth_method", "oauth2") or "oauth2",
    )
    interactive_cmd = commands["interactive"]
    one_shot_cmd = commands["one_shot"]
    proxy_block = commands["proxy"]

    explain = ft.Text(
        "SSH is a secure shell protocol for connecting from a computer or "
        "IDE. The app's Terminal tab is a real PTY on the VM, not SSH. The "
        "commands below run on THIS computer and read this app's session "
        "state (--config); they need the Colab CLI + OpenSSH + an "
        "Ed25519/ECDSA key. Another computer needs that state file too. "
        "Android has no ssh binary.",
        size=tokens.FONT_XS,
        color=ft.Colors.ON_SURFACE_VARIANT,
    )

    mobile = _mobile(page)
    blocks: list[ft.Control] = [explain]
    if not mobile:
        blocks.extend(
            [
                ft.Text("Interactive shell", size=tokens.FONT_SM),
                _code_block(page, interactive_cmd),
                ft.Text("One command", size=tokens.FONT_SM),
                _code_block(page, one_shot_cmd),
                ft.Text(
                    "~/.ssh/config (external IDE / VS Code Remote-SSH)",
                    size=tokens.FONT_SM,
                ),
                _code_block(page, proxy_block),
            ]
        )
    else:
        blocks.append(
            ft.Text(
                "On this device, use the command runner below; the external "
                "commands are for a computer.",
                size=tokens.FONT_XS,
                italic=True,
            )
        )

    command = ft.TextField(
        label="Run a command on the VM",
        hint_text="ls -la /content",
        text_size=tokens.FONT_SM,
        content_padding=tokens.SPACE_SM,
    )
    output = ft.Text(
        "",
        selectable=True,
        font_family="RobotoMono",
        size=tokens.FONT_XS,
    )
    status = ft.Text("", size=tokens.FONT_XS, color=ft.Colors.ON_SURFACE_VARIANT)
    running = {"value": False}

    async def _run(_e=None):
        if running["value"]:
            return
        value = (command.value or "").strip()
        if not value:
            return
        running["value"] = True
        status.value = "Running…"
        output.value = ""
        try:
            page.update()
        except Exception:
            logger.debug("SSH dialog closed before the run started", exc_info=True)
        chunks: list[str] = []

        def _on_output(payload) -> None:
            if isinstance(payload, dict):
                if payload.get("type") == "stream":
                    chunks.append(str(payload.get("text", "")))
                elif payload.get("type") == "error":
                    chunks.append("\n".join(map(str, payload.get("traceback", []))))
            else:
                chunks.append(str(payload))

        code = (
            "import subprocess\n"
            f"result = subprocess.run(['/bin/bash', '-lc', {value!r}], "
            "capture_output=True, text=True)\n"
            "print(result.stdout, end='')\n"
            "print(result.stderr, end='')\n"
            "print(f'[exit {result.returncode}]')\n"
        )
        try:
            await services.colab.exec_code(
                code,
                session_name,
                timeout=300,
                auth_method=state.auth_method,
                on_output=_on_output,
            )
            output.value = "".join(chunks).strip() or "(no output)"
            status.value = "Done"
        except Exception as ex:
            status.value = f"Failed: {ex}"
        finally:
            running["value"] = False
        try:
            page.update()
        except Exception:
            logger.debug("SSH dialog closed before the result", exc_info=True)

    blocks.extend(
        [
            ft.Divider(height=tokens.SPACE_SM),
            command,
            ft.Row(
                [
                    ft.FilledButton(
                        "Run",
                        icon=ft.Icons.PLAY_ARROW_ROUNDED,
                        on_click=lambda e: page.run_task(_run, e),
                    ),
                    status,
                ],
                spacing=tokens.SPACE_SM,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            ft.Container(
                content=ft.Column([output], scroll=ft.ScrollMode.AUTO),
                height=160,
                padding=tokens.SPACE_SM,
                bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.ON_SURFACE),
                border_radius=tokens.RADIUS_SM,
            ),
        ]
    )

    page.show_dialog(
        ft.AlertDialog(
            title=ft.Text("SSH access"),
            content=ft.Column(
                blocks,
                scroll=ft.ScrollMode.AUTO,
                tight=True,
                spacing=tokens.SPACE_SM,
                width=min(680, int((page.width or 760) - 80)),
                height=520,
            ),
            actions=[
                ft.TextButton("Close", on_click=lambda e: page.pop_dialog())
            ],
        )
    )
