"""The colab-cli passthrough settings: --config and --client-oauth-config."""

from __future__ import annotations

from core.state import state
from services.colab import cli_state


def test_state_paths_follow_the_overrides(monkeypatch, tmp_path):
    monkeypatch.setattr(state, "cli_config_path", str(tmp_path / "sessions.json"))
    monkeypatch.setattr(state, "oauth_client_config", str(tmp_path / "oauth.json"))

    assert cli_state.sessions_path() == str(tmp_path / "sessions.json")
    assert cli_state.oauth_config_path() == str(tmp_path / "oauth.json")


def test_state_paths_fall_back_to_app_storage(monkeypatch):
    monkeypatch.setattr(state, "cli_config_path", "")
    monkeypatch.setattr(state, "oauth_client_config", "")

    assert cli_state.sessions_path().endswith("sessions.json")
    assert cli_state.oauth_config_path().endswith("oauth_config.json")


def test_connect_url_attaches_the_frontend_to_the_runtime():
    from services.colab.session_ops import _connect_url

    url = _connect_url("m-s-abc")
    assert "/notebooks/empty.ipynb" in url
    assert "dbu=%2Ftun%2Fm%2Fm-s-abc" in url
    assert (
        "#datalabBackendUrl=https://colab.research.google.com/tun/m/m-s-abc"
        in url
    )
