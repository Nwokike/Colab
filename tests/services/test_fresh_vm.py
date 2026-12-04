"""`colab run`: fresh VM lifecycle including the keep/release contract."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from services.fresh_vm import run_on_fresh_vm


class FakeColab:
    def __init__(self, fail: bool = False):
        self.calls = []
        self.fail = fail

    async def new_session(self, **kwargs):
        self.calls.append(("new", kwargs))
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
    import pytest

    colab = FakeColab(fail=True)

    with pytest.raises(RuntimeError):
        asyncio.run(
            run_on_fresh_vm(
                colab, _state(), "print(1)", keep=False, on_output=lambda _o: None
            )
        )

    assert [call[0] for call in colab.calls] == ["new", "exec", "stop"]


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
