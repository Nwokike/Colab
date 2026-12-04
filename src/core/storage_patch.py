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
    logging.Formatter(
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
            logging.Formatter(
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
        _use_file_keyring(storage_dir)
        return
    try:
        import keyring
        from keyring.backends.fail import Keyring as FailKeyring

        if isinstance(keyring.get_keyring(), FailKeyring):
            _use_file_keyring(storage_dir)
    except Exception:
        logger.warning("No OS keyring backend; using app storage", exc_info=True)
        _use_file_keyring(storage_dir)


def migrate_legacy_token(storage_dir: str) -> None:
    """Move a pre-keyring ``token.json`` into the keyring, once.

    The CLI's ``get_credentials`` reads the same ``google-colab-cli`` entry,
    so the migration keeps existing users signed in across the upgrade.
    """
    path = os.path.join(storage_dir, "token.json")
    if not os.path.exists(path):
        return
    try:
        import keyring
        from colab_cli.auth import KEYRING_SERVICE_NAME, KEYRING_USERNAME

        existing = keyring.get_password(KEYRING_SERVICE_NAME, KEYRING_USERNAME)
        if existing:
            # Another account (e.g. the CLI's) already owns the entry. Never
            # overwrite it or delete the file — the user decides.
            logger.info("Keyring already has a token; leaving token.json in place")
            return
        with open(path, encoding="utf-8") as handle:
            token_json = handle.read().strip()
        if token_json:
            try:
                data = json.loads(token_json)
            except ValueError:
                data = None
            required = ("client_id", "client_secret", "refresh_token")
            if not isinstance(data, dict) or not all(
                data.get(field) for field in required
            ):
                logger.warning(
                    "Legacy token.json is not a usable OAuth token; "
                    "leaving it in place"
                )
                return
            # Re-check right before the write: the user may have signed in
            # while this migration thread was blocked in the keyring.
            if keyring.get_password(KEYRING_SERVICE_NAME, KEYRING_USERNAME):
                logger.info(
                    "Keyring gained a token during migration; keeping it"
                )
                return
            keyring.set_password(KEYRING_SERVICE_NAME, KEYRING_USERNAME, token_json)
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
