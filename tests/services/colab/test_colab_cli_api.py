"""colab_cli 0.8.1 surface the app relies on.

Pins the public API, not implementation details: the same guard that caught
the Flet ``src_base64`` drift should catch the next colab-cli bump.
"""

from __future__ import annotations

import inspect


def test_keyring_constants_exist():
    from colab_cli.auth import KEYRING_SERVICE_NAME, KEYRING_USERNAME

    assert KEYRING_SERVICE_NAME == "google-colab-cli"
    assert KEYRING_USERNAME == "oauth_token"


def test_auth_scopes_and_redirect_are_public():
    from colab_cli.auth import PUBLIC_SCOPES, REMOTE_REDIRECT_URI

    assert "https://www.googleapis.com/auth/colaboratory" in PUBLIC_SCOPES
    assert REMOTE_REDIRECT_URI.startswith("https://")


def test_state_exposes_the_paths_the_app_sets():
    from colab_cli.common import State

    state = State()
    for name in ("config_path", "client_oauth_config", "auth_provider"):
        assert hasattr(state, name), name


def test_execute_code_signature():
    from colab_cli.runtime import ColabRuntime

    params = inspect.signature(ColabRuntime.execute_code).parameters
    for name in ("allow_stdin", "stdin_hook", "output_hook", "timeout"):
        assert name in params, name


def test_history_logger_accepts_the_app_directory():
    from colab_cli.history import HistoryLogger

    params = inspect.signature(HistoryLogger).parameters
    assert "log_dir" in params


def test_interactive_kernel_surface():
    """The app's streaming loop uses the kernel client's channels directly."""
    from jupyter_kernel_client import KernelClient
    from jupyter_kernel_client.client import output_hook
    from jupyter_kernel_client.wsclient import KernelWebSocketClient

    assert callable(output_hook)
    for name in ("execute", "interrupt"):
        assert callable(getattr(KernelClient, name, None)), name
    for name in ("execute", "get_iopub_msg", "get_shell_msg"):
        assert callable(getattr(KernelWebSocketClient, name, None)), name
    assert hasattr(KernelWebSocketClient, "stdin_channel")


def test_contents_client_methods():
    from colab_cli.contents import ContentsClient

    for name in ("list_dir", "upload", "download", "rm"):
        assert callable(getattr(ContentsClient, name, None)), name


def test_client_methods():
    from colab_cli.client import Client

    for name in (
        "assign",
        "list_assignments",
        "unassign",
        "get_consumption_user_info",
    ):
        assert callable(getattr(Client, name, None)), name


def test_clear_oauth_token_is_public():
    from colab_cli.auth import clear_oauth_token

    assert callable(clear_oauth_token)


def test_app_configured_state_uses_app_storage_paths(tmp_path, monkeypatch):
    from colab_cli.common import State

    from services.colab import cli_state

    monkeypatch.setattr(cli_state, "storage_root", lambda: str(tmp_path))
    state = State()
    cli_state.configure_state(state)
    assert state.config_path == str(tmp_path / "sessions.json")
    assert state.client_oauth_config == str(tmp_path / "oauth_config.json")
    # colab_cli 0.8.1's SettingsStore defaults to ~/.config/colab-cli, which
    # is unwritable on Android. It must be pinned to app storage too.
    assert state.settings_store.path == str(tmp_path / "settings.json")
    # A stale settings.json from the removed Public API toggle cannot re-enable it.
    assert state.use_public_api is False
