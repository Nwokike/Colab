"""AdMob service — native ads, interstitial preloading, and rewarded ads.

Flet 1.2 / flet-ads 1.2 gives each ad type its own lifecycle:

* Interstitials are kept ready by ``AdPreloader`` (buffer of two), so a
  natural break is filled without a manual single-use dance.
* The wallet top-up uses a real ``RewardedAd`` and grants only when
  ``on_reward`` fires — closing early grants nothing.
* Native ads are built by ``components/native_ad.py`` directly in the app's
  theme; this service owns the AdMob SDK services (consent, settings).
"""

from __future__ import annotations

import inspect
import logging
import time
from collections.abc import Callable

import flet as ft

from core.constants import (
    AD_INTERSTITIAL_UNIT_ID,
    AD_REWARDED_UNIT_ID,
    AD_TEST_DEVICE_IDS,
)
from core.state import state

logger = logging.getLogger(__name__)

try:
    import flet_ads as fta

    _HAS_ADS = True
except ImportError:
    _HAS_ADS = False


class AdService:
    """Manages AdMob consent, interstitial preloading and rewarded ads."""

    MIN_INTERSTITIAL_GAP = 60.0  # seconds between interstitials (all call sites)

    USE_TEST_IDS = False  # Production AdMob IDs active

    INTERSTITIAL_ID_ANDROID_TEST = "ca-app-pub-3940256099942544/1033173712"
    REWARDED_ID_ANDROID_TEST = "ca-app-pub-3940256099942544/5224354917"

    def __init__(self, page: ft.Page):
        self.page = page
        self._can_request_ads: bool = True
        self._consent_manager = None
        self._mobile_ads = None

        # Interstitial preloader state.
        self._interstitial_preloader = None
        self._interstitial_showing = False
        self._interstitial_callback: Callable | None = None

        # Rewarded ad state (one reusable RewardedAd service).
        self._rewarded_ad = None
        self._rewarded_loading = False
        self._rewarded_loaded = False
        self._rewarded_showing = False
        self._rewarded_pending_show = False
        self._rewarded_earned = False
        self._rewarded_on_reward: Callable | None = None
        self._rewarded_on_failure: Callable | None = None

    @property
    def interstitial_id(self) -> str:
        if self.USE_TEST_IDS:
            return self.INTERSTITIAL_ID_ANDROID_TEST
        return AD_INTERSTITIAL_UNIT_ID

    @property
    def rewarded_id(self) -> str:
        if self.USE_TEST_IDS:
            return self.REWARDED_ID_ANDROID_TEST
        return AD_REWARDED_UNIT_ID

    @property
    def _premium(self) -> bool:
        """True when the user owns Kiri premium: no ads, ever."""
        try:
            from core.state import state

            return bool(getattr(state, "is_premium", False))
        except Exception:
            return False

    def _is_mobile(self) -> bool:
        try:
            return not self.page.web and self.page.platform.is_mobile()
        except (
            ValueError,
            TypeError,
            OSError,
            RuntimeError,
            ConnectionError,
            ImportError,
        ):
            return False

    def _can_show_ads(self) -> bool:
        return bool(_HAS_ADS and self._is_mobile() and not self._premium)

    # ── Helpers ──────────────────────────────────────────────────────────────

    def _add_service(self, service) -> None:
        try:
            if service not in self.page.services:
                self.page.services.append(service)
        except Exception:
            pass

    @staticmethod
    def _log_ad_error(kind: str, e) -> None:
        message = getattr(e, "message", None) or getattr(e, "data", e)
        logger.warning(
            "%s error: %s (code=%s domain=%s)",
            kind,
            message,
            getattr(e, "code", None),
            getattr(e, "domain", None),
        )

    async def _run_callback(self, callback: Callable | None) -> None:
        if callback is None:
            return
        try:
            result = callback()
            if inspect.isawaitable(result):
                await result
        except Exception:
            logger.exception("Ad callback failed")

    def _schedule_callback(self, callback: Callable | None) -> None:
        if callback is None:
            return
        try:
            self.page.run_task(self._run_callback, callback)
        except Exception:
            logger.debug("Could not schedule ad callback", exc_info=True)

    # ── Consent Management (UMP) + MobileAds ─────────────────────────────────

    async def gather_consent(self):
        """Run UMP consent flow. Only shows UI in regulated regions (EEA/UK)."""
        if self._premium or not _HAS_ADS or not self._is_mobile():
            self._can_request_ads = True
            return
        try:
            self._mobile_ads = fta.MobileAds()
            self._add_service(self._mobile_ads)
            if AD_TEST_DEVICE_IDS:
                await self._mobile_ads.update_request_configuration(
                    fta.RequestConfiguration(
                        test_device_ids=list(AD_TEST_DEVICE_IDS)
                    )
                )
            self.page.run_task(self._log_sdk_info)
        except Exception as e:
            logger.debug("MobileAds setup skipped: %s", e)

        try:
            # Flet 1.2 auto-registers services, but keeping a strong reference
            # on the page keeps the consent flow alive across garbage collection.
            self._consent_manager = fta.ConsentManager()
            self._add_service(self._consent_manager)
            await self._consent_manager.request_consent_info_update()
            await self._consent_manager.load_and_show_consent_form_if_required()
            self._can_request_ads = await self._consent_manager.can_request_ads()
        except Exception as e:
            logger.warning("UMP consent flow failed, defaulting to allow ads: %s", e)
            self._can_request_ads = True

    async def _log_sdk_info(self) -> None:
        try:
            version = await self._mobile_ads.get_version()
            logger.info("Google Mobile Ads SDK %s", version)
        except Exception:
            logger.debug("Could not read Mobile Ads SDK version", exc_info=True)

    async def show_privacy_options(self):
        """Show privacy options form if required by regulation (GDPR)."""
        if not self._consent_manager:
            return
        try:
            status = (
                await self._consent_manager.get_privacy_options_requirement_status()
            )
            if status == fta.PrivacyOptionsRequirementStatus.REQUIRED:
                await self._consent_manager.show_privacy_options_form()
                self._can_request_ads = await self._consent_manager.can_request_ads()
        except Exception:
            pass

    # ── Interstitial ─────────────────────────────────────────────────────────

    def _ensure_interstitial_preloader(self):
        if self._interstitial_preloader is not None:
            return self._interstitial_preloader
        if not self._can_show_ads():
            return None
        try:
            preloader = fta.AdPreloader(
                unit_id=self.interstitial_id,
                ad_format=fta.PreloadAdFormat.INTERSTITIAL,
                buffer_size=2,
                on_error=lambda e: self._log_ad_error("InterstitialAd", e),
                on_exhausted=lambda e: logger.debug(
                    "Interstitial preloader buffer exhausted"
                ),
                on_close=self._handle_interstitial_close,
            )
            self._add_service(preloader)
            self._interstitial_preloader = preloader
            return preloader
        except Exception as e:
            logger.warning("Failed to create interstitial preloader: %s", e)
            return None

    async def preload_interstitial(self, on_close: Callable | None = None):
        """Ensure the interstitial preloader exists (kept for boot callers)."""
        if not self._can_show_ads():
            return
        if on_close is not None:
            self._interstitial_callback = on_close
        self._ensure_interstitial_preloader()

    def _handle_interstitial_close(self, e=None) -> None:
        self._interstitial_showing = False
        cb = self._interstitial_callback
        self._interstitial_callback = None
        self._schedule_callback(cb)

    async def show_interstitial(self, on_close: Callable | None = None) -> bool:
        """Show a preloaded interstitial, respecting the 60s global gap.

        If an ad cannot be shown (desktop/web, premium, no fill, gap active),
        ``on_close``—when given—runs immediately, so gated actions such as
        Downloads and Export never silently do nothing.
        """
        if not self._can_show_ads():
            await self._run_callback(on_close)
            return False
        now = time.time()
        if now - state.last_interstitial_ts < self.MIN_INTERSTITIAL_GAP:
            await self._run_callback(on_close)
            return False
        preloader = self._ensure_interstitial_preloader()
        if preloader is None:
            await self._run_callback(on_close)
            return False
        self._interstitial_callback = on_close
        try:
            await preloader.show()
        except Exception as exc:
            logger.warning("Interstitial show failed: %s", exc)
            cb = self._interstitial_callback
            self._interstitial_callback = None
            await self._run_callback(cb)
            return False
        self._interstitial_showing = True
        # The gap is spent only by an impression that really fired.
        state.last_interstitial_ts = now
        return True

    # ── Rewarded Ad (wallet credits) ─────────────────────────────────────────

    def _ensure_rewarded_ad(self):
        if self._rewarded_ad is not None:
            return self._rewarded_ad
        if not self._can_show_ads():
            return None
        try:
            ad = fta.RewardedAd(
                unit_id=self.rewarded_id,
                on_load=lambda e: self.page.run_task(self._handle_rewarded_loaded),
                on_error=lambda e: self.page.run_task(
                    self._handle_rewarded_error, e
                ),
                on_reward=lambda e: self.page.run_task(
                    self._handle_rewarded_reward, e
                ),
                on_close=lambda e: self.page.run_task(self._handle_rewarded_close),
            )
            self._add_service(ad)
            self._rewarded_ad = ad
            # A new FullScreenAd service starts loading its first ad on mount.
            self._rewarded_loading = True
            return ad
        except Exception as e:
            logger.warning("Failed to create RewardedAd: %s", e)
            return None

    async def show_rewarded_ad(
        self,
        on_reward: Callable,
        on_failure: Callable | None = None,
    ) -> bool:
        """Request the wallet's rewarded ad.

        Returns True when the ad is shown or queued to show on load. The
        reward callback runs only from ``RewardedAd.on_reward``; closing the
        ad early calls ``on_failure`` (when supplied) and grants nothing.
        """
        if not self._can_show_ads():
            logger.info("No rewarded ad available - granting nothing")
            return False
        if self._rewarded_showing or self._rewarded_pending_show:
            return False
        self._rewarded_on_reward = on_reward
        self._rewarded_on_failure = on_failure
        self._rewarded_earned = False
        ad = self._ensure_rewarded_ad()
        if ad is None:
            self._clear_rewarded_callbacks()
            return False
        if self._rewarded_loaded and not self._rewarded_loading:
            try:
                await ad.show()
            except Exception as exc:
                logger.warning("RewardedAd show failed: %s", exc)
                self._rewarded_loaded = False
                await self._fail_rewarded()
                return False
            self._rewarded_loaded = False
            self._rewarded_showing = True
            return True
        self._rewarded_pending_show = True
        if not self._rewarded_loading:
            self._rewarded_loading = True
            try:
                await ad.load()
            except Exception as exc:
                logger.warning("RewardedAd load request failed: %s", exc)
                self._rewarded_loading = False
                self._rewarded_pending_show = False
                await self._fail_rewarded()
                return False
        return True

    def _clear_rewarded_callbacks(self) -> None:
        self._rewarded_on_reward = None
        self._rewarded_on_failure = None

    async def _fail_rewarded(self) -> None:
        self._rewarded_pending_show = False
        self._rewarded_showing = False
        cb = self._rewarded_on_failure
        self._clear_rewarded_callbacks()
        await self._run_callback(cb)

    async def _handle_rewarded_loaded(self) -> None:
        self._rewarded_loading = False
        self._rewarded_loaded = True
        if not self._rewarded_pending_show or self._rewarded_ad is None:
            return
        self._rewarded_pending_show = False
        try:
            await self._rewarded_ad.show()
        except Exception as exc:
            logger.warning("RewardedAd show-on-load failed: %s", exc)
            self._rewarded_loaded = False
            await self._fail_rewarded()
            return
        self._rewarded_loaded = False
        self._rewarded_showing = True

    async def _handle_rewarded_reward(self, e=None) -> None:
        if self._rewarded_earned:
            return
        self._rewarded_earned = True
        cb = self._rewarded_on_reward
        self._rewarded_on_reward = None
        self._rewarded_on_failure = None
        await self._run_callback(cb)

    async def _handle_rewarded_error(self, e) -> None:
        self._log_ad_error("RewardedAd", e)
        self._rewarded_loading = False
        self._rewarded_loaded = False
        if self._rewarded_pending_show or self._rewarded_showing:
            await self._fail_rewarded()

    async def _handle_rewarded_close(self) -> None:
        was_showing = self._rewarded_showing
        earned = self._rewarded_earned
        self._rewarded_showing = False
        self._rewarded_pending_show = False
        self._rewarded_loaded = False
        self._rewarded_earned = False
        if was_showing and not earned:
            # Closed before the reward was earned: unlock the wallet button
            # again without granting credits.
            await self._fail_rewarded()
        else:
            self._clear_rewarded_callbacks()
