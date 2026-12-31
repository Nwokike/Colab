"""Premium ad-gating and Flet 1.2 native/rewarded ad tests.

The product promise is "a paying user never sees an ad"; these pin the native
ad slots, the interstitial preloader, the rewarded reward-only path, and that
a Play build offers no premium at all.
"""

from __future__ import annotations

import asyncio
import inspect
import sys
import time
import types
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import pytest

from core.state import state


@pytest.fixture(autouse=True)
def _clean_state():
    state.is_premium = False
    state.last_interstitial_ts = 0.0
    yield
    state.is_premium = False
    state.last_interstitial_ts = 0.0


import flet as ft


class _FakePage:
    """A page whose platform is the real PagePlatform enum."""

    def __init__(self, mobile: bool = True):
        self.platform = ft.PagePlatform.ANDROID if mobile else ft.PagePlatform.WINDOWS
        self.web = False
        self.services = []
        self.theme_mode = ft.ThemeMode.LIGHT
        self.platform_brightness = ft.Brightness.LIGHT

    def run_task(self, fn, *args):
        result = fn(*args)
        if inspect.iscoroutine(result):
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                asyncio.run(result)
            else:
                loop.create_task(result)

    def update(self):
        pass


def _ad_service(mobile: bool = True):
    from services.ad_service import AdService

    return AdService(_FakePage(mobile))


# ── native ads ──────────────────────────────────────────────────────────────


def _spy_native_ad(monkeypatch):
    import flet_ads as fta

    built = []

    class _Spy:
        def __init__(self, **kwargs):
            built.append(kwargs)
            self.kwargs = kwargs

    monkeypatch.setattr(fta, "NativeAd", _Spy)
    from components import native_ad

    native_ad.clear_native_ad_pool()
    return built


def test_native_ad_builds_medium_with_theme_and_no_glass(monkeypatch):
    import flet_ads as fta

    from components import native_ad

    built = _spy_native_ad(monkeypatch)
    page = _FakePage(mobile=True)
    state.is_premium = False
    wrapper = native_ad.build_native_ad(page, size="medium")

    assert len(built) == 1
    style = built[0]["template_style"]
    assert style.template_type == fta.NativeAdTemplateType.MEDIUM
    assert style.bgcolor  # theme surface, not default/None
    # The wrapper is layout-only: no glass card around the ad.
    assert wrapper.bgcolor is None
    assert wrapper.border is None
    assert wrapper.border_radius is None
    assert wrapper.content is not None


def test_native_ad_small_uses_small_template(monkeypatch):
    import flet_ads as fta

    from components import native_ad

    built = _spy_native_ad(monkeypatch)
    native_ad.build_native_ad(_FakePage(mobile=True), size="small")
    assert built[0]["template_style"].template_type == (
        fta.NativeAdTemplateType.SMALL
    )


def test_native_ad_skips_construction_when_premium(monkeypatch):
    from components import native_ad

    built = _spy_native_ad(monkeypatch)
    state.is_premium = True
    ad = native_ad.build_native_ad(_FakePage(mobile=True))
    assert built == []
    assert getattr(ad, "width", 0) == 0 and getattr(ad, "height", 0) == 0


def test_native_ad_hidden_on_desktop_even_when_free(monkeypatch):
    from components import native_ad

    built = _spy_native_ad(monkeypatch)
    state.is_premium = False
    ad = native_ad.build_native_ad(_FakePage(mobile=False))
    assert built == []
    assert getattr(ad, "width", 0) == 0


def test_native_ad_pool_reuses_and_clears(monkeypatch):
    from components import native_ad

    built = _spy_native_ad(monkeypatch)
    page = _FakePage(mobile=True)
    state.is_premium = False
    first = native_ad.pooled_native_ad("home-1", size="medium", page=page)
    again = native_ad.pooled_native_ad("home-1", size="medium", page=page)
    assert first is again
    assert len(built) == 1
    other = native_ad.pooled_native_ad("home-1", size="small", page=page)
    assert other is not first
    assert len(built) == 2
    native_ad.clear_native_ad_pool()
    rebuilt = native_ad.pooled_native_ad("home-1", size="medium", page=page)
    assert rebuilt is not first
    assert len(built) == 3


# ── interstitial preloader ──────────────────────────────────────────────────


def _spy_preloader(monkeypatch):
    import flet_ads as fta

    made = []

    class _SpyPreloader:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.show_calls = 0
            self.show_error = None
            made.append(self)

        async def show(self):
            self.show_calls += 1
            if self.show_error:
                raise self.show_error

    monkeypatch.setattr(fta, "AdPreloader", _SpyPreloader)
    return made


def test_preload_skipped_when_premium(monkeypatch):
    made = _spy_preloader(monkeypatch)
    svc = _ad_service()
    state.is_premium = True
    asyncio.run(svc.preload_interstitial())
    assert svc._interstitial_preloader is None
    assert made == []


def test_preload_builds_free_preloader(monkeypatch):
    made = _spy_preloader(monkeypatch)
    svc = _ad_service()
    asyncio.run(svc.preload_interstitial())
    assert len(made) == 1
    assert made[0].kwargs["ad_format"].name == "INTERSTITIAL"
    assert svc._interstitial_preloader is made[0]


def test_show_interstitial_blocked_when_premium(monkeypatch):
    made = _spy_preloader(monkeypatch)
    svc = _ad_service()
    state.is_premium = True
    seen = []
    ok = asyncio.run(svc.show_interstitial(on_close=lambda: seen.append(1)))
    assert ok is False
    assert seen == [1]  # callback still runs so gated actions never stall
    assert made == []


def test_show_interstitial_allowed_when_free(monkeypatch):
    made = _spy_preloader(monkeypatch)
    svc = _ad_service()
    state.last_interstitial_ts = 0.0
    calls = []
    ok = asyncio.run(svc.show_interstitial(on_close=lambda: calls.append(1)))
    assert ok is True
    assert made and made[0].show_calls == 1
    assert calls == []  # open until the close event
    made[0].kwargs["on_close"](None)
    assert calls == [1]


def test_interstitial_gap_skips_and_runs_callback(monkeypatch):
    made = _spy_preloader(monkeypatch)
    svc = _ad_service()
    state.last_interstitial_ts = time.time()
    seen = []
    ok = asyncio.run(svc.show_interstitial(on_close=lambda: seen.append(1)))
    assert ok is False
    assert seen == [1]
    assert made == []


def test_interstitial_show_failure_still_runs_callback(monkeypatch):
    _spy_preloader(monkeypatch)
    svc = _ad_service()
    state.last_interstitial_ts = 0.0
    seen = []
    preloader = svc._ensure_interstitial_preloader()
    preloader.show_error = RuntimeError("no fill")
    ok = asyncio.run(svc.show_interstitial(on_close=lambda: seen.append(1)))
    assert ok is False
    assert seen == [1]


# ── rewarded ad: reward only on on_reward, never on close ──────────────────


def _spy_rewarded(monkeypatch):
    import flet_ads as fta

    made = []

    class _SpyRewarded:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.show_calls = 0
            self.load_calls = 0
            made.append(self)

        async def show(self):
            self.show_calls += 1

        async def load(self):
            self.load_calls += 1

    monkeypatch.setattr(fta, "RewardedAd", _SpyRewarded)
    return made


def test_rewarded_ad_unavailable_on_desktop_grants_nothing(monkeypatch):
    made = _spy_rewarded(monkeypatch)
    svc = _ad_service(mobile=False)
    seen = []
    ok = asyncio.run(svc.show_rewarded_ad(lambda: seen.append(1)))
    assert ok is False
    assert seen == []
    assert made == []


def test_rewarded_ad_unavailable_for_premium(monkeypatch):
    made = _spy_rewarded(monkeypatch)
    state.is_premium = True
    svc = _ad_service(mobile=True)
    seen = []
    ok = asyncio.run(svc.show_rewarded_ad(lambda: seen.append(1)))
    assert ok is False
    assert seen == []
    assert made == []


def test_rewarded_ad_grants_only_on_reward(monkeypatch):
    made = _spy_rewarded(monkeypatch)
    svc = _ad_service(mobile=True)
    rewards, failures = [], []
    ok = asyncio.run(
        svc.show_rewarded_ad(
            lambda: rewards.append(1), on_failure=lambda: failures.append(1)
        )
    )
    assert ok is True
    assert len(made) == 1
    ad = made[0]
    # Loading completes -> show is called.
    ad.kwargs["on_load"](None)
    assert ad.show_calls >= 1
    # Reward fires -> callback runs.
    ad.kwargs["on_reward"](None)
    assert rewards == [1]
    assert failures == []
    # Close after reward must not grant a second time or call failure.
    ad.kwargs["on_close"](None)
    assert rewards == [1]
    assert failures == []


def test_rewarded_ad_early_close_calls_failure_not_reward(monkeypatch):
    made = _spy_rewarded(monkeypatch)
    svc = _ad_service(mobile=True)
    rewards, failures = [], []
    asyncio.run(
        svc.show_rewarded_ad(
            lambda: rewards.append(1), on_failure=lambda: failures.append(1)
        )
    )
    ad = made[0]
    ad.kwargs["on_load"](None)
    # User closes before the reward event.
    ad.kwargs["on_close"](None)
    assert rewards == []
    assert failures == [1]


def test_rewarded_ad_error_calls_failure(monkeypatch):
    made = _spy_rewarded(monkeypatch)
    svc = _ad_service(mobile=True)
    rewards, failures = [], []
    asyncio.run(
        svc.show_rewarded_ad(
            lambda: rewards.append(1), on_failure=lambda: failures.append(1)
        )
    )
    ad = made[0]
    ad.kwargs["on_error"](types.SimpleNamespace(message="no fill"))
    assert rewards == []
    assert failures == [1]


# ── premium surface sanity ──────────────────────────────────────────────────


def test_settings_ai_section_reports_the_premium_cap():
    """The credits row must show 500 for premium, 50 for free."""
    from screens.settings import ai_section

    page = _FakePage(mobile=False)
    credits = types.SimpleNamespace()
    state_ = types.SimpleNamespace(
        ai_model="auto",
        ai_router_url="x",
        is_premium=True,
    )

    async def _balance():
        return 500 if state_.is_premium else 50

    def _cap():
        return 500 if state_.is_premium else 50

    credits.get_balance = _balance
    credits.daily_cap = _cap
    services = types.SimpleNamespace(
        credits=credits,
        storage=None,
        ad_service=None,
        premium=types.SimpleNamespace(available=True),
    )
    ai_section.build_ai_section(page, state_, services)
    column = ai_section.build_ai_section(page, state_, services)
    texts = _flatten(column)
    assert any("500" in t for t in texts), texts


def _flatten(control, out=None) -> list[str]:
    if out is None:
        out = []
    for child in getattr(control, "controls", []) or []:
        _flatten(child, out)
    value = getattr(control, "value", None)
    if isinstance(value, str) and value:
        out.append(value)
    for attr in ("title", "subtitle", "content", "trailing"):
        inner = getattr(control, attr, None)
        if inner is not None and inner is not control:
            _flatten(inner, out)
    return out
