"""The stdin dialog must close when the execution is cancelled."""

from __future__ import annotations

import asyncio
import threading
import time

import flet as ft
import pytest

from core.stdin_hook import show_stdin_dialog


@pytest.fixture(autouse=True)
def _noop_dialog_update(monkeypatch):
    # The fake page does not attach controls to a real Page, so Flet's
    # dialog.update() parent walk is a no-op here.
    monkeypatch.setattr(ft.AlertDialog, "update", lambda self: None)

_DRIVE_PROMPT = (
    "Google Drive Authorization Required\n\n"
    "https://accounts.google.com/o/oauth2/v2/auth?"
    "redirect_uri=https%3A%2F%2Fcolab.research.google.com%2Ftun%2Fm%2F"
    "authorize-for-drive-credentials-ephem&state=x"
)

_GCP_PROMPT = (
    "Google Cloud Authorization Required\n\n"
    "https://accounts.google.com/o/oauth2/v2/auth?"
    "redirect_uri=https%3A%2F%2Fcolab.research.google.com%2Ftun%2Fm%2F"
    "authorize-for-cloud-credentials-ephem&state=x"
)


class _Page:
    def __init__(self):
        self.dialogs = []
        self.updated = 0

    def run_task(self, handler, *args, **kwargs):
        result = handler(*args, **kwargs)
        if asyncio.iscoroutine(result):
            asyncio.run(result)

    def show_dialog(self, dialog):
        dialog.open = True
        self.dialogs.append(dialog)

    def pop_dialog(self):
        for dialog in reversed(self.dialogs):
            if getattr(dialog, "open", False):
                dialog.open = False
                self.updated += 1
                return dialog
        return None

    def update(self):
        self.updated += 1


def _start(page, prompt, **kwargs):
    result = {}

    def _run():
        result["value"] = show_stdin_dialog(page, prompt, **kwargs)

    worker = threading.Thread(target=_run, daemon=True)
    worker.start()
    deadline = time.monotonic() + 2
    while not page.dialogs and time.monotonic() < deadline:
        time.sleep(0.01)
    assert page.dialogs, "the stdin dialog never opened"
    return worker, result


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


def test_drive_confirm_keeps_verifying_until_hook_closes_it():
    page = _Page()
    snacks = []
    completion = {}
    worker, result = _start(
        page,
        _DRIVE_PROMPT,
        snack_func=snacks.append,
        on_complete=completion,
    )
    dialog = page.dialogs[0]
    assert completion["outcome"]["value"] == "pending"

    dialog.actions[1].on_click(None)  # Confirm & Continue
    worker.join(2)
    assert not worker.is_alive()
    assert result["value"] == ""
    assert completion["outcome"]["value"] == "confirmed"
    assert dialog.open is True
    assert dialog.title.value == "Verifying Authorization..."

    # Drive hook closes the dialog once propagation finishes.
    completion["fn"](True, None)
    assert dialog.open is False
    assert completion["outcome"]["value"] == "closed"
    assert any("authorized successfully" in s for s in snacks)


def test_drive_initial_cancel_never_confirms():
    page = _Page()
    snacks = []
    completion = {}
    worker, result = _start(
        page,
        _DRIVE_PROMPT,
        snack_func=snacks.append,
        on_complete=completion,
    )
    dialog = page.dialogs[0]

    dialog.actions[0].on_click(None)  # Cancel
    worker.join(2)
    assert not worker.is_alive()
    assert result["value"] == ""
    assert completion["outcome"]["value"] == "cancelled"
    assert dialog.open is False
    assert any("Authorization cancelled" in s for s in snacks)


def test_drive_cancel_during_verifying_marks_cancelled_and_closes():
    page = _Page()
    snacks = []
    completion = {}
    worker, _ = _start(
        page,
        _DRIVE_PROMPT,
        snack_func=snacks.append,
        on_complete=completion,
    )
    dialog = page.dialogs[0]
    dialog.actions[1].on_click(None)
    worker.join(2)
    assert completion["outcome"]["value"] == "confirmed"
    assert dialog.open is True

    dialog.actions[0].on_click(None)  # Cancel in verifying state
    assert completion["outcome"]["value"] == "cancelled"
    assert dialog.open is False
    assert any("Authorization cancelled" in s for s in snacks)


def test_drive_back_dismiss_marks_cancelled():
    page = _Page()
    completion = {}
    worker, result = _start(page, _DRIVE_PROMPT, on_complete=completion)
    page.dialogs[0].on_dismiss(None)
    worker.join(2)
    assert not worker.is_alive()
    assert result["value"] == ""
    assert completion["outcome"]["value"] == "cancelled"


def test_non_oauth_cancel_returns_empty_value():
    page = _Page()
    worker, result = _start(page, "Enter verification code")
    dialog = page.dialogs[0]
    dialog.actions[0].on_click(None)
    worker.join(2)
    assert not worker.is_alive()
    assert result["value"] == ""
    assert dialog.open is False


def test_gcp_ephemeral_prompt_confirm_and_completion():
    page = _Page()
    snacks = []
    completion = {}
    worker, result = _start(
        page,
        _GCP_PROMPT,
        snack_func=snacks.append,
        on_complete=completion,
        ephemeral_kind="gcp",
    )
    dialog = page.dialogs[0]
    texts = [getattr(c, "value", "") for c in dialog.content.controls]
    assert any("Google Cloud Authorization Required" in t for t in texts)

    dialog.actions[1].on_click(None)  # Confirm & Continue
    worker.join(2)
    assert not worker.is_alive()
    assert result["value"] == ""
    assert completion["outcome"]["value"] == "confirmed"
    assert dialog.open is True
    assert dialog.title.value == "Verifying Authorization..."

    completion["fn"](True, None)
    assert dialog.open is False
    assert completion["outcome"]["value"] == "closed"
    assert any("Google Cloud authorized successfully" in s for s in snacks)
