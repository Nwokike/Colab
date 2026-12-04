"""Advanced developer settings section."""

from __future__ import annotations

import asyncio
import os

import flet as ft

from core import constants, tokens
from core.notifications import show_notification
from core.styles import glass_card, section_header, tip_text


def _row(title: str, subtitle: str, icon, on_click) -> ft.ListTile:
    return ft.ListTile(
        leading=ft.Icon(icon, size=tokens.ICON_LG, color=ft.Colors.ON_SURFACE_VARIANT),
        title=ft.Text(title, size=tokens.FONT_MD, weight=ft.FontWeight.W_500),
        subtitle=ft.Text(
            subtitle, size=tokens.FONT_XS, color=ft.Colors.ON_SURFACE_VARIANT
        ),
        on_click=on_click,
    )


def build_advanced_section(page: ft.Page, state, services) -> ft.Column:
    async def _on_logtostderr_change(e):
        state.logtostderr = e.control.value
        await services.storage.set(
            constants.STORAGE_LOGTOSTDERR, str(e.control.value).lower()
        )
        from core.storage_patch import set_log_to_stderr

        set_log_to_stderr(e.control.value)

    async def _save_cli_path(value: str) -> bool:
        value = (value or "").strip()

        value = os.path.expanduser(value)

        def _probe(path: str) -> None:
            parent = os.path.dirname(os.path.abspath(path))
            os.makedirs(parent, exist_ok=True)
            marker = os.path.join(parent, ".colab-write-test")
            with open(marker, "w", encoding="utf-8") as handle:
                handle.write("")
            os.remove(marker)

        if value:
            try:
                await asyncio.to_thread(_probe, value)
            except OSError as ex:
                show_notification(page, f"Cannot write there: {ex}", is_error=True)
                return False
        state.cli_config_path = value
        await services.storage.set(constants.STORAGE_CLI_CONFIG, value)
        from services.colab.cli_state import reset_state

        reset_state()
        show_notification(
            page,
            "Session state file reset to app storage"
            if not value
            else "Session state file updated",
        )
        page.update()
        return True

    def _open_cli_path_dialog(e=None):
        field = ft.TextField(
            value=getattr(state, "cli_config_path", "") or "",
            label="Session state file",
            hint_text="Empty = app storage/sessions.json",
            text_size=tokens.FONT_SM,
            content_padding=tokens.SPACE_SM,
        )

        async def _save(_):
            if await _save_cli_path(field.value):
                page.pop_dialog()

        async def _reset(_):
            if await _save_cli_path(""):
                page.pop_dialog()

        page.show_dialog(
            ft.AlertDialog(
                title=ft.Text("Colab CLI --config"),
                content=ft.Column(
                    [
                        ft.Text(
                            "The JSON file that stores session records. "
                            "Switching it hides the sessions in the other file; "
                            "nothing is deleted.",
                            size=tokens.FONT_SM,
                        ),
                        field,
                    ],
                    tight=True,
                    spacing=tokens.SPACE_SM,
                    width=520,
                ),
                actions=[
                    ft.TextButton("Use app storage", on_click=_reset),
                    ft.TextButton("Cancel", on_click=lambda e: page.pop_dialog()),
                    ft.FilledButton("Save", on_click=_save),
                ],
            )
        )

    return ft.Column(
        controls=[
            section_header("ADVANCED"),
            glass_card(
                ft.Column(
                    controls=[
                        ft.Row(
                            controls=[
                                ft.Column(
                                    controls=[
                                        ft.Text(
                                            "Log to Stderr",
                                            size=tokens.FONT_MD,
                                            weight=ft.FontWeight.W_500,
                                        ),
                                        tip_text(
                                            "Debug: route all CLI output to stderr"
                                        ),
                                    ],
                                    spacing=tokens.SPACE_XXS,
                                    expand=True,
                                ),
                                ft.Switch(
                                    value=state.logtostderr,
                                    on_change=lambda e: page.run_task(
                                        _on_logtostderr_change, e
                                    ),
                                ),
                            ],
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Divider(height=tokens.SPACE_SM),
                        _row(
                            "Session state file",
                            getattr(state, "cli_config_path", "")
                            or "App storage/sessions.json (colab --config)",
                            ft.Icons.FOLDER_OPEN_ROUNDED,
                            _open_cli_path_dialog,
                        ),
                    ],
                ),
                margin=ft.Margin(
                    tokens.SPACE_LG,
                    tokens.SPACE_XS,
                    tokens.SPACE_LG,
                    tokens.SPACE_XS,
                ),
            ),
        ],
        spacing=0,
    )
