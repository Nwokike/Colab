"""The stdin dialog must close when the execution is cancelled."""

from __future__ import annotations

import asyncio
import threading
import time

from core.stdin_hook import show_stdin_dialog


class _Page:
    def __init__(self):
        self.dialogs = []
        self.updated = 0

    def run_task(self, fn, *args, **kwargs):
        asyncio.run(fn(*args, **kwargs))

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


def test_system_back_dismiss_unblocks_the_execution():
    """Android Back pops the dialog route; the kernel must get an answer."""
    page = _Page()
    result = {}

    def _run():
        result["value"] = show_stdin_dialog(page, "name?")

    worker = threading.Thread(target=_run, daemon=True)
    worker.start()
    deadline = time.monotonic() + 2
    while not page.dialogs and time.monotonic() < deadline:
        time.sleep(0.01)

    assert page.dialogs, "the stdin dialog never opened"
    page.dialogs[0].on_dismiss(None)
    worker.join(2)

    assert not worker.is_alive(), "Back did not unblock the execution"
    assert result["value"] == ""
