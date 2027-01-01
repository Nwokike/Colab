"""Drive mount / GCP auth modal cancellation and dialog cleanup."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from screens.session import vm_ops


class _Page:
    def __init__(self):
        self.dialogs = []
        self.updates = 0

    def show_dialog(self, dialog):
        dialog.open = True
        self.dialogs.append(dialog)

    def update(self):
        self.updates += 1


class _Service:
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancel_calls = 0

    async def mount_drive(self, *args, **kwargs):
        self.started.set()
        await self.release.wait()
        return False

    async def auth_gcp_on_vm(self, *args, **kwargs):
        self.started.set()
        await self.release.wait()
        return False

    def cancel(self):
        self.cancel_calls += 1
        self.release.set()


def test_mount_drive_cancel_cancels_execution_and_closes_dialog():
    async def _run():
        page = _Page()
        service = _Service()
        state = SimpleNamespace(drive_mount_path="/content/drive", auth_method="oauth2")
        task = asyncio.create_task(
            vm_ops.on_mount_drive(page, "sess", service, state)
        )
        await service.started.wait()
        dialog = page.dialogs[-1]
        assert dialog.open is True

        dialog.actions[0].on_click(None)
        await task

        assert service.cancel_calls == 1
        assert dialog.open is False

    asyncio.run(_run())


def test_auth_gcp_cancel_cancels_execution_and_closes_dialog():
    async def _run():
        page = _Page()
        service = _Service()
        state = SimpleNamespace(auth_method="oauth2")
        task = asyncio.create_task(vm_ops.on_auth_gcp(page, "sess", service, state))
        await service.started.wait()
        dialog = page.dialogs[-1]
        assert dialog.open is True

        dialog.actions[0].on_click(None)
        await task

        assert service.cancel_calls == 1
        assert dialog.open is False

    asyncio.run(_run())
