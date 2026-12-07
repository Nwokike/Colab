"""System Back over the assistant minimizes it instead of popping blind."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from screens.assistant_view import ChatSession


def test_system_back_cancels_the_pop_and_minimizes():
    class _View:
        def __init__(self):
            self.confirmations: list[bool] = []

        async def confirm_pop(self, should_pop: bool) -> None:
            self.confirmations.append(should_pop)

    class _Session:
        def __init__(self):
            self.closed = 0

        def close(self) -> None:
            self.closed += 1

    view = _View()
    session = _Session()

    asyncio.run(
        ChatSession._on_confirm_pop(session, SimpleNamespace(control=view))
    )

    assert view.confirmations == [False], "the Flutter route pop must be cancelled"
    assert session.closed == 1, "the retained chat must be minimized"
