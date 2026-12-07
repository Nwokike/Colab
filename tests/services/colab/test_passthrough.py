"""The colab-cli state paths and the `colab url` attach URL."""

from __future__ import annotations

from services.colab import cli_state


def test_state_paths_live_in_app_storage():
    assert cli_state.sessions_path().endswith("sessions.json")
    assert cli_state.oauth_config_path().endswith("oauth_config.json")
    assert cli_state.sessions_path().startswith(cli_state.storage_root())
    assert cli_state.oauth_config_path().startswith(cli_state.storage_root())


def test_connect_url_attaches_the_frontend_to_the_runtime():
    from services.colab.session_ops import _connect_url

    url = _connect_url("m-s-abc")
    assert "/notebooks/empty.ipynb" in url
    assert "dbu=%2Ftun%2Fm%2Fm-s-abc" in url
    assert (
        "#datalabBackendUrl=https://colab.research.google.com/tun/m/m-s-abc"
        in url
    )
