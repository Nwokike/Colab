"""Always-check updates: start, resume and reconnect trigger the update feed."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import flet as ft
import pytest

import main as main_mod
from core.state import state


class _FakePage:
    def __init__(self) -> None:
        self.tasks: list[tuple] = []
        self.views = [SimpleNamespace()]
        self.updates = 0

    def run_task(self, handler, *args, **kwargs):
        self.tasks.append((handler, args, kwargs))

    def update(self):
        self.updates += 1


class _Watchdog:
    def __init__(self) -> None:
        self.background = []

    def stop(self) -> None:
        pass

    def set_background(self, value: bool) -> None:
        self.background.append(value)


class _Wakelock:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def enable(self) -> None:
        self.calls.append("enable")

    async def disable(self) -> None:
        self.calls.append("disable")


class _Premium:
    async def resume_reconcile(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _restore_state():
    saved = (
        state.is_online,
        state.connectivity_status,
        state.auth_status,
        state.is_authenticated,
    )
    yield
    (
        state.is_online,
        state.connectivity_status,
        state.auth_status,
        state.is_authenticated,
    ) = saved


def _scheduled(page, handler) -> bool:
    return any(fn == handler for fn, _args, _kwargs in page.tasks)


def _lifecycle_controller(monkeypatch):
    page = _FakePage()
    controller = main_mod.AppController(page)
    controller.router_watchdog = _Watchdog()
    controller.wakelock = _Wakelock()
    controller.premium_service = _Premium()

    async def _refresh_auth_state():
        return True

    controller._refresh_auth_state = _refresh_auth_state
    monkeypatch.setattr(main_mod.atexit, "register", lambda *a, **k: None)
    controller._register_lifecycle_handlers()
    return controller, page


@pytest.mark.parametrize(
    "lifecycle_state",
    [ft.AppLifecycleState.RESUME, ft.AppLifecycleState.SHOW],
)
def test_resume_and_show_schedule_update_check(monkeypatch, lifecycle_state):
    controller, page = _lifecycle_controller(monkeypatch)
    state.is_online = False
    asyncio.run(
        page.on_app_lifecycle_state_change(SimpleNamespace(state=lifecycle_state))
    )
    assert _scheduled(page, controller.check_for_updates)


@pytest.mark.parametrize(
    "lifecycle_state",
    [
        ft.AppLifecycleState.PAUSE,
        ft.AppLifecycleState.HIDE,
        ft.AppLifecycleState.DETACH,
        ft.AppLifecycleState.INACTIVE,
    ],
)
def test_background_or_inactive_does_not_schedule_update_check(
    monkeypatch, lifecycle_state
):
    controller, page = _lifecycle_controller(monkeypatch)
    asyncio.run(
        page.on_app_lifecycle_state_change(SimpleNamespace(state=lifecycle_state))
    )
    assert not _scheduled(page, controller.check_for_updates)


def test_connectivity_restore_schedules_update_check():
    page = _FakePage()
    controller = main_mod.AppController(page)
    state.is_online = False
    controller._on_connectivity_change(
        SimpleNamespace(connectivity=[ft.ConnectivityType.WIFI])
    )
    assert state.connectivity_status == "checking"
    assert _scheduled(page, controller._bootstrap_state)
    assert _scheduled(page, controller.check_for_updates)
    assert page.updates >= 1


def test_connectivity_loss_does_not_schedule_update_check():
    page = _FakePage()
    controller = main_mod.AppController(page)
    state.is_online = True
    controller._on_connectivity_change(
        SimpleNamespace(connectivity=[ft.ConnectivityType.NONE])
    )
    assert state.is_online is False
    assert state.connectivity_status == "offline"
    assert not page.tasks
    assert page.updates >= 1


def test_online_connectivity_event_does_not_duplicate_update_check_when_already_online():
    page = _FakePage()
    controller = main_mod.AppController(page)
    state.is_online = True
    controller._on_connectivity_change(
        SimpleNamespace(connectivity=[ft.ConnectivityType.MOBILE])
    )
    assert _scheduled(page, controller._bootstrap_state)
    assert not _scheduled(page, controller.check_for_updates)
