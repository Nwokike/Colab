"""NativeAd — canonical native ad builder and screen-level pool (mobile only).

Flet 1.2's ``flet_ads.NativeAd`` renders a Google native template in the
app's own colors and fonts. There is no glass container: the ad itself is
styled with the page surface/text colors so it sits inside the layout as
part of the app rather than as a boxed-off banner.

Two template sizes exist in flet-ads 1.2 (there is no LARGE template):

* ``small`` — a 100dp row with icon, text and button. Used in the terminal
  and for alternating slots.
* ``medium`` — a 350dp card with an image/video. Used for primary slots.

Ads are constructed once per ``(slot, size, theme)`` and reused across
re-renders so a live ad is never rebuilt or re-requested. Premium users and
desktop/web builds get a zero-size container without constructing an ad.
"""

from __future__ import annotations

import logging

import flet as ft
from flet import Control

from core import tokens
from core.constants import AD_NATIVE_UNIT_ID
from core.styles import glass_card
from core.theme import (
    AppColors,
    adaptive_glass_bg,
    adaptive_glass_border,
    is_light_theme,
)

logger = logging.getLogger(__name__)

NATIVE_SMALL = "small"
NATIVE_MEDIUM = "medium"
_VALID_SIZES = (NATIVE_SMALL, NATIVE_MEDIUM)

# Pool key: (slot, size, light_theme, framed). Including the theme means a
# light/dark switch builds a fresh ad with the right colors instead of reusing
# stale template colors; framed separates glass-surface ads from bare ones.
_AD_POOL: dict[tuple[str, str, bool, bool], Control] = {}


def _resolve_page(page: ft.Page | None) -> ft.Page | None:
    if page is not None:
        return page
    try:
        from flet import context

        return context.page
    except Exception:
        return None


def _is_mobile(page: ft.Page | None) -> bool:
    try:
        return bool(page) and not getattr(page, "web", False) and page.platform.is_mobile()
    except Exception:
        return False


def _is_premium() -> bool:
    from core.state import state

    return bool(getattr(state, "is_premium", False))


def _zero() -> Control:
    return ft.Container(width=0, height=0)


def _is_zero(control: Control) -> bool:
    """True when ``control`` is the hidden placeholder from ``_zero``."""
    return (
        isinstance(control, ft.Container)
        and getattr(control, "width", None) == 0
        and getattr(control, "height", None) == 0
        and getattr(control, "content", None) is None
    )


def _log_ad_error(e) -> None:
    """Log the structured AdErrorEvent fields (message, code, domain)."""
    message = getattr(e, "message", None) or getattr(e, "data", e)
    logger.warning(
        "NativeAd load error: %s (code=%s domain=%s)",
        message,
        getattr(e, "code", None),
        getattr(e, "domain", None),
    )


def _template_style(fta, size: str, light: bool, framed: bool = False):
    text = AppColors.LIGHT_TEXT if light else AppColors.DARK_TEXT
    dim = AppColors.LIGHT_TEXT_DIM if light else AppColors.DARK_TEXT_DIM
    accent = AppColors.LIGHT_PRIMARY if light else AppColors.DARK_PRIMARY
    if framed:
        bg = AppColors.LIGHT_GLASS_BG if light else AppColors.DARK_GLASS_BG
    else:
        bg = AppColors.LIGHT_BG if light else AppColors.DARK_BG
    is_small = size == NATIVE_SMALL
    template_type = (
        fta.NativeAdTemplateType.SMALL if is_small else fta.NativeAdTemplateType.MEDIUM
    )
    return fta.NativeAdTemplateStyle(
        template_type=template_type,
        bgcolor=bg,
        primary_text_style=fta.NativeAdTemplateTextStyle(
            size=tokens.FONT_LG,
            color=text,
            font_style=fta.NativeAdTemplateFontStyle.BOLD,
        ),
        secondary_text_style=fta.NativeAdTemplateTextStyle(
            size=tokens.FONT_SM,
            color=dim,
            font_style=fta.NativeAdTemplateFontStyle.NORMAL,
        ),
        tertiary_text_style=fta.NativeAdTemplateTextStyle(
            size=tokens.FONT_SM,
            color=dim,
        ),
        call_to_action_text_style=fta.NativeAdTemplateTextStyle(
            size=tokens.FONT_SM,
            color=ft.Colors.WHITE,
            bgcolor=accent,
            font_style=fta.NativeAdTemplateFontStyle.BOLD,
        ),
    )


def build_native_ad(
    page: ft.Page | None = None,
    *,
    size: str = NATIVE_MEDIUM,
    framed: bool = False,
) -> Control:
    """Build one themed ``NativeAd`` (no glass/chrome wrapper).

    ``framed`` uses the glass surface color inside the ad template so it
    blends when placed inside ``glass_native_ad``'s card.

    Returns a zero-size container on desktop/web, for premium users, or when
    flet-ads is unavailable, so shared screens stay safe.
    """
    size = str(size or NATIVE_MEDIUM).lower()
    if size not in _VALID_SIZES:
        size = NATIVE_MEDIUM

    resolved = _resolve_page(page)
    if not _is_mobile(resolved):
        return _zero()
    if _is_premium():
        return _zero()

    try:
        import flet_ads as fta
    except Exception as e:
        logger.warning("flet_ads unavailable for NativeAd: %s", e)
        return _zero()

    light = is_light_theme(resolved)
    try:
        ad = fta.NativeAd(
            unit_id=AD_NATIVE_UNIT_ID,
            template_style=_template_style(fta, size, light, framed=framed),
            media_aspect_ratio=(
                None
                if size == NATIVE_SMALL
                else fta.NativeAdMediaAspectRatio.LANDSCAPE
            ),
            start_muted=True,
            on_load=lambda e: logger.info("NativeAd loaded (%s)", size),
            on_error=_log_ad_error,
        )
    except Exception as e:
        logger.warning("Failed to build NativeAd: %s", e)
        return _zero()

    # Plain layout wrapper only — no background, border radius or glass.
    # Framed ads sit inside glass_card, whose padding provides the inset.
    padding = (
        ft.Padding(0, 0, 0, 0)
        if framed
        else ft.Padding(0, tokens.SPACE_SM, 0, tokens.SPACE_SM)
    )
    return ft.Container(
        content=ad,
        width=float("inf"),
        padding=padding,
    )


def pooled_native_ad(
    slot: str,
    *,
    size: str = NATIVE_MEDIUM,
    page: ft.Page | None = None,
    framed: bool = False,
) -> Control:
    """Return the pooled native ad for ``slot`` (built once per theme/size)."""
    size = str(size or NATIVE_MEDIUM).lower()
    if size not in _VALID_SIZES:
        size = NATIVE_MEDIUM
    resolved = _resolve_page(page)
    if not _is_mobile(resolved) or _is_premium():
        return _zero()
    key = (slot, size, is_light_theme(resolved), bool(framed))
    ad = _AD_POOL.get(key)
    if ad is None:
        ad = build_native_ad(resolved, size=size, framed=framed)
        _AD_POOL[key] = ad
    return ad


def glass_native_ad(
    slot: str,
    *,
    size: str = NATIVE_MEDIUM,
    page: ft.Page | None = None,
    variant: str = "section",
) -> Control:
    """Return a pooled native ad wrapped in the screen's glass card style.

    Hidden ads (premium, desktop/web, no fill/failure) return their zero-size
    placeholder unchanged so no empty glass card is rendered.
    """
    ad = pooled_native_ad(slot, size=size, page=page, framed=True)
    if _is_zero(ad):
        return ad
    resolved = _resolve_page(page)
    if variant == "session":
        # Match build_session_card's geometry (session selector rows).
        return ft.Container(
            content=ad,
            padding=ft.Padding(
                tokens.SPACE_LG,
                tokens.SPACE_MD,
                tokens.SPACE_LG,
                tokens.SPACE_MD,
            ),
            border_radius=tokens.RADIUS_MD,
            bgcolor=adaptive_glass_bg(resolved),
            border=ft.Border.all(1, adaptive_glass_border(resolved)),
            margin=ft.Margin(
                tokens.SPACE_LG,
                tokens.SPACE_MD,
                tokens.SPACE_LG,
                0,
            ),
        )
    return glass_card(
        ad,
        margin=ft.Margin(
            tokens.SPACE_LG,
            tokens.SPACE_XS,
            tokens.SPACE_LG,
            tokens.SPACE_XS,
        ),
    )


def alternating_native_ad(
    slot_prefix: str, ad_index: int, *, page: ft.Page | None = None
) -> Control:
    """One ad in a Medium → Small alternation (ad_index 0 starts with Medium)."""
    size = NATIVE_MEDIUM if ad_index % 2 == 0 else NATIVE_SMALL
    return pooled_native_ad(f"{slot_prefix}-{ad_index}", size=size, page=page)


def insert_periodic_ads(
    items: list[Control],
    *,
    slot_prefix: str,
    every: int = 2,
    page: ft.Page | None = None,
) -> list[Control]:
    """Insert alternating native ads between items every ``every`` items.

    Never inserts after the last item. Sizes alternate Medium → Small → Medium
    starting with Medium at ad index 0, matching Proot-distro's pattern.
    """
    every = max(every, 1)
    out: list[Control] = []
    ad_index = 0
    for index, item in enumerate(items):
        out.append(item)
        if (index + 1) % every == 0 and index != len(items) - 1:
            out.append(alternating_native_ad(slot_prefix, ad_index, page=page))
            ad_index += 1
    return out


def clear_native_ad_pool() -> None:
    """Drop every pooled native ad (theme change / page teardown)."""
    _AD_POOL.clear()
