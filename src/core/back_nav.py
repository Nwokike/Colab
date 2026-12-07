"""Android system-Back hierarchy.

One place decides what a Back press means, so the shell handler and its tests
cannot disagree. Dialogs are not listed: Flutter pops the dialog route before
the view confirmation runs, and the stdin dialog unblocks itself on dismiss.
"""

from __future__ import annotations


def back_target(*, active_subview: str, current_tab: int, view_count: int) -> str:
    """Return ``"home"``, ``"assistant"`` or ``"exit"`` for a Back press.

    - A fullscreen subview (session/files/history) returns to the dashboard.
    - A non-Home tab returns to Home first.
    - A retained assistant view is minimized, keeping its transcript/turn.
    - Only the Home dashboard lets Android finish the activity.
    """
    if active_subview:
        return "home"
    if current_tab != 0:
        return "home"
    if view_count > 1:
        return "assistant"
    return "exit"
