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


# ── 2.4.0 fixes: styling, alternating helper, consent, placement ────────────


def test_native_ad_cta_is_filled_brand_button(monkeypatch):
    import flet_ads as fta

    from components import native_ad
    from core.theme import AppColors

    built = _spy_native_ad(monkeypatch)
    state.is_premium = False
    native_ad.build_native_ad(_FakePage(mobile=True), size="medium")
    cta = built[0]["template_style"].call_to_action_text_style
    assert cta.color == ft.Colors.WHITE
    assert cta.bgcolor in (AppColors.LIGHT_PRIMARY, AppColors.DARK_PRIMARY)
    assert cta.font_style == fta.NativeAdTemplateFontStyle.BOLD


def test_insert_periodic_ads_alternates_medium_small_between_items(monkeypatch):
    import flet_ads as fta

    from components import native_ad

    built = _spy_native_ad(monkeypatch)
    state.is_premium = False
    page = _FakePage(mobile=True)
    rows = [ft.Text(f"row-{i}") for i in range(5)]

    out = native_ad.insert_periodic_ads(
        rows, slot_prefix="feed", every=2, page=page
    )
    assert len(out) == 7
    assert [
        b["template_style"].template_type for b in built
    ] == [fta.NativeAdTemplateType.MEDIUM, fta.NativeAdTemplateType.SMALL]

    # The ad is never inserted after the final item.
    built.clear()
    out4 = native_ad.insert_periodic_ads(
        rows[:4], slot_prefix="feed-4", every=2, page=page
    )
    assert len(out4) == 5
    assert len(built) == 1

    # Too short for an ad: no ad at all.
    built.clear()
    out2 = native_ad.insert_periodic_ads(
        rows[:2], slot_prefix="feed-2", every=2, page=page
    )
    assert len(out2) == 2
    assert built == []


def test_gather_consent_uses_only_consent_manager(monkeypatch):
    """The 2.4.0 consent additions were undone; only UMP remains."""
    import flet_ads as fta

    made = []

    class _Consent:
        def __init__(self):
            made.append(self)
            self.calls = []

        async def request_consent_info_update(self):
            self.calls.append("info")

        async def load_and_show_consent_form_if_required(self):
            self.calls.append("form")

        async def can_request_ads(self):
            self.calls.append("can")
            return True

    def _not_allowed(*args, **kwargs):
        raise AssertionError("MobileAds/RequestConfiguration must not be used")

    monkeypatch.setattr(fta, "ConsentManager", _Consent)
    monkeypatch.setattr(fta, "MobileAds", _not_allowed)
    monkeypatch.setattr(fta, "RequestConfiguration", _not_allowed)
    state.is_premium = False
    svc = _ad_service(mobile=True)

    asyncio.run(svc.gather_consent())

    assert len(made) == 1
    assert made[0].calls == ["info", "form", "can"]
    assert svc._consent_manager is made[0]
    assert not hasattr(svc, "_mobile_ads")


def test_advanced_settings_has_no_ad_privacy_or_public_api_rows():
    from screens.settings.advanced_section import build_advanced_section

    page = _FakePage(mobile=True)
    state_ = types.SimpleNamespace(logtostderr=True)
    services = types.SimpleNamespace(
        ad_service=_ad_service(mobile=True), storage=None
    )
    column = build_advanced_section(page, state_, services)
    text = " ".join(_flatten(column))
    assert "Log to Stderr" in text
    assert "Public API" not in text
    assert "Privacy" not in text


def test_ad_placement_rules_in_screens():
    root = _HERE.parent / "src"
    settings = (root / "screens/settings/__init__.py").read_text(encoding="utf-8")
    start = settings.index("sections: tuple")
    block = settings[start : settings.index("controls: list", start)]
    positions = [
        block.index(token)
        for token in (
            '"settings-top"',
            "build_premium_section",
            '"settings-after-premium"',
            "build_advanced_section",
            '"settings-about"',
            "build_about_section",
        )
    ]
    assert positions == sorted(positions)
    assert "settings-bottom" not in settings

    assert '"files-1", size="small"' in (
        root / "screens/files/__init__.py"
    ).read_text(encoding="utf-8")
    assert '"script-1", size="small"' in (
        root / "screens/session/script_view.py"
    ).read_text(encoding="utf-8")
    notebook = (root / "screens/session/notebook_view.py").read_text(
        encoding="utf-8"
    )
    assert '"notebook-export-1", size="small"' in notebook
    assert "notebook-bottom-1" not in notebook
    assert "insert_periodic_ads(" in notebook
    assert "notebook-ads" in notebook


def test_public_api_toggle_removed():
    root = _HERE.parent / "src"
    assert "STORAGE_USE_PUBLIC_API" not in (
        root / "core/constants.py"
    ).read_text(encoding="utf-8")
    assert "use_public_api" not in (root / "core/state.py").read_text(
        encoding="utf-8"
    )
    cli_state = (root / "services/colab/cli_state.py").read_text(
        encoding="utf-8"
    )
    assert "set_use_public_api" not in cli_state
    advanced = (root / "screens/settings/advanced_section.py").read_text(
        encoding="utf-8"
    )
    assert "Public API" not in advanced
    assert "Privacy" not in advanced


# ── 2.4.1 glass-framed native ads ───────────────────────────────────────────


def test_glass_native_ad_wraps_in_glass_card_with_glass_template(monkeypatch):
    from components import native_ad
    from core import tokens
    from core.theme import AppColors, adaptive_glass_bg, adaptive_glass_border

    built = _spy_native_ad(monkeypatch)
    page = _FakePage(mobile=True)
    state.is_premium = False

    wrapper = native_ad.glass_native_ad("glass-slot", size="medium", page=page)

    assert len(built) == 1
    assert built[0]["template_style"].bgcolor == AppColors.LIGHT_GLASS_BG
    assert wrapper.bgcolor == adaptive_glass_bg(page)
    assert wrapper.border_radius == tokens.RADIUS_LG
    assert wrapper.border is not None
    assert wrapper.border.top.color == adaptive_glass_border(page)
    assert wrapper.margin.left == tokens.SPACE_LG
    assert wrapper.margin.top == tokens.SPACE_XS
    assert wrapper.content is not None


def test_glass_native_ad_returns_zero_without_empty_card(monkeypatch):
    from components import native_ad

    built = _spy_native_ad(monkeypatch)
    page = _FakePage(mobile=True)
    state.is_premium = True
    hidden = native_ad.glass_native_ad("premium-slot", page=page)
    assert built == []
    assert hidden.width == 0 and hidden.height == 0
    assert hidden.bgcolor is None
    assert hidden.border is None
    assert hidden.border_radius is None

    state.is_premium = False
    desktop = _FakePage(mobile=False)
    hidden_desktop = native_ad.glass_native_ad("desktop-slot", page=desktop)
    assert built == []
    assert hidden_desktop.width == 0 and hidden_desktop.height == 0
    assert hidden_desktop.bgcolor is None

    # Build failure is cached as zero; the wrapper must still stay empty.
    import flet_ads as fta

    def _boom(*args, **kwargs):
        raise RuntimeError("no ads")

    monkeypatch.setattr(fta, "NativeAd", _boom)
    native_ad.clear_native_ad_pool()
    failed = native_ad.glass_native_ad("failed-slot", page=page)
    again = native_ad.glass_native_ad("failed-slot", page=page)
    for control in (failed, again):
        assert control.width == 0 and control.height == 0
        assert control.bgcolor is None and control.border is None


def test_glass_native_ad_session_variant_matches_session_card(monkeypatch):
    from components import native_ad
    from core import tokens
    from core.theme import adaptive_glass_bg, adaptive_glass_border

    built = _spy_native_ad(monkeypatch)
    page = _FakePage(mobile=True)
    state.is_premium = False

    wrapper = native_ad.glass_native_ad(
        "sessions-1", size="medium", page=page, variant="session"
    )

    assert len(built) == 1
    assert wrapper.border_radius == tokens.RADIUS_MD
    assert wrapper.padding.left == tokens.SPACE_LG
    assert wrapper.padding.top == tokens.SPACE_MD
    assert wrapper.bgcolor == adaptive_glass_bg(page)
    assert wrapper.border.top.color == adaptive_glass_border(page)
    assert wrapper.margin.top == tokens.SPACE_MD
    assert wrapper.margin.bottom == 0


def test_glass_and_bare_pool_keys_are_separate_and_follow_theme(monkeypatch):
    import flet as ft

    from components import native_ad
    from core.theme import AppColors

    built = _spy_native_ad(monkeypatch)
    page = _FakePage(mobile=True)
    state.is_premium = False

    bare = native_ad.pooled_native_ad("pool-slot", size="medium", page=page)
    glass = native_ad.pooled_native_ad(
        "pool-slot", size="medium", page=page, framed=True
    )

    assert len(built) == 2
    assert built[0]["template_style"].bgcolor == AppColors.LIGHT_BG
    assert built[1]["template_style"].bgcolor == AppColors.LIGHT_GLASS_BG
    assert bare is native_ad.pooled_native_ad(
        "pool-slot", size="medium", page=page
    )
    assert glass is native_ad.pooled_native_ad(
        "pool-slot", size="medium", page=page, framed=True
    )

    # Theme change builds a fresh framed template with dark glass colors.
    page.theme_mode = ft.ThemeMode.DARK
    dark = native_ad.pooled_native_ad(
        "pool-slot", size="medium", page=page, framed=True
    )
    assert len(built) == 3
    assert built[2]["template_style"].bgcolor == AppColors.DARK_GLASS_BG
    assert dark is not glass


def test_glass_ad_placement_rules():
    root = _HERE.parent / "src"

    settings = (root / "screens/settings/__init__.py").read_text(encoding="utf-8")
    assert settings.count("glass_native_ad(") == 3  # 3 SPONSOR slots
    assert 'pooled_native_ad("settings' not in settings

    home = (root / "screens/home/__init__.py").read_text(encoding="utf-8")
    assert 'glass_native_ad("home-1"' in home
    assert 'glass_native_ad("home-2"' in home

    selector = (root / "screens/session_selector.py").read_text(encoding="utf-8")
    assert 'glass_native_ad(' in selector
    assert 'variant="session"' in selector

    history = (root / "screens/history/__init__.py").read_text(encoding="utf-8")
    assert 'glass_native_ad("history-1"' in history

    for rel, slot in (
        ("screens/files/__init__.py", '"files-1"'),
        ("screens/session/script_view.py", '"script-1"'),
        ("screens/session/terminal_panel.py", '"terminal-1"'),
        ("screens/session/notebook_view.py", '"notebook-export-1"'),
    ):
        src = (root / rel).read_text(encoding="utf-8")
        assert slot in src
        assert "glass_native_ad" not in src

    assistant = (root / "screens/assistant_view.py").read_text(encoding="utf-8")
    assert "glass_native_ad" not in assistant
