import asyncio
import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger("colab_auth")


async def init_impl(service) -> bool:
    """Initialize the colab_cli State singleton and check availability."""
    try:

        def _init():
            from services.colab.cli_state import get_state

            # Build (and cache) the configured State once. The service keeps
            # no separate copy; every caller goes through cli_state.
            get_state("oauth2")
            service._cli_available = True
            return True

        return await asyncio.to_thread(_init)
    except Exception as e:
        logger.error("Failed to init colab_cli: %s", e)
        service._cli_available = False
        return False


async def ensure_online_impl(service):
    """Gate a session operation on connectivity and a readable sign-in.

    Raises ConnectionError when Google is unreachable, AuthLockedError when
    the keyring is locked, or AuthRequiredError when nobody is signed in.
    """

    def _check():
        try:
            with urllib.request.urlopen("https://oauth2.googleapis.com/", timeout=3):
                return True
        except urllib.error.HTTPError:
            # An HTTP response (including a 404 for this root path) proves
            # DNS, TLS, and the remote service are reachable.
            return True
        except Exception:
            # Any other failure is offline. Importantly this catches the
            # AttributeError urllib raises on Android (its proxy detection
            # path), which used to escape the narrower tuple, crash the
            # reachability check itself, and flip a working network to
            # "offline" at boot.
            return False

    is_online = await asyncio.to_thread(_check)
    if not is_online:
        from core.constants import ERR_NETWORK

        raise ConnectionError(ERR_NETWORK)

    # Every session operation calls this first. Checking the keyring here
    # keeps colab_cli's own get_credentials() from falling into its
    # interactive remote-OAuth flow (input()) when the keyring is locked or
    # empty; the UI gets AuthLockedError/AuthRequiredError instead.
    from services.colab.cli_state import ensure_credentials

    await asyncio.to_thread(ensure_credentials)


def _auth_status_for_error(exc: BaseException) -> str:
    """Classify only explicit credential rejection as signed out."""
    response = getattr(exc, "response", None)
    status_code = getattr(response, "status_code", None) or getattr(exc, "code", None)
    if status_code in (400, 401):
        return "unauthenticated"
    if status_code is not None:
        return "unavailable"
    message = str(exc).lower()
    if any(marker in message for marker in ("invalid_grant", "invalid credentials")):
        return "unauthenticated"
    return "unavailable"


def _auth_error_message(exc: BaseException) -> str:
    name = type(exc).__name__
    if name in ("KeyringLocked", "AuthLockedError", "TimeoutError"):
        return (
            "Your system keyring is locked. Unlock it (or its login keyring) "
            "and try again."
        )
    if name == "AuthRequiredError":
        return "Sign in to Colab to continue."
    status_code = getattr(getattr(exc, "response", None), "status_code", None)
    status_code = status_code or getattr(exc, "code", None)
    if status_code is not None:
        return f"Google sign-in verification returned HTTP {status_code}. Try again."
    return (
        "Could not verify sign-in with Google "
        f"({name}). Check your connection and retry."
    )


def _verifier_path() -> str:
    """The PKCE verifier lives in app storage, beside the state files."""
    from services.colab.cli_state import storage_root

    return os.path.join(storage_root(), "code_verifier.txt")


def _client_config() -> dict:
    """The OAuth client JSON bundled with colab-cli."""
    from importlib import resources

    return json.loads(
        resources.files("colab_cli").joinpath("oauth_config.json").read_text()
    )


def _exchange_code(flow, code: str, verifier: str | None = None) -> dict:
    """Exchange an authorization code and store/refresh the token.

    Shared by the manual paste-code flow and desktop WebAuth. Clears the
    oauthlib scope before exchange so partial consent does not raise, then
    restores the granted scopes (colab-cli 0.8.1 behavior).
    """
    from google.auth.transport.requests import Request

    from services.colab.cli_state import reset_client, set_token_json

    if verifier:
        flow.code_verifier = verifier
        if hasattr(flow, "oauth2session"):
            flow.oauth2session.code_verifier = verifier
    if hasattr(flow, "oauth2session"):
        flow.oauth2session.scope = None
    token = (
        flow.fetch_token(code=code, code_verifier=verifier)
        if verifier
        else flow.fetch_token(code=code)
    )
    if hasattr(flow, "oauth2session") and isinstance(token, dict):
        flow.oauth2session.scope = token.get("scope")
    creds = flow.credentials

    # Same keyring entry the CLI reads (google-colab-cli / oauth_token).
    # A locked keyring must fail here with a message the sign-in card can
    # show, not surface as a bare KeyringLocked traceback.
    from keyring.errors import KeyringLocked

    try:
        set_token_json(creds.to_json())
    except KeyringLocked as exc:
        raise RuntimeError(
            "Your system keyring is locked. Unlock it and sign in again."
        ) from exc
    except TimeoutError as exc:
        raise RuntimeError(
            "The system keyring did not respond. Unlock it and sign in again."
        ) from exc

    creds.refresh(Request())
    try:
        set_token_json(creds.to_json())
    except Exception:
        # The pre-refresh token is already stored and its refresh_token
        # is valid; the next check refreshes it again.
        logger.warning("Could not store the refreshed token", exc_info=True)
    reset_client()

    import urllib.parse
    import urllib.request

    qs = urllib.parse.urlencode({"access_token": creds.token})
    url = f"https://oauth2.googleapis.com/tokeninfo?{qs}"
    with urllib.request.urlopen(url, timeout=10) as resp:
        info = json.loads(resp.read().decode("utf-8"))

    return {
        "success": True,
        "email": info.get("email", ""),
        "error": "",
    }


def desktop_webauth_available(page) -> bool:
    """True on Windows/Linux/macOS where Flet WebAuth loopback can run."""
    try:
        import flet as ft

        return bool(
            page is not None
            and not getattr(page, "web", False)
            and page.platform
            in (
                ft.PagePlatform.WINDOWS,
                ft.PagePlatform.LINUX,
                ft.PagePlatform.MACOS,
            )
        )
    except Exception:
        return False


def _webauth_error_message(exc: BaseException) -> str:
    code = str(getattr(exc, "code", "") or "").lower()
    mapping = {
        "cancelled": "Sign-in was cancelled.",
        "timeout": "Sign-in timed out. Try again.",
        "no_browser": "Could not open a browser for sign-in.",
        "popup_blocked": "The sign-in window was blocked. Try again.",
        "invalid_redirect_url": "The sign-in redirect was rejected.",
        "concurrent_authenticate": "Another sign-in is already in progress.",
    }
    if code in mapping:
        return mapping[code]
    detail = str(exc).strip()
    return f"Sign-in failed: {detail}" if detail else "Sign-in failed."


async def get_auth_url_impl(service) -> str:
    """Generate the OAuth2 authorization URL for the user to visit."""

    def _get_url():
        from colab_cli.auth import PUBLIC_SCOPES, REMOTE_REDIRECT_URI
        from google_auth_oauthlib.flow import InstalledAppFlow

        flow = InstalledAppFlow.from_client_config(_client_config(), PUBLIC_SCOPES)
        flow.redirect_uri = REMOTE_REDIRECT_URI
        auth_url, _ = flow.authorization_url(prompt="consent", token_usage="remote")

        try:
            verifier_path = _verifier_path()
            os.makedirs(os.path.dirname(verifier_path), exist_ok=True)
            with open(verifier_path, "w") as f:
                f.write(flow.code_verifier)
            os.chmod(verifier_path, 0o600)
        except Exception as e:
            logger.error("Failed to save OAuth2 code verifier: %s", e)

        return auth_url

    return await asyncio.to_thread(_get_url)


async def authenticate_oauth2_impl(service, code: str) -> dict:
    """Complete the manual OAuth2 flow with the pasted authorization code."""

    def _auth(code):
        from colab_cli.auth import PUBLIC_SCOPES, REMOTE_REDIRECT_URI
        from google_auth_oauthlib.flow import InstalledAppFlow

        flow = InstalledAppFlow.from_client_config(_client_config(), PUBLIC_SCOPES)
        flow.redirect_uri = REMOTE_REDIRECT_URI

        verifier_path = _verifier_path()
        verifier = None
        if os.path.exists(verifier_path):
            try:
                with open(verifier_path) as f:
                    verifier = f.read().strip() or None
            except Exception as e:
                logger.error("Failed to load OAuth2 code verifier: %s", e)
        try:
            return _exchange_code(flow, code, verifier=verifier)
        finally:
            if os.path.exists(verifier_path):
                try:
                    os.remove(verifier_path)
                except Exception:
                    logger.exception("Suppressed exception")

    try:
        return await asyncio.to_thread(_auth, code)
    except Exception as e:
        return {"success": False, "email": "", "error": str(e)}


def _parse_oauth_callback(callback_url: str) -> tuple[str | None, str]:
    """Return (code, error_message) from an OAuth callback URL."""
    parsed = urllib.parse.urlparse(callback_url or "")
    params = urllib.parse.parse_qs(parsed.query or parsed.fragment or "")
    error = (params.get("error") or [""])[0]
    if error:
        description = (params.get("error_description") or [error])[0]
        return None, str(description)
    code = (params.get("code") or [""])[0]
    return (code or None), ""


async def _complete_oauth_callback(flow, callback_url: str, verifier) -> dict:
    code, error = _parse_oauth_callback(callback_url)
    if error:
        return {"success": False, "email": "", "error": error}
    if not code:
        return {
            "success": False,
            "email": "",
            "error": "Google did not return an authorization code.",
        }
    try:
        return await asyncio.to_thread(_exchange_code, flow, code, verifier)
    except Exception as exc:
        return {"success": False, "email": "", "error": str(exc)}


def _result_page_html(success: bool) -> str:
    if success:
        return (
            "<!DOCTYPE html><html><body style='font-family:sans-serif;"
            "text-align:center;padding:40px'><h2>You're signed in</h2>"
            "<p>You can close this window and return to Colab Shell.</p>"
            "</body></html>"
        )
    return (
        "<!DOCTYPE html><html><body style='font-family:sans-serif;"
        "text-align:center;padding:40px'><h2>Sign-in didn't finish</h2>"
        "<p>Return to Colab Shell and try again.</p></body></html>"
    )


async def authenticate_webauth_impl(service, page) -> dict:
    """Desktop loopback OAuth using Flet 1.2's WebAuth service.

    Opens the system browser, captures the loopback callback, exchanges the
    code, and stores the token in the shared colab-cli keyring entry.
    """
    try:
        import flet as ft
        from colab_cli.auth import PUBLIC_SCOPES
        from google_auth_oauthlib.flow import InstalledAppFlow

        web_auth = ft.WebAuth()
        try:
            if web_auth not in page.services:
                page.services.append(web_auth)
        except Exception:
            pass
        session = await web_auth.start()
        flow = InstalledAppFlow.from_client_config(_client_config(), PUBLIC_SCOPES)
        flow.redirect_uri = session.redirect_url
        auth_url, state = await asyncio.to_thread(
            lambda: flow.authorization_url(
                prompt="consent",
                access_type="offline",
                include_granted_scopes="true",
            )
        )
        verifier = getattr(flow, "code_verifier", None)
        try:
            callback = await session.authenticate(auth_url, expect={"state": state})
        except Exception as exc:
            try:
                await session.cancel()
            except Exception:
                pass
            return {
                "success": False,
                "email": "",
                "error": _webauth_error_message(exc),
            }

        result = await _complete_oauth_callback(flow, callback, verifier)
        try:
            await session.finish(html=_result_page_html(bool(result.get("success"))))
        except Exception:
            pass
        return result
    except Exception as exc:
        logger.warning("Desktop WebAuth failed: %s", exc)
        return {"success": False, "email": "", "error": _webauth_error_message(exc)}


_MOBILE_LOOPBACK_PATH = "/oauth_callback"
_MOBILE_LOOPBACK_TIMEOUT_SEC = 300.0
_MOBILE_LOOPBACK_HTML = (
    b"<!DOCTYPE html><html><head><meta charset='utf-8'><title>Sign-in</title>"
    b"</head><body style='font-family:sans-serif;text-align:center;padding:40px'>"
    b"<h2>Sign-in received</h2>"
    b"<p>You can close this window and return to Colab Shell.</p>"
    b"</body></html>"
)


def mobile_loopback_available(page) -> bool:
    """True for local Android/iOS clients where a loopback listener can run."""
    try:
        import flet as ft

        return bool(
            page is not None
            and not getattr(page, "web", False)
            and page.platform
            in (ft.PagePlatform.ANDROID, ft.PagePlatform.IOS)
        )
    except Exception:
        return False


def browser_auth_available(page) -> bool:
    """True when automatic browser sign-in can run (desktop or mobile loopback)."""
    return bool(desktop_webauth_available(page) or mobile_loopback_available(page))


async def _authenticate_mobile_loopback_impl(service, page) -> dict:
    """Android/iOS loopback OAuth using a local 127.0.0.1 listener.

    The bundled colab-cli OAuth client allows loopback redirects
    (http://127.0.0.1:<port>/oauth_callback) but not an app custom scheme, so
    mobile uses the same loopback pattern as desktop with a stdlib listener
    and the public UrlLauncher service.
    """
    from colab_cli.auth import PUBLIC_SCOPES
    from google_auth_oauthlib.flow import InstalledAppFlow

    expected_state = {"value": ""}
    result_future = asyncio.get_running_loop().create_future()
    port = 0
    server = None

    async def _send(writer, status: str, body: bytes, content_type: str):
        head = (
            f"HTTP/1.1 {status}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\nConnection: close\r\n\r\n"
        ).encode()
        try:
            writer.write(head + body)
            await writer.drain()
        except Exception:
            pass

    async def _handle(reader, writer):
        try:
            try:
                request_line = await asyncio.wait_for(reader.readline(), 10)
                while True:
                    line = await asyncio.wait_for(reader.readline(), 10)
                    if not line or line in (b"\r\n", b"\n"):
                        break
            except Exception:
                return
            parts = request_line.decode("latin-1", "replace").strip().split()
            if len(parts) < 2 or parts[0].upper() != "GET":
                await _send(
                    writer, "400 Bad Request", b"Bad request", "text/plain"
                )
                return
            parsed = urllib.parse.urlparse(parts[1])
            if parsed.path != _MOBILE_LOOPBACK_PATH:
                await _send(writer, "404 Not Found", b"Not Found", "text/plain")
                return
            query = urllib.parse.parse_qs(parsed.query or parsed.fragment or "")
            state = (query.get("state") or [""])[0]
            expected = expected_state["value"]
            if not expected or state != expected:
                await _send(
                    writer, "400 Bad Request", b"Invalid state", "text/plain"
                )
                return
            callback_url = f"http://127.0.0.1:{port}{parsed.path}"
            if parsed.query:
                callback_url += f"?{parsed.query}"
            if parsed.fragment:
                callback_url += f"#{parsed.fragment}"
            if not result_future.done():
                result_future.set_result(callback_url)
            await _send(
                writer,
                "200 OK",
                _MOBILE_LOOPBACK_HTML,
                "text/html; charset=utf-8",
            )
        finally:
            try:
                writer.close()
            except Exception:
                pass

    try:
        import flet as ft

        server = await asyncio.start_server(_handle, "127.0.0.1", 0)
        sockets = server.sockets or []
        if not sockets:
            raise RuntimeError("Could not start local sign-in listener.")
        port = int(sockets[0].getsockname()[1])
        redirect_url = f"http://127.0.0.1:{port}{_MOBILE_LOOPBACK_PATH}"

        flow = InstalledAppFlow.from_client_config(_client_config(), PUBLIC_SCOPES)
        flow.redirect_uri = redirect_url
        auth_url, state = await asyncio.to_thread(
            lambda: flow.authorization_url(
                prompt="consent",
                access_type="offline",
                include_granted_scopes="true",
            )
        )
        verifier = getattr(flow, "code_verifier", None)
        expected_state["value"] = state

        try:
            launched = await ft.UrlLauncher().launch_url(auth_url)
        except Exception as exc:
            logger.warning("Mobile loopback browser launch failed: %s", exc)
            return {
                "success": False,
                "email": "",
                "error": "Could not open a browser for sign-in.",
            }
        if launched is False:
            return {
                "success": False,
                "email": "",
                "error": "Could not open a browser for sign-in.",
            }

        try:
            callback_url = await asyncio.wait_for(
                result_future, _MOBILE_LOOPBACK_TIMEOUT_SEC
            )
        except TimeoutError:
            return {
                "success": False,
                "email": "",
                "error": "Sign-in timed out. Try again.",
            }
        return await _complete_oauth_callback(flow, callback_url, verifier)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("Mobile loopback sign-in failed: %s", exc)
        return {"success": False, "email": "", "error": _webauth_error_message(exc)}
    finally:
        if not result_future.done():
            result_future.cancel()
        if server is not None:
            server.close()
            try:
                await server.wait_closed()
            except Exception:
                pass


async def authenticate_browser_impl(service, page) -> dict:
    """Platform dispatcher: desktop public WebAuth, mobile loopback listener."""
    if desktop_webauth_available(page):
        return await authenticate_webauth_impl(service, page)
    if mobile_loopback_available(page):
        return await _authenticate_mobile_loopback_impl(service, page)
    return {
        "success": False,
        "email": "",
        "error": "Automatic browser sign-in is not available on this platform.",
    }


async def check_auth_impl(service) -> dict:
    """Check if current credentials are valid without ever triggering interactive CLI terminal prompt."""

    def _check():
        import urllib.parse
        import urllib.request

        from google.auth.transport.requests import Request as _Req
        from google.oauth2.credentials import Credentials

        from services.colab.cli_state import (
            delete_token,
            get_token_json,
            set_token_json,
        )

        def result(authenticated, status, email="", expires_in="", error=""):
            return {
                "authenticated": authenticated,
                "email": email,
                "expires_in": expires_in,
                "auth_method": "oauth2",
                "status": status,
                "error": error,
            }

        try:
            from keyring.errors import KeyringLocked

            try:
                token_json = get_token_json()
            except (KeyringLocked, TimeoutError) as lock_err:
                # A locked keyring is neither "signed out" nor a Google
                # outage. Say what the user can actually do about it.
                return result(
                    False, "locked", error=_auth_error_message(lock_err)
                )
            if not token_json:
                return result(False, "unauthenticated")
            try:
                creds = Credentials.from_authorized_user_info(
                    json.loads(token_json)
                )
            except ValueError:
                # A malformed keyring entry must not read as a Google outage:
                # clear it so the sign-in flow can start fresh.
                logger.warning(
                    "Stored OAuth token is malformed; clearing it so sign-in "
                    "can start fresh"
                )
                try:
                    delete_token()
                except Exception:
                    logger.warning(
                        "Could not clear the malformed token", exc_info=True
                    )
                return result(False, "unauthenticated")
            if not creds:
                return result(False, "unauthenticated")

            if creds.expired:
                if not creds.refresh_token:
                    return result(False, "unauthenticated")
                try:
                    creds.refresh(_Req())
                except Exception as ref_err:
                    status = _auth_status_for_error(ref_err)
                    logger.warning(
                        "Token refresh verification failed (%s, %s)",
                        status,
                        type(ref_err).__name__,
                    )
                    return result(
                        status == "authenticated",
                        status,
                        error=(
                            ""
                            if status == "unauthenticated"
                            else _auth_error_message(ref_err)
                        ),
                    )
                try:
                    # Persist the refreshed token in the shared keyring entry.
                    # A write failure must not turn a valid refreshed token
                    # into a signed-out verdict.
                    set_token_json(creds.to_json())
                except Exception:
                    logger.warning(
                        "Could not persist the refreshed token", exc_info=True
                    )

            token = creds.token
            if not token:
                return result(False, "unauthenticated")

            qs = urllib.parse.urlencode({"access_token": token})
            url = f"https://oauth2.googleapis.com/tokeninfo?{qs}"
            with urllib.request.urlopen(url, timeout=10) as resp:
                info = json.loads(resp.read().decode("utf-8"))

            email = info.get("email", "")
            expires_in = info.get("expires_in", "")
            try:
                expires_min = int(expires_in) // 60
                expires_str = f"{expires_min}m"
            except (TypeError, ValueError):
                expires_str = str(expires_in)

            return result(True, "authenticated", email, expires_str)
        except Exception as e:
            status = _auth_status_for_error(e)
            logger.warning("Auth check failed (%s, %s)", status, type(e).__name__)
            return result(
                status == "authenticated",
                status,
                error=("" if status == "unauthenticated" else _auth_error_message(e)),
            )

    return await asyncio.to_thread(_check)


async def clear_token_impl(service) -> bool:
    """Delete the cached OAuth2 token."""

    def _clear():
        from core.storage_patch import resolve_storage_dir
        from services.colab.cli_state import delete_token, reset_client

        removed = False
        try:
            from colab_cli.auth import clear_oauth_token

            removed = bool(clear_oauth_token())
        except Exception:
            logger.warning("Upstream clear_oauth_token failed", exc_info=True)
            try:
                removed = bool(delete_token())
            except Exception:
                logger.warning("Keyring delete failed", exc_info=True)
                removed = False
        reset_client()
        # A pre-keyring install may still have the old file; remove it too.
        legacy = os.path.join(resolve_storage_dir(), "token.json")
        if os.path.exists(legacy):
            try:
                os.remove(legacy)
                removed = True
            except OSError:
                logger.warning("Could not remove %s", legacy, exc_info=True)
        return removed

    return await asyncio.to_thread(_clear)
