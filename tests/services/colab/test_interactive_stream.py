"""The app's interactive kernel loop: output, stdin, cancel, disconnects."""

from __future__ import annotations

import queue
import threading
from types import SimpleNamespace

import pytest

from services.colab import execution


class FakeChannel:
    def __init__(self):
        self.queue = queue.Queue()
        self.sent: list[dict] = []

    def get_msg(self, timeout=0):
        return self.queue.get(timeout=timeout)

    def send(self, message):
        self.sent.append(message)


class FakeWS:
    def __init__(self):
        self.connection_ready = threading.Event()
        self.connection_ready.set()
        self.iopub = queue.Queue()
        self.shell = queue.Queue()
        self.stdin = FakeChannel()
        self.interrupts = 0
        self.interrupted = threading.Event()
        self.executed: list[str] = []

    def execute(self, code, allow_stdin=False):
        self.executed.append(code)
        return "m1"

    def interrupt(self):
        self.interrupts += 1
        self.interrupted.set()

    def get_iopub_msg(self, timeout=None):
        return self.iopub.get(timeout=timeout)

    def get_shell_msg(self, timeout=None):
        return self.shell.get(timeout=timeout)

    @property
    def stdin_channel(self):
        return self.stdin

    @property
    def session(self):
        return SimpleNamespace(
            msg=lambda msg_type, content=None: {
                "msg_type": msg_type,
                "content": content or {},
            }
        )


def _stream(ws, *, on_output=None, stdin_hook=None, cancel=None, timeout=None):
    kernel_client = SimpleNamespace(
        _manager=SimpleNamespace(client=ws),
        interrupt=ws.interrupt,
    )
    runtime = SimpleNamespace(kernel_client=kernel_client)
    return execution._stream_interactive(
        runtime,
        "print(1)",
        on_output=on_output,
        stdin_hook=stdin_hook,
        cancel_event=cancel or threading.Event(),
        timeout=timeout,
    )


def _stream_msg(text: str):
    return {
        "header": {"msg_type": "stream"},
        "parent_header": {"msg_id": "m1"},
        "content": {"name": "stdout", "text": text},
    }


def _idle():
    return {
        "header": {"msg_type": "status"},
        "parent_header": {"msg_id": "m1"},
        "content": {"execution_state": "idle"},
    }


def _reply(status="ok", **content):
    return {
        "parent_header": {"msg_id": "m1"},
        "content": {"status": status, **content},
    }


def test_streams_output_and_returns_after_idle():
    ws = FakeWS()
    ws.iopub.put(_stream_msg("hello\n"))
    ws.iopub.put(_idle())
    ws.shell.put(_reply())
    seen = []

    outputs = _stream(ws, on_output=seen.append)

    assert outputs[0]["output_type"] == "stream"
    assert outputs[0]["text"] == "hello\n"
    assert seen and seen[0]["type"] == "stream"


def test_stdin_request_is_answered_by_the_hook():
    ws = FakeWS()
    request = {"header": {"msg_type": "input_request"}, "content": {"prompt": "name?"}}
    ws.stdin.queue.put(request)
    ws.iopub.put(_idle())
    ws.shell.put(_reply())
    asked = []

    _stream(ws, stdin_hook=asked.append)

    assert asked == [request]


def test_dead_kernel_raises_instead_of_waiting_forever():
    ws = FakeWS()
    ws.iopub.put(
        {
            "header": {"msg_type": "status"},
            "parent_header": {},
            "content": {"execution_state": "dead"},
        }
    )

    with pytest.raises(RuntimeError, match="Kernel dead"):
        _stream(ws)


def test_connection_loss_raises():
    ws = FakeWS()
    ws.iopub.put(_stream_msg("hi"))
    ws.connection_ready.clear()

    def _lose_after_first(_):
        ws.connection_ready.clear()

    with pytest.raises(RuntimeError, match="Connection was lost"):
        _stream(ws, on_output=_lose_after_first)


def test_cancel_interrupts_and_raises():
    ws = FakeWS()
    cancel = threading.Event()
    ws.iopub.put(_stream_msg("hi"))

    def _cancel_after_first(_):
        cancel.set()

    with pytest.raises(RuntimeError, match="cancelled"):
        _stream(ws, on_output=_cancel_after_first, cancel=cancel)
    assert ws.interrupted.wait(1), "the interrupt thread never ran"


def test_error_reply_is_synthesized_and_forwarded():
    ws = FakeWS()
    ws.iopub.put(_idle())
    ws.shell.put(
        _reply(status="error", ename="ValueError", evalue="bad", traceback=["tb"])
    )
    seen = []

    outputs = _stream(ws, on_output=seen.append)

    assert outputs[-1]["output_type"] == "error"
    assert outputs[-1]["ename"] == "ValueError"
    assert seen[-1]["type"] == "error"


def test_idle_timeout_bounds_a_silent_kernel():
    """A positive timeout fails after a quiet period; 0 means no limit."""
    ws = FakeWS()

    with pytest.raises(TimeoutError, match="No output from the kernel"):
        _stream(ws, timeout=0.05)


def test_shell_reply_after_idle_is_bounded(monkeypatch):
    """A missing execute_reply must not loop forever after idle."""
    monkeypatch.setattr(execution, "_SHELL_REPLY_TIMEOUT_SEC", 0.05)
    ws = FakeWS()
    ws.iopub.put(_idle())

    with pytest.raises(TimeoutError, match="did not send its result"):
        _stream(ws)
