"""Drive credential propagation parsing/message helpers (colab-cli 0.8.1)."""

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[3] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from services.colab.execution import (
    _drive_propagation_failure_message,
    _parse_propagation_response,
)


class _Resp:
    def __init__(self, text):
        self.text = text


def test_parse_propagation_response_handles_prefix_and_html():
    assert _parse_propagation_response(_Resp(')]}\'\n{"token": "t"}')) == {
        "token": "t"
    }
    assert _parse_propagation_response(_Resp("<html>error</html>")) == {}
    assert _parse_propagation_response(_Resp("")) == {}
    assert _parse_propagation_response(_Resp('prefix\n{"error": "bad"}')) == {
        "error": "bad"
    }


def test_failure_message_mentions_account_and_never_raw_html():
    message = _drive_propagation_failure_message(
        403, {"error": "account mismatch"}
    )
    assert "HTTP 403" in message
    assert "account chooser" in message
    assert "account mismatch" in message
    assert "<html>" not in message
    plain = _drive_propagation_failure_message(None, {})
    assert "could not be propagated" in plain
