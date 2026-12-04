"""`colab run`: fresh VM lifecycle including the keep/release contract."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from services.fresh_vm import run_on_fresh_vm


class FakeColab:
    def __init__(
        self,
        fail: bool = False,
        fail_new: bool = False,
        cancel_on_new: bool = False,
    ):
        self.calls = []
        self.fail = fail
        self.fail_new = fail_new
        self.cancel_on_new = cancel_on_new
        self._cancel_event = threading.Event()

    async def new_session(self, **kwargs):
        self.calls.append(("new", kwargs))
        if self.cancel_on_new:
            self._cancel_event.set()
        if self.fail_new:
            raise RuntimeError("provision boom")
        return {"name": kwargs["name"]}

    async def exec_code(self, code, name, **kwargs):
        self.calls.append(("exec", code, name, kwargs))
        if self.fail:
            raise RuntimeError("boom")
        return []

    async def stop_session(self, name, **kwargs):
        self.calls.append(("stop", name, kwargs))
        return True


def _state():
    return SimpleNamespace(
        auth_method="oauth2",
        default_gpu="T4",
        default_tpu="",
        default_high_mem=False,
        default_timeout=30,
    )


def test_fresh_vm_runs_then_stops_by_default():
    colab = FakeColab()
    created = []
    output = []

    name = asyncio.run(
        run_on_fresh_vm(
            colab,
            _state(),
            "print(1)",
            keep=False,
            on_output=output.append,
            on_created=created.append,
        )
    )

    assert name.startswith("run-")
    assert created == [name]
    kinds = [call[0] for call in colab.calls]
    assert kinds == ["new", "exec", "stop"]
    assert colab.calls[0][1]["gpu"] == "T4"
    assert colab.calls[1][2] == name
    assert output == []


def test_keep_leaves_the_vm_running():
    colab = FakeColab()

    asyncio.run(
        run_on_fresh_vm(
            colab, _state(), "print(1)", keep=True, on_output=lambda _o: None
        )
    )

    assert [call[0] for call in colab.calls] == ["new", "exec"]


def test_a_failed_script_still_stops_the_vm():
    colab = FakeColab(fail=True)

    with pytest.raises(RuntimeError):
        asyncio.run(
            run_on_fresh_vm(
                colab, _state(), "print(1)", keep=False, on_output=lambda _o: None
            )
        )

    assert [call[0] for call in colab.calls] == ["new", "exec", "stop"]


def test_stop_during_provisioning_skips_the_script_and_stops_the_vm():
    colab = FakeColab(cancel_on_new=True)

    with pytest.raises(RuntimeError, match="cancelled"):
        asyncio.run(
            run_on_fresh_vm(
                colab, _state(), "print(1)", keep=False, on_output=lambda _o: None
            )
        )

    assert [call[0] for call in colab.calls] == ["new", "stop"]
    assert colab.calls[-1][2]["reason"] == "fresh_vm_run"
    assert not colab._cancel_event.is_set()


def test_a_provisioning_failure_attempts_cleanup():
    colab = FakeColab(fail_new=True)

    with pytest.raises(RuntimeError, match="provision boom"):
        asyncio.run(
            run_on_fresh_vm(
                colab, _state(), "print(1)", keep=False, on_output=lambda _o: None
            )
        )

    assert [call[0] for call in colab.calls] == ["new", "stop"]
    assert colab.calls[-1][2]["reason"] == "fresh_vm_provision_failed"


def test_a_stop_during_a_failed_provision_does_not_leak_into_the_next_run():
    colab = FakeColab(fail_new=True, cancel_on_new=True)

    with pytest.raises(RuntimeError, match="provision boom"):
        asyncio.run(
            run_on_fresh_vm(
                colab, _state(), "print(1)", keep=False, on_output=lambda _o: None
            )
        )

    assert not colab._cancel_event.is_set()
    assert [call[0] for call in colab.calls] == ["new", "stop"]


def test_a_raising_created_callback_still_stops_the_vm():
    colab = FakeColab()

    def _boom(_name):
        raise RuntimeError("ui unmounted")

    asyncio.run(
        run_on_fresh_vm(
            colab,
            _state(),
            "print(1)",
            keep=False,
            on_output=lambda _o: None,
            on_created=_boom,
        )
    )

    assert [call[0] for call in colab.calls] == ["new", "exec", "stop"]
