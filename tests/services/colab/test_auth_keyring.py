"""Keyring-backed auth storage: the 0.8.0 model the app now uses."""

from __future__ import annotations

import asyncio
import json
from typing import ClassVar

import pytest
from keyring.errors import PasswordDeleteError

from core import storage_patch
from services.colab import cli_state


class FakeKeyring:
    def __init__(self):
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, value):
        self.store[(service, username)] = value

    def delete_password(self, service, username):
        if (service, username) not in self.store:
            raise PasswordDeleteError("not found")
        del self.store[(service, username)]


@pytest.fixture
def fake_keyring(monkeypatch):
    fake = FakeKeyring()
    monkeypatch.setattr(cli_state, "_keyring", lambda: fake)
    return fake


def test_set_get_delete_roundtrip(fake_keyring):
    token = json.dumps({"token": "abc"})
    assert cli_state.get_token_json() is None
    cli_state.set_token_json(token)
    assert cli_state.get_token_json() == token
    assert cli_state.delete_token() is True
    assert cli_state.get_token_json() is None
    assert cli_state.delete_token() is False


def test_legacy_token_file_migrates_then_is_removed(tmp_path, monkeypatch):
    token = json.dumps(
        {
            "token": "legacy",
            "refresh_token": "r",
            "client_id": "id",
            "client_secret": "secret",
        }
    )
    (tmp_path / "token.json").write_text(token)

    class Keyring:
        store: ClassVar[dict] = {}

        def get_password(self, service, username):
            return self.store.get((service, username))

        def set_password(self, service, username, value):
            self.store[(service, username)] = value

    keyring = Keyring()
    monkeypatch.setattr("keyring.get_password", keyring.get_password)
    monkeypatch.setattr("keyring.set_password", keyring.set_password)

    storage_patch.migrate_legacy_token(str(tmp_path))

    assert keyring.store[("google-colab-cli", "oauth_token")] == token
    assert not (tmp_path / "token.json").exists()


def test_migration_keeps_the_file_when_the_keyring_write_fails(
    tmp_path, monkeypatch
):
    (tmp_path / "token.json").write_text(
        json.dumps(
            {
                "token": "legacy",
                "refresh_token": "r",
                "client_id": "id",
                "client_secret": "secret",
            }
        )
    )

    def _no(_service, _username):
        return None

    def _boom(_service, _username, _value):
        raise RuntimeError("locked")

    monkeypatch.setattr("keyring.get_password", _no)
    monkeypatch.setattr("keyring.set_password", _boom)

    storage_patch.migrate_legacy_token(str(tmp_path))

    assert (tmp_path / "token.json").exists()


def test_delete_miss_does_not_downgrade_the_backend(monkeypatch):
    """Signing out when already signed out is not a broken keyring."""
    fallback = []

    class Missing:
        def delete_password(self, *_args):
            raise PasswordDeleteError("missing")

    monkeypatch.setattr(cli_state, "_keyring", lambda: Missing())
    monkeypatch.setattr(
        "core.storage_patch._use_file_keyring",
        lambda storage_dir: fallback.append(storage_dir),
    )

    assert cli_state.delete_token() is False
    assert fallback == []


def test_keyring_timeout_does_not_downgrade(monkeypatch):
    import time

    fallback = []

    class Slow:
        def get_password(self, *_args):
            time.sleep(0.2)
            return "late"

    monkeypatch.setattr(cli_state, "_KEYRING_TIMEOUT_SEC", 0.01)
    monkeypatch.setattr(cli_state, "_keyring", lambda: Slow())
    monkeypatch.setattr(
        "core.storage_patch._use_file_keyring",
        lambda storage_dir: fallback.append(storage_dir),
    )

    with pytest.raises(TimeoutError):
        cli_state.get_token_json()
    assert fallback == []


def test_keyring_failure_falls_back_to_app_storage(monkeypatch):
    class Broken:
        def get_password(self, *_args):
            raise RuntimeError("keyring locked")

    class Working:
        def get_password(self, *_args):
            return "tok"

    monkeypatch.setattr(cli_state, "_keyring", lambda: Broken())
    monkeypatch.setattr(
        "core.storage_patch._use_file_keyring",
        lambda _dir: monkeypatch.setattr(cli_state, "_keyring", lambda: Working()),
    )

    assert cli_state.get_token_json() == "tok"


def test_reset_client_forgets_the_cached_session():
    import types

    previous = cli_state._state
    cli_state._state = types.SimpleNamespace(_client="old", _sessions={"s": 1})
    try:
        cli_state.reset_client()
        assert cli_state._state._client is None
        assert cli_state._state._sessions is None
    finally:
        cli_state._state = previous


def test_malformed_token_is_cleared_and_reported_signed_out(monkeypatch):
    from services.colab import auth

    deleted = []
    monkeypatch.setattr(
        "services.colab.cli_state.get_token_json", lambda: "{not json"
    )
    monkeypatch.setattr(
        "services.colab.cli_state.delete_token", lambda: deleted.append(True)
    )

    result = asyncio.run(auth.check_auth_impl(None))

    assert result["status"] == "unauthenticated"
    assert deleted


def test_file_backend_uses_app_storage(tmp_path, monkeypatch):
    captured = {}

    def _set(backend):
        captured["backend"] = backend

    monkeypatch.setattr("keyring.set_keyring", _set)
    storage_patch._use_file_keyring(str(tmp_path))

    assert captured["backend"].file_path == str(tmp_path / "keyring.cfg")


def test_configure_keyring_skips_keyrings_alt_chainer_backends(
    tmp_path, monkeypatch
):
    """keyrings.alt is an Android dependency; it must not win on desktop."""
    from keyrings.alt.file import PlaintextKeyring

    class FakeAltBackend:
        pass

    FakeAltBackend.__module__ = "keyrings.alt.google"
    os_backend = object()

    class FakeChainer:
        # A plain list: patching the real classproperty would evaluate it and
        # discover (and connect to) the live OS keyring.
        backends: ClassVar[list] = [
            PlaintextKeyring(),
            FakeAltBackend(),
            os_backend,
        ]

    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/tmp/fake-bus")
    monkeypatch.setattr("keyring.get_keyring", lambda: FakeChainer())
    monkeypatch.setattr(
        "keyring.backends.chainer.ChainerBackend", FakeChainer, raising=False
    )
    selected = []
    monkeypatch.setattr("keyring.set_keyring", selected.append)
    monkeypatch.setattr(
        "core.storage_patch._use_file_keyring",
        lambda _dir: selected.append("file"),
    )

    storage_patch.configure_keyring(str(tmp_path))

    assert selected == [os_backend]


def test_configure_keyring_rejects_a_direct_keyrings_alt_backend(
    tmp_path, monkeypatch
):
    """A configured PYTHON_KEYRING_BACKEND must not bypass the filter."""

    class DirectAlt:
        pass

    DirectAlt.__module__ = "keyrings.alt.google"
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/tmp/fake-bus")
    monkeypatch.setattr("keyring.get_keyring", lambda: DirectAlt())
    fallback = []
    monkeypatch.setattr(
        "keyring.set_keyring",
        lambda _backend: (_ for _ in ()).throw(
            AssertionError("a keyrings.alt backend was selected")
        ),
    )
    monkeypatch.setattr(
        "core.storage_patch._use_file_keyring",
        lambda directory: fallback.append(directory),
    )

    storage_patch.configure_keyring(str(tmp_path))

    assert fallback == [str(tmp_path)]


def test_keyring_locked_does_not_downgrade(monkeypatch):
    """A dismissed unlock prompt is a security state, not a broken backend."""
    from keyring.errors import KeyringLocked

    fallback = []

    class Locked:
        def get_password(self, *_args):
            raise KeyringLocked("locked")

    monkeypatch.setattr(cli_state, "_keyring", lambda: Locked())
    monkeypatch.setattr(
        "core.storage_patch._use_file_keyring",
        lambda storage_dir: fallback.append(storage_dir),
    )

    with pytest.raises(KeyringLocked):
        cli_state.get_token_json()
    assert fallback == []


def test_ensure_credentials_reports_a_locked_keyring(monkeypatch):
    from keyring.errors import KeyringLocked

    class Locked:
        def get_password(self, *_args):
            raise KeyringLocked("locked")

    monkeypatch.setattr(cli_state, "_keyring", lambda: Locked())
    monkeypatch.setattr(cli_state, "_credentials_checked_at", 0.0)

    with pytest.raises(cli_state.AuthLockedError, match="keyring is locked"):
        cli_state.ensure_credentials()


def test_ensure_credentials_requires_a_token(monkeypatch):
    class Empty:
        def get_password(self, *_args):
            return None

    monkeypatch.setattr(cli_state, "_keyring", lambda: Empty())
    monkeypatch.setattr(cli_state, "_credentials_checked_at", 0.0)

    with pytest.raises(cli_state.AuthRequiredError):
        cli_state.ensure_credentials()


def test_check_auth_reports_a_locked_keyring_separately(monkeypatch):
    """A locked keyring is not signed-out and not a Google outage."""
    from keyring.errors import KeyringLocked

    from services.colab import auth

    def _locked():
        raise KeyringLocked("locked")

    monkeypatch.setattr("services.colab.cli_state.get_token_json", _locked)

    result = asyncio.run(auth.check_auth_impl(None))

    assert result["authenticated"] is False
    assert result["status"] == "locked"
    assert "Unlock" in result["error"]


def _token(refresh: str = "r") -> str:
    return json.dumps(
        {
            "token": "t",
            "refresh_token": refresh,
            "client_id": "id",
            "client_secret": "secret",
        }
    )


def test_migration_keeps_the_file_when_keyring_has_a_different_sign_in(
    tmp_path, monkeypatch
):
    (tmp_path / "token.json").write_text(_token("app"))
    written = []

    monkeypatch.setattr("keyring.get_password", lambda *_a: _token("cli"))
    monkeypatch.setattr(
        "keyring.set_password", lambda *args: written.append(args)
    )

    storage_patch.migrate_legacy_token(str(tmp_path))

    assert (tmp_path / "token.json").exists()
    assert written == []


def test_migration_removes_the_file_when_keyring_has_the_same_sign_in(
    tmp_path, monkeypatch
):
    token = _token("same")
    (tmp_path / "token.json").write_text(token)
    written = []

    monkeypatch.setattr("keyring.get_password", lambda *_a: token)
    monkeypatch.setattr(
        "keyring.set_password", lambda *args: written.append(args)
    )

    storage_patch.migrate_legacy_token(str(tmp_path))

    assert not (tmp_path / "token.json").exists()
    assert written == []


def test_migration_timeout_keeps_the_file(tmp_path, monkeypatch):
    (tmp_path / "token.json").write_text(_token())

    def _timeout(*_args, **_kwargs):
        raise TimeoutError("locked")

    monkeypatch.setattr(cli_state, "_run_with_timeout", _timeout)

    storage_patch.migrate_legacy_token(str(tmp_path))

    assert (tmp_path / "token.json").exists()
