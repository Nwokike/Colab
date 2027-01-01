"""Auth GCP: ephemeral propagation first, legacy gcloud copy-code fallback."""

from __future__ import annotations

import asyncio
import sys
import threading
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parents[2] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from services.colab import execution, vm_ops


class _Service:
    def __init__(self, responses):
        self.responses = list(responses)
        self.codes = []
        self.calls = []
        self._gcp_auth_cancelled = False
        self._cancel_event = threading.Event()

    async def _ensure_online(self):
        return None

    async def exec_code(self, code, session_name, **kwargs):
        self.codes.append(code)
        self.calls.append((session_name, kwargs))
        action = self.responses.pop(0) if self.responses else []
        if isinstance(action, Exception):
            raise action
        if callable(action):
            return action(self)
        return action


def _run(service):
    return asyncio.run(
        vm_ops.auth_gcp_on_vm_impl(service, "s1", on_output=lambda _msg: None)
    )


def test_ephemeral_auth_types_cover_drive_and_gcp():
    assert set(execution._EPHEMERAL_AUTH) == {
        "dfs_ephemeral",
        "auth_user_ephemeral",
    }
    assert execution._EPHEMERAL_AUTH["dfs_ephemeral"]["kind"] == "drive"
    assert execution._EPHEMERAL_AUTH["auth_user_ephemeral"]["kind"] == "gcp"
    assert execution._EPHEMERAL_AUTH["auth_user_ephemeral"]["label"] == "Google Cloud"


def test_auth_gcp_uses_ephemeral_auth_first():
    svc = _Service([[]])

    assert _run(svc) is True
    assert len(svc.codes) == 1
    assert "USE_AUTH_EPHEM'] = '1'" in svc.codes[0]
    assert "authenticate_user()" in svc.codes[0]
    _, kwargs = svc.calls[0]
    assert kwargs["intercept_oauth"] is True
    assert kwargs["interactive"] is True
    assert kwargs["timeout"] == 600


def test_auth_gcp_retries_legacy_on_ephemeral_error():
    svc = _Service(
        [
            [{"output_type": "error", "evalue": "ephemeral unsupported"}],
            [],
        ]
    )

    assert _run(svc) is True
    assert len(svc.codes) == 2
    assert "USE_AUTH_EPHEM'] = '1'" in svc.codes[0]
    assert "USE_AUTH_EPHEM'] = '0'" in svc.codes[1]


def test_auth_gcp_does_not_fallback_after_cancellation_flag():
    def _cancel_and_error(service):
        service._gcp_auth_cancelled = True
        return [{"output_type": "error", "evalue": "auth cancelled"}]

    svc = _Service([_cancel_and_error])

    assert _run(svc) is False
    assert len(svc.codes) == 1


def test_auth_gcp_does_not_fallback_on_cancel_exception():
    svc = _Service([RuntimeError("Execution cancelled by user")])

    assert _run(svc) is False
    assert len(svc.codes) == 1


def test_auth_gcp_returns_false_when_both_paths_fail():
    svc = _Service(
        [
            [{"output_type": "error", "evalue": "ephemeral failed"}],
            [{"output_type": "error", "evalue": "gcloud failed"}],
        ]
    )

    assert _run(svc) is False
    assert len(svc.codes) == 2
