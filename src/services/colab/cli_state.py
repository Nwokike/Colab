"""One configured colab_cli ``State``, app storage paths, and keyring access.

colab_cli is a CLI library: it defaults its state to ``~/.config/colab-cli``
and its OAuth token to the OS keyring. The app passes the same public values
the CLI sets from ``--config`` (``config_path``, ``client_oauth_config``,
``auth_provider``), so no colab_cli code is patched. The token lives in the
same ``google-colab-cli`` keyring entry the CLI reads, which is why signing in
here also counts for the CLI and vice versa.
"""

from __future__ import annotations

import logging
import os
import threading
import time

logger = logging.getLogger("colab_cli_state")

_lock = threading.Lock()
_state = None
_state_class = None
_history = None
_history_class = None


def storage_root() -> str:
    from core.storage_patch import resolve_storage_dir

    return resolve_storage_dir()


def sessions_path() -> str:
    """The CLI state file, in app storage (``--config``)."""
    return os.path.join(storage_root(), "sessions.json")


def oauth_config_path() -> str:
    """The CLI OAuth client config path (app storage; bundled fallback)."""
    return os.path.join(storage_root(), "oauth_config.json")


def history_dir() -> str:
    return os.path.join(storage_root(), "history")


def settings_path() -> str:
    """CLI settings (public-API preference/support flags) in app storage."""
    return os.path.join(storage_root(), "settings.json")


def configure_state(state, auth_method: str = "oauth2"):
    """Apply the app's paths to a ``colab_cli.common.State`` instance."""
    from colab_cli.auth import AuthProvider
    from colab_cli.state import SettingsStore

    state.config_path = sessions_path()
    state.client_oauth_config = oauth_config_path()
    state.auth_provider = (
        AuthProvider.ADC if auth_method == "adc" else AuthProvider.OAUTH2
    )
    try:
        store = SettingsStore(settings_path())
        if hasattr(state, "_settings_store") or "_settings_store" in dir(
            type(state)
        ):
            state._settings_store = store
        else:
            logger.warning(
                "colab_cli.State has no _settings_store; the Public API "
                "preference will not persist"
            )
    except Exception:
        logger.warning("Could not configure CLI settings store", exc_info=True)
    try:
        from core.state import state as app_state

        state.use_public_api = bool(getattr(app_state, "use_public_api", False))
    except Exception:
        state.use_public_api = False
    return state


def get_state(auth_method: str = "oauth2"):
    """The shared ``State``, configured once.

    The class is imported lazily and re-checked so tests that replace
    ``colab_cli.common.State`` with a fake get the fake.
    """
    from colab_cli.common import State

    global _state, _state_class
    with _lock:
        if _state is None or _state_class is not State:
            _state = configure_state(State(), auth_method)
            _state_class = State
        else:
            from colab_cli.auth import AuthProvider

            _state.auth_provider = (
                AuthProvider.ADC if auth_method == "adc" else AuthProvider.OAUTH2
            )
        return _state


def set_use_public_api(enabled: bool) -> None:
    """Persist the app's Public API choice and reset the cached CLI client."""
    try:
        from core.state import state as app_state

        app_state.use_public_api = bool(enabled)
    except Exception:
        pass
    with _lock:
        if _state is not None:
            _state.use_public_api = bool(enabled)
    reset_client()


def history_logger():
    """The shared ``HistoryLogger`` writing to app storage."""
    from colab_cli.history import HistoryLogger

    global _history, _history_class
    with _lock:
        if _history is None or _history_class is not HistoryLogger:
            path = history_dir()
            os.makedirs(path, exist_ok=True)
            _history = HistoryLogger(log_dir=path)
            _history_class = HistoryLogger
        return _history


def _keyring():
    import keyring

    return keyring


def _keyring_ids() -> tuple[str, str]:
    from colab_cli.auth import KEYRING_SERVICE_NAME, KEYRING_USERNAME

    return KEYRING_SERVICE_NAME, KEYRING_USERNAME


_KEYRING_TIMEOUT_SEC = 5.0

# A keyring fallback that is NOT the expected Android/headless file backend.
# Set when a real OS keyring failed and the app switched to the plaintext
# file store; main shows one warning per boot so the downgrade is not silent.
keyring_fallback_used = False


class AuthLockedError(RuntimeError):
    """The OS keyring is locked or did not answer; the user must unlock it."""


class AuthRequiredError(RuntimeError):
    """No saved sign-in exists; the user must sign in."""


class AuthUnavailableError(RuntimeError):
    """The saved sign-in could not be read (keyring backend failure)."""


def note_keyring_fallback() -> None:
    """Record that a real OS keyring failed and the plaintext store is used."""
    global keyring_fallback_used
    keyring_fallback_used = True


def _run_with_timeout(func, timeout: float | None = None):
    """Run a blocking keyring call in a daemon thread with a bound.

    A locked SecretService/Keychain can prompt indefinitely; the splash must
    not wait on it.
    """
    if timeout is None:
        timeout = _KEYRING_TIMEOUT_SEC
    result = []
    error = []

    def _target():
        try:
            result.append(func())
        except BaseException as exc:
            error.append(exc)

    thread = threading.Thread(target=_target, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise TimeoutError(f"Keyring {func.__name__} timed out")
    if error:
        raise error[0]
    return result[0] if result else None


def _call_keyring(method: str, *args):
    """Call keyring, falling back to app storage if the OS backend fails.

    A delete of a missing entry raises ``PasswordDeleteError`` — that is a
    normal signed-out state, NOT a broken backend; downgrading to the file
    keyring there silently moved later tokens to plaintext. A locked keyring
    (``KeyringLocked``) is a security state, not a broken backend: it must not
    downgrade either, or the next write lands in a plaintext file.
    """
    from keyring.errors import KeyringLocked, PasswordDeleteError

    def _do():
        return getattr(_keyring(), method)(*args)

    try:
        return _run_with_timeout(_do)
    except (KeyringLocked, PasswordDeleteError, TimeoutError):
        # A missing entry is a normal signed-out state; a locked or slow
        # keyring is a security state, not a broken backend. None may silently
        # move the token to the plaintext file store.
        raise
    except Exception:
        from core.storage_patch import _use_file_keyring, resolve_storage_dir

        logger.warning(
            "OS keyring failed; tokens will be stored in the app's private "
            "plaintext file store",
            exc_info=True,
        )
        note_keyring_fallback()
        _use_file_keyring(resolve_storage_dir())
        return _run_with_timeout(_do)


def reset_client() -> None:
    """Forget the cached AuthorizedSession after a token change."""
    global _credentials_checked_at
    with _lock:
        if _state is not None:
            _state._client = None
            _state._sessions = None
    _credentials_checked_at = 0.0


_CREDENTIAL_CHECK_TTL_SEC = 2.0
_credentials_checked_at = 0.0


def ensure_credentials() -> None:
    """Fail fast when a session operation would otherwise prompt or hang.

    colab_cli's ``get_credentials`` falls back to an interactive remote OAuth
    flow (``input()``) when the keyring cannot be read. In a packaged app that
    either blocks a worker thread or dies with "lost sys.stdin". Every session
    operation checks here first, so the UI gets a clear, actionable error
    instead of the CLI's prompt.
    """
    global _credentials_checked_at
    if time.monotonic() - _credentials_checked_at < _CREDENTIAL_CHECK_TTL_SEC:
        return
    from keyring.errors import KeyringLocked

    try:
        token = get_token_json()
    except KeyringLocked as exc:
        raise AuthLockedError(
            "Your system keyring is locked. Unlock it (or its login keyring) "
            "and try again."
        ) from exc
    except TimeoutError as exc:
        raise AuthLockedError(
            "The system keyring did not respond. Unlock it and try again."
        ) from exc
    except Exception as exc:
        raise AuthUnavailableError(
            "Could not read the saved sign-in from the system keyring. "
            "Check the keyring and try again."
        ) from exc
    if not token:
        raise AuthRequiredError("Sign in to Colab to continue.")
    _credentials_checked_at = time.monotonic()


def get_token_json() -> str | None:
    """The stored OAuth token JSON, or None when nobody is signed in."""
    service, username = _keyring_ids()
    return _call_keyring("get_password", service, username)


def set_token_json(token_json: str) -> None:
    """Persist the OAuth token JSON in the same entry the CLI uses."""
    global _credentials_checked_at
    service, username = _keyring_ids()
    _call_keyring("set_password", service, username, token_json)
    _credentials_checked_at = 0.0


def delete_token() -> bool:
    """Delete the stored token. False when there was none."""
    global _credentials_checked_at
    from keyring.errors import PasswordDeleteError

    service, username = _keyring_ids()
    try:
        _call_keyring("delete_password", service, username)
        return True
    except PasswordDeleteError:
        return False
    finally:
        _credentials_checked_at = 0.0
