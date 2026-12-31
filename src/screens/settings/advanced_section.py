"""Advanced developer settings section."""

from __future__ import annotations

import flet as ft

from core import constants, tokens
from core.styles import glass_card, section_header, tip_text


def build_advanced_section(page: ft.Page, state, services) -> ft.Column:
    async def _on_logtostderr_change(e):
        state.logtostderr = e.control.value
        await services.storage.set(
            constants.STORAGE_LOGTOSTDERR, str(e.control.value).lower()
        )
        from core.storage_patch import set_log_to_stderr

        set_log_to_stderr(e.control.value)

    async def _on_public_api_change(e):
        enabled = bool(e.control.value)
        state.use_public_api = enabled
        await services.storage.set(
            constants.STORAGE_USE_PUBLIC_API, "true" if enabled else "false"
        )
        from services.colab.cli_state import set_use_public_api

        set_use_public_api(enabled)

    async def _on_privacy_options(e):
        ad_service = getattr(services, "ad_service", None)
        if ad_service is None:
            return
        try:
            await ad_service.show_privacy_options()
        except Exception:
            pass

    ad_service = getattr(services, "ad_service", None)
    ads_available = False
    probe = getattr(ad_service, "_is_mobile", None)
    if ad_service is not None and callable(probe):
        try:
            ads_available = bool(probe())
        except Exception:
            ads_available = False

    controls: list[ft.Control] = [
        ft.Row(
            controls=[
                ft.Column(
                    controls=[
                        ft.Text(
                            "Log to Stderr",
                            size=tokens.FONT_MD,
                            weight=ft.FontWeight.W_500,
                        ),
                        tip_text("Debug: route all CLI output to stderr"),
                    ],
                    spacing=tokens.SPACE_XXS,
                    expand=True,
                ),
                ft.Switch(
                    value=state.logtostderr,
                    on_change=lambda e: page.run_task(_on_logtostderr_change, e),
                ),
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        ft.Divider(height=tokens.SPACE_SM),
        ft.Row(
            controls=[
                ft.Column(
                    controls=[
                        ft.Text(
                            "Use Colab Public API",
                            size=tokens.FONT_MD,
                            weight=ft.FontWeight.W_500,
                        ),
                        tip_text(
                            "List runtimes through colaboratory.googleapis.com "
                            "instead of the legacy tunnel API. Beta; applies to "
                            "the next session refresh."
                        ),
                    ],
                    spacing=tokens.SPACE_XXS,
                    expand=True,
                ),
                ft.Switch(
                    value=bool(getattr(state, "use_public_api", False)),
                    on_change=lambda e: page.run_task(_on_public_api_change, e),
                ),
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    ]
    if ads_available:
        controls.extend(
            [
                ft.Divider(height=tokens.SPACE_SM),
                ft.Row(
                    controls=[
                        ft.Column(
                            controls=[
                                ft.Text(
                                    "Ad Privacy Options",
                                    size=tokens.FONT_MD,
                                    weight=ft.FontWeight.W_500,
                                ),
                                tip_text(
                                    "Change or withdraw your ad consent choice"
                                ),
                            ],
                            spacing=tokens.SPACE_XXS,
                            expand=True,
                        ),
                        ft.OutlinedButton(
                            "Open",
                            on_click=lambda e: page.run_task(
                                _on_privacy_options, e
                            ),
                        ),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ]
        )

    return ft.Column(
        controls=[
            section_header("ADVANCED"),
            glass_card(
                ft.Column(controls=controls, spacing=tokens.SPACE_SM),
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
