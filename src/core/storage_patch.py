"""App storage paths, mobile runtime shims, and keyring setup.

colab_cli is used as a library, not as a subprocess. Its state paths and token
store are supplied through its public API (``services.colab.cli_state``), so
no colab_cli function is monkey-patched. What remains here is platform
adaptation: Flet's Android Python omits ``wsgiref`` (google_auth_oauthlib
imports it) and has no OS keyring.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import types
from pathlib import Path
from typing import ClassVar

from core.log_redaction import RedactingFormatter

logger = logging.getLogger(__name__)


def resolve_storage_dir() -> str:
    """Return the canonical colab-cli storage directory path.

    On mobile the sandbox path (FLET_APP_STORAGE_DATA / colab-cli) is used;
    on desktop the 'storage' folder beside the project root is used.
    Both :func:`apply_storage_patches` and :class:`StorageService` call this
    so they never diverge.
    """
    storage_env = os.getenv("FLET_APP_STORAGE_DATA")
    if storage_env:
        storage_dir = os.path.join(storage_env, "colab-cli")
    else:
        # __file__ …/Colab/src/core/storage_patch.py → project root
        project_root = Path(__file__).resolve().parent.parent.parent
        storage_dir = os.path.join(project_root, "storage")
    return storage_dir


def cache_dir() -> str:
    """Return the cache directory — the CACHE tier.

    `.flet/README.md`: the OS may purge the equivalent dir on a device under
    storage pressure, so this tier is only for things one download rebuilds.
    That is exactly what the router engine is, which is why it belongs here
    rather than in :func:`resolve_storage_dir` — the durable tier holds
    notebooks, conversations and preferences.
    """
    cache_env = os.getenv("FLET_APP_STORAGE_CACHE")
    if cache_env:
        return os.path.join(cache_env, "colab-cli")
    # Same dev fallback shape as resolve_storage_dir(): a sibling of storage.
    project_root = Path(__file__).resolve().parent.parent.parent
    return os.path.join(project_root, "storage", "cache")


class MemoryLogHandler(logging.Handler):
    """In-memory ring-buffer log handler for live Activity Terminal."""

    _logs: ClassVar[list[str]] = []
    _MAX_LOGS = 300

    def emit(self, record):
        try:
            msg = self.format(record)
            MemoryLogHandler._logs.append(msg)
            if len(MemoryLogHandler._logs) > self._MAX_LOGS:
                MemoryLogHandler._logs.pop(0)
        except Exception:
            # Never log here — this IS a logging handler; logging would recurse.
            pass

    @classmethod
    def get_logs(cls) -> list[str]:
        return list(cls._logs)


_memory_log_handler = MemoryLogHandler()
_memory_log_handler.setLevel(logging.DEBUG)
_memory_log_handler.setFormatter(
    RedactingFormatter(
        "%(asctime)s [%(name)s] %(levelname)s: %(message)s", datefmt="%H:%M:%S"
    )
)
root_logger = logging.getLogger()
if _memory_log_handler not in root_logger.handlers:
    root_logger.addHandler(_memory_log_handler)


_stderr_log_handler: logging.StreamHandler | None = None


def set_log_to_stderr(enabled: bool):
    """Live-toggle routing of all app logs to stderr (Settings → Advanced).

    Adds or removes a dedicated stderr handler on the root logger so the
    toggle takes effect immediately, without a restart.
    """
    global _stderr_log_handler
    import sys

    root = logging.getLogger()
    if enabled and _stderr_log_handler is None:
        handler = logging.StreamHandler(sys.stderr)
        handler.setLevel(logging.DEBUG)
        handler.setFormatter(
            RedactingFormatter(
                "%(asctime)s [%(name)s] %(levelname)s: %(message)s",
                datefmt="%H:%M:%S",
            )
        )
        root.addHandler(handler)
        _stderr_log_handler = handler
    elif not enabled and _stderr_log_handler is not None:
        root.removeHandler(_stderr_log_handler)
        _stderr_log_handler = None


def _is_android() -> bool:
    """True on the Android Python runtime."""
    return sys.platform == "android" or "ANDROID_ROOT" in os.environ


def _use_file_keyring(storage_dir: str) -> None:
    """Point keyring at a file in app storage (Android, headless Linux)."""
    import keyring
    from keyrings.alt.file import PlaintextKeyring

    backend = PlaintextKeyring()
    backend.file_path = os.path.join(storage_dir, "keyring.cfg")
    keyring.set_keyring(backend)
    logger.info("Keyring backend: file at %s", backend.file_path)


def _is_keyrings_alt(candidate) -> bool:
    """Whether a keyring backend comes from keyrings.alt.

    That package is installed for the Android file store only. Its backends
    must never become the desktop vault: PlaintextKeyring writes a plaintext
    file, and the Google/Gnome/Windows backends are not the OS credential
    store this app promises.
    """
    return type(candidate).__module__.startswith("keyrings.alt")


def _select_file_keyring(storage_dir: str, *, expected: bool) -> None:
    """Switch to the private file store without ever aborting boot.

    ``expected`` is True for Android and headless Linux, where no OS keyring
    exists. Anywhere else the switch is a downgrade and the UI is told once.
    """
    try:
        _use_file_keyring(storage_dir)
    except Exception:
        # keyrings.alt is a declared dependency, but a broken install must
        # leave the current backend in place rather than crash the launch.
        logger.warning("File keyring backend unavailable", exc_info=True)
        return
    if not expected:
        from services.colab.cli_state import note_keyring_fallback

        note_keyring_fallback()


def configure_keyring(storage_dir: str) -> None:
    """Select the keyring backend before any auth call.

    Android has no OS keyring; a headless Linux host has no session bus, so
    SecretService cannot work there either. Both use a file in app storage —
    the same private directory that held token.json before, now behind the
    keyring API the CLI itself uses. Desktop keeps the OS keyring.
    """
    if _is_android() or (
        sys.platform.startswith("linux")
        and not os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    ):
        _select_file_keyring(storage_dir, expected=True)
        return
    try:
        import keyring
        from keyring.backends.chainer import ChainerBackend
        from keyring.backends.fail import Keyring as FailKeyring
        from keyring.backends.null import Keyring as NullKeyring

        backend = keyring.get_keyring()
        if isinstance(backend, (FailKeyring, NullKeyring)) or _is_keyrings_alt(
            backend
        ):
            _select_file_keyring(storage_dir, expected=False)
            return
        if isinstance(backend, ChainerBackend):
            # keyrings.alt is installed for the Android file store, but its
            # backends join the desktop chain automatically. Letting the chain
            # fall through to them can silently write tokens to a plaintext
            # file in the user's home directory (PlaintextKeyring), and the
            # package also ships non-native backends (Google/Gnome) that must
            # not become the app's vault. Prefer a real OS backend and keep
            # app storage as the explicit fallback.
            candidates = [
                candidate
                for candidate in ChainerBackend.backends
                if not isinstance(candidate, (FailKeyring, NullKeyring))
                and not _is_keyrings_alt(candidate)
            ]
            if not candidates:
                _select_file_keyring(storage_dir, expected=False)
                return
            keyring.set_keyring(candidates[0])
    except Exception:
        logger.warning("No OS keyring backend; using app storage", exc_info=True)
        _select_file_keyring(storage_dir, expected=False)


def _token_identity(token_json: str) -> tuple[str | None, str | None] | None:
    """The two fields that identify a sign-in without exposing the token."""
    try:
        data = json.loads(token_json)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return (data.get("client_id"), data.get("refresh_token"))


def migrate_legacy_token(storage_dir: str) -> None:
    """Move a pre-keyring ``token.json`` into the keyring, once.

    The CLI's ``get_credentials`` reads the same ``google-colab-cli`` entry,
    so the migration keeps existing users signed in across the upgrade. Every
    keyring call is bounded: a locked or prompting keyring must not stall the
    boot thread or the process shutdown.
    """
    path = os.path.join(storage_dir, "token.json")
    if not os.path.exists(path):
        return
    try:
        import keyring
        from colab_cli.auth import KEYRING_SERVICE_NAME, KEYRING_USERNAME

        from services.colab.cli_state import _run_with_timeout

        def _get() -> str | None:
            return keyring.get_password(KEYRING_SERVICE_NAME, KEYRING_USERNAME)

        def _set(value: str) -> None:
            keyring.set_password(KEYRING_SERVICE_NAME, KEYRING_USERNAME, value)

        with open(path, encoding="utf-8") as handle:
            token_json = handle.read().strip()
        local_identity = _token_identity(token_json)

        existing = _run_with_timeout(_get)
        if existing:
            if local_identity is not None and _token_identity(existing) == local_identity:
                # The same sign-in is already in the keyring; drop the duplicate.
                logger.info("Keyring already has this token; removing token.json")
                os.remove(path)
                return
            # A different sign-in (e.g. the CLI's) owns the shared entry. Never
            # overwrite it: say which account wins instead of switching silently.
            logger.warning(
                "Keyring already holds a different Colab sign-in; the app will "
                "use it. token.json was kept at %s",
                path,
            )
            return

        data = None
        try:
            data = json.loads(token_json)
        except ValueError:
            pass
        required = ("client_id", "client_secret", "refresh_token")
        if not isinstance(data, dict) or not all(
            data.get(field) for field in required
        ):
            logger.warning(
                "Legacy token.json is not a usable OAuth token; leaving it in place"
            )
            return
        # Re-check right before the write: the user may have signed in while
        # this migration thread was blocked in the keyring.
        if _run_with_timeout(_get):
            logger.info("Keyring gained a token during migration; keeping it")
            return
        _run_with_timeout(lambda: _set(token_json))
        logger.info("Migrated token.json into the keyring")
        os.remove(path)
    except Exception:
        # Keep the file: the next start retries the migration.
        logger.warning("Could not migrate token.json into the keyring", exc_info=True)


def _install_wsgiref_shim() -> None:
    """Provide the stdlib modules google_auth_oauthlib imports.

    Flet's Android Python strips ``wsgiref``; the OAuth flow never starts a
    local server on Android, so empty modules are enough for the import chain.
    On desktop the real package is used — never shadow the stdlib.
    """
    try:
        import wsgiref.simple_server

        return
    except ImportError:
        pass
    wsgiref = types.ModuleType("wsgiref")
    sys.modules["wsgiref"] = wsgiref

    wsgiref_util = types.ModuleType("wsgiref.util")
    sys.modules["wsgiref.util"] = wsgiref_util
    wsgiref_util.request_uri = lambda *a, **k: ""
    wsgiref.util = wsgiref_util

    wsgiref_simple_server = types.ModuleType("wsgiref.simple_server")
    sys.modules["wsgiref.simple_server"] = wsgiref_simple_server

    class MockWSGIRequestHandler:
        pass

    class MockWSGIServer:
        allow_reuse_address = False

    wsgiref_simple_server.WSGIRequestHandler = MockWSGIRequestHandler
    wsgiref_simple_server.WSGIServer = MockWSGIServer
    wsgiref_simple_server.make_server = lambda *a, **k: None
    wsgiref.simple_server = wsgiref_simple_server


def apply_storage_patches():
    """Prepare app storage, the keyring backend, and mobile shims."""
    storage_dir = resolve_storage_dir()
    os.makedirs(storage_dir, exist_ok=True)

    _install_wsgiref_shim()
    configure_keyring(storage_dir)
    # migrate_legacy_token() runs after the first frame: a locked OS keyring
    # can block, and boot must not wait on it.
