"""Tests for OnboardingScreen and its slides."""

import sys
from unittest.mock import MagicMock

sys.path.insert(0, "src")

from screens.onboarding import OnboardingScreen
from screens.onboarding.slides import (
    build_page_1,
    build_page_2,
    build_page_3,
)


def test_build_page_1_renders():
    page_1 = build_page_1()
    assert page_1 is not None
    assert len(page_1.controls) > 0


def test_build_page_2_renders():
    page_2 = build_page_2()
    assert page_2 is not None
    assert len(page_2.controls) > 0


def test_build_page_3_renders():
    auth_ref = MagicMock()
    page_3 = build_page_3(
        auth_code_ref=auth_ref,
        auth_code_val="",
        on_auth_code_change=lambda e: None,
        show_verify=True,
        auth_status="",
        auth_status_color=None,
        is_loading_auth=False,
        on_start_auth=lambda e: None,
        on_submit_code=lambda e: None,
    )
    assert page_3 is not None
    assert len(page_3.controls) > 0


def test_onboarding_screen_callable():
    assert callable(OnboardingScreen)


def test_manual_auth_fallback_fetches_and_launches_url(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    import flet as ft

    from screens import onboarding

    calls = []

    class _Colab:
        async def get_auth_url(self):
            calls.append("get_url")
            return "https://accounts.google.com/o/oauth2/auth?x=1"

    class _Launcher:
        async def launch_url(self, url):
            calls.append(("launch", url))
            return True

    monkeypatch.setattr(ft, "UrlLauncher", _Launcher)
    url = asyncio.run(
        onboarding.open_manual_auth_url(SimpleNamespace(colab=_Colab()))
    )

    assert url == "https://accounts.google.com/o/oauth2/auth?x=1"
    assert calls == ["get_url", ("launch", url)]
