"""The Android Back hierarchy: one decision table, no ad-hoc branches."""

from __future__ import annotations

from core.back_nav import back_target


def test_a_fullscreen_subview_returns_home():
    for subview in ("session", "history"):
        assert back_target(
            active_subview=subview, current_tab=0, view_count=1
        ) == "home"


def test_a_non_home_tab_returns_home_before_exiting():
    assert back_target(active_subview="", current_tab=4, view_count=1) == "home"


def test_the_assistant_view_is_minimized_not_exited():
    assert (
        back_target(active_subview="", current_tab=0, view_count=2) == "assistant"
    )


def test_home_dashboard_lets_android_exit():
    assert back_target(active_subview="", current_tab=0, view_count=1) == "exit"


def test_a_subview_wins_over_a_leftover_view():
    assert (
        back_target(active_subview="session", current_tab=2, view_count=2)
        == "home"
    )
