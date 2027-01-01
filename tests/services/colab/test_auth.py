import asyncio
import sys
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

_SRC = Path(__file__).resolve().parents[3] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from services.colab import auth


def test_auth_error_classifies_only_explicit_rejection_as_unauthenticated():
    rejected = urllib.error.HTTPError(
        "https://oauth2.googleapis.com/tokeninfo", 401, "Unauthorized", {}, None
    )
    unavailable = urllib.error.HTTPError(
        "https://oauth2.googleapis.com/tokeninfo", 503, "Unavailable", {}, None
    )

    assert auth._auth_status_for_error(rejected) == "unauthenticated"
    assert auth._auth_status_for_error(unavailable) == "unavailable"
    forbidden = urllib.error.HTTPError(
        "https://oauth2.googleapis.com/tokeninfo", 403, "Forbidden", {}, None
    )
    assert auth._auth_status_for_error(forbidden) == "unavailable"
    assert auth._auth_status_for_error(TimeoutError()) == "unavailable"
    assert auth._auth_status_for_error(RuntimeError("invalid_grant")) == (
        "unauthenticated"
    )


def test_reachability_probe_treats_an_http_response_as_online(monkeypatch):
    def _http_response(*args, **kwargs):
        raise urllib.error.HTTPError(args[0], 404, "Not Found", {}, None)

    # This test is about reachability only. Stub the credential gate: on CI
    # there is no keyring token, and the real gate correctly raises.
    monkeypatch.setattr(
        "services.colab.cli_state.ensure_credentials", lambda: None
    )
    monkeypatch.setattr(urllib.request, "urlopen", _http_response)
    assert asyncio.run(auth.ensure_online_impl(SimpleNamespace())) is None


def test_reachability_probe_does_not_treat_timeout_as_online(monkeypatch):
    def _timeout(*args, **kwargs):
        raise TimeoutError("handshake timed out")

    monkeypatch.setattr(urllib.request, "urlopen", _timeout)
    with pytest.raises(ConnectionError):
        asyncio.run(auth.ensure_online_impl(SimpleNamespace()))


class _FakeCreds:
    token = "access-token"

    def to_json(self):
        return '{"token": "access-token"}'

    def refresh(self, request):
        return None


class _FakeOAuthSession:
    scope = "original-scope"
    code_verifier = None


class _FakeFlow:
    def __init__(self):
        self.oauth2session = _FakeOAuthSession()
        self.code_verifier = None
        self.credentials = _FakeCreds()
        self.redirect_uri = None
        self.seen_scope = "unset"

    def fetch_token(self, code, code_verifier=None):
        self.seen_scope = self.oauth2session.scope
        self.oauth2session.code_verifier = code_verifier
        return {"scope": "granted-scope"}


def test_exchange_code_clears_scope_and_restores_granted(monkeypatch):
    import io

    from services.colab import auth, cli_state

    monkeypatch.setattr(cli_state, "set_token_json", lambda _token: None)
    monkeypatch.setattr(cli_state, "reset_client", lambda: None)

    class _Resp:
        def __enter__(self):
            return io.BytesIO(b'{"email": "u@example.com"}')

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(auth.urllib.request, "urlopen", lambda *a, **k: _Resp())
    flow = _FakeFlow()
    result = auth._exchange_code(flow, "the-code", verifier="the-verifier")
    assert result["success"] is True
    assert result["email"] == "u@example.com"
    # oauthlib must not compare scopes during partial consent; granted scopes
    # are restored afterwards.
    assert flow.seen_scope is None
    assert flow.oauth2session.scope == "granted-scope"
    assert flow.oauth2session.code_verifier == "the-verifier"


def test_desktop_webauth_available_only_on_desktop_local():
    import flet as ft

    from services.colab.auth import desktop_webauth_available

    class _P:
        def __init__(self, platform, web=False):
            self.platform = platform
            self.web = web

    assert desktop_webauth_available(_P(ft.PagePlatform.WINDOWS)) is True
    assert desktop_webauth_available(_P(ft.PagePlatform.LINUX)) is True
    assert desktop_webauth_available(_P(ft.PagePlatform.MACOS)) is True
    assert desktop_webauth_available(_P(ft.PagePlatform.ANDROID)) is False
    assert desktop_webauth_available(_P(ft.PagePlatform.WINDOWS, web=True)) is False
    assert desktop_webauth_available(None) is False


def test_authenticate_webauth_impl_success_path(monkeypatch):
    import flet as ft

    from services.colab import auth

    events = []

    class _Session:
        redirect_url = "http://127.0.0.1:54321/oauth_callback"

        async def authenticate(self, url, expect=None):
            events.append(("authenticate", url, expect))
            return f"{self.redirect_url}?code=abc123&state=state123"

        async def cancel(self):
            events.append(("cancel",))

        async def finish(self, html=None, url=None):
            events.append(("finish", bool(html)))

    class _WebAuth:
        async def start(self):
            events.append(("start",))
            return _Session()

    class _Flow:
        def __init__(self):
            self.code_verifier = "verifier123"
            self.redirect_uri = None

        def authorization_url(self, **kwargs):
            return "https://accounts.google.com/auth", "state123"

    import google_auth_oauthlib.flow as gflow

    monkeypatch.setattr(ft, "WebAuth", _WebAuth)
    monkeypatch.setattr(auth, "_client_config", lambda: {"installed": {}})
    monkeypatch.setattr(auth, "_exchange_code", lambda flow, code, verifier=None: {
        "success": True,
        "email": "user@example.com",
        "error": "",
    })
    monkeypatch.setattr(gflow.InstalledAppFlow, "from_client_config", lambda *a, **k: _Flow())

    class _Page:
        def __init__(self):
            self.services = []

    result = asyncio.run(auth.authenticate_webauth_impl(object(), _Page()))
    assert result["success"] is True
    assert result["email"] == "user@example.com"
    assert events[0] == ("start",)
    assert any(ev[0] == "authenticate" for ev in events)
    assert any(ev[0] == "finish" and ev[1] is True for ev in events)


def test_authenticate_webauth_impl_cancellation(monkeypatch):
    import flet as ft

    from services.colab import auth

    events = []

    class _Session:
        redirect_url = "http://127.0.0.1:54321/oauth_callback"

        async def authenticate(self, url, expect=None):
            exc = RuntimeError("cancelled")
            exc.code = "cancelled"
            raise exc

        async def cancel(self):
            events.append("cancel")

        async def finish(self, html=None, url=None):
            events.append("finish")

    class _WebAuth:
        async def start(self):
            return _Session()

    class _Flow:
        code_verifier = "v"

        def authorization_url(self, **kwargs):
            return "https://accounts.google.com/auth", "s"

    import google_auth_oauthlib.flow as gflow

    monkeypatch.setattr(ft, "WebAuth", _WebAuth)
    monkeypatch.setattr(auth, "_client_config", lambda: {"installed": {}})
    monkeypatch.setattr(gflow.InstalledAppFlow, "from_client_config", lambda *a, **k: _Flow())

    class _Page:
        def __init__(self):
            self.services = []

    result = asyncio.run(auth.authenticate_webauth_impl(object(), _Page()))
    assert result["success"] is False
    assert "cancelled" in result["error"].lower()
    assert "cancel" in events
