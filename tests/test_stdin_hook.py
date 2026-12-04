"""The stdin dialog must close when the execution is cancelled."""

from __future__ import annotations

import threading

from core.stdin_hook import show_stdin_dialog


class _Page:
    def __init__(self):
        self.dialogs = []
        self.updated = 0

    def run_task(self, *_args, **_kwargs):
        return None

    def show_dialog(self, dialog):
        self.dialogs.append(dialog)

    def update(self):
        self.updated += 1


def test_cancelled_stdin_returns_empty_without_waiting():
    cancel = threading.Event()
    cancel.set()
    page = _Page()

    result = show_stdin_dialog(page, "name?", cancel_event=cancel)

    assert result == ""
    assert page.dialogs == [], "a cancelled request must not open a dialog"
