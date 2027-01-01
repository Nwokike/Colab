import asyncio
import datetime
import json
import logging
import time
from collections.abc import Callable

from services.colab.cli_state import history_logger

logger = logging.getLogger("colab_execution")


def _parse_propagation_response(resp) -> dict:
    """Extract the JSON payload from a credentials-propagation response.

    Bodies can be ``<prefix>\n{json}``, HTML, plain text, or empty; none of
    those should raise inside the websocket hook and strand the kernel.
    """
    text = getattr(resp, "text", "") or ""
    for candidate in (text, text.split("\n", 1)[-1], text.rsplit("\n", 1)[-1]):
        candidate = candidate.strip()
        if not candidate:
            continue
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return {}


_EPHEMERAL_AUTH = {
    "dfs_ephemeral": {
        "kind": "drive",
        "label": "Google Drive",
        "service": "Drive mount",
    },
    "auth_user_ephemeral": {
        "kind": "gcp",
        "label": "Google Cloud",
        "service": "GCP authentication",
    },
}


def _drive_propagation_failure_message(status: int | None, data: dict) -> str:
    """Actionable text for a failed Drive credential propagation."""
    headline = "Drive credentials could not be propagated"
    if status is not None and status != 200:
        headline += f" (HTTP {status})"
    lines = [headline + "."]
    detail = data.get("error") or data.get("message")
    if isinstance(detail, str) and detail.strip():
        lines.append(f"Server said: {detail.strip()[:300]}")
    lines.append(
        "If the browser showed an account chooser, re-run the command and "
        "select the Google account you are signed in with. Approving Drive "
        "access as a different account makes propagation fail even though "
        "consent succeeded."
    )
    return "\n".join(lines)


def _join_text(value) -> str:
    """Jupyter ``stream`` text may arrive as a string or a list of chunks.

    The wire format sends a string; the nbformat file format uses a list.
    Normalising here is what stops a list chunk rendering as Python repr
    (``"['line\\n']"``) in the cell.
    """
    if isinstance(value, list):
        return "".join(str(v) for v in value)
    if value is None:
        return ""
    return str(value)


def _to_cell_output(out: dict) -> dict:
    """Map a normalized Jupyter output dict to the cell's stored shape.

    Upstream (``colab_cli.runtime.execute_code``) hands our hook the dict
    produced by ``jupyter_kernel_client.client.output_hook`` — already
    normalized to ``output_type``/``text``/``data`` — so this is a shape
    translation, not a re-parse of raw messages.

    Rich outputs keep their mime bundle. Flattening to ``text/plain`` here is
    what used to discard every ``image/png`` before it could be rendered or
    exported.

    ``clear_output`` is deliberately unhandled: ``colab_cli``'s wrapper clears
    its buffer and then reports indexes against an empty list, so the message
    never reaches a custom hook. Surfacing it would mean bypassing
    ``runtime.execute_code`` — forking an upstream contract that also carries
    its timeout and error-synthesis behaviour. Same limitation as `colab exec`.
    """
    otype = out.get("output_type")
    if otype == "stream":
        entry = {"type": "stream", "text": _join_text(out.get("text", ""))}
        if out.get("name"):
            entry["name"] = out["name"]
        return entry
    if otype in ("execute_result", "display_data"):
        entry = {"type": otype, "data": out.get("data") or {}}
        if out.get("metadata") is not None:
            entry["metadata"] = out["metadata"]
        if otype == "execute_result":
            entry["execution_count"] = out.get("execution_count")
        elif out.get("transient") is not None:
            entry["transient"] = out["transient"]
        return entry
    if otype == "error":
        return {
            "type": "error",
            "ename": out.get("ename") or "Error",
            "evalue": out.get("evalue") or "",
            "traceback": out.get("traceback") or [],
        }
    # Unknown message kinds are preserved rather than dropped, so a future
    # upstream output type degrades to "unknown" instead of vanishing.
    return {"type": otype or "unknown", **out}


# How long to wait for the shell reply after the kernel reports idle. The
# reply is sent immediately after idle; a missing one means the socket is
# wedged, not that the code is slow.
_SHELL_REPLY_TIMEOUT_SEC = 15.0


def _stream_interactive(
    runtime,
    code: str,
    *,
    on_output: Callable | None,
    stdin_hook: Callable | None,
    cancel_event,
    timeout: float | None = None,
) -> list[dict]:
    """Slice-polled kernel loop with stdin, cancellation and connection checks.

    ``jupyter_kernel_client``'s ``execute_interactive`` waits on an event a
    closed websocket does not set (and busy-polls once its deadline passes), so
    a dropped socket could stall the caller. This is colab_cli's streaming pattern plus the stdin channel.

    ``timeout`` is an idle limit: how long to wait for the next output or
    stdin request. ``None`` or ``0`` means no limit (cells and scripts run
    until Stop); a positive value bounds auth/mount dialogs. The shell reply
    after idle is always bounded separately.
    """
    import queue
    import threading

    from jupyter_kernel_client.client import output_hook as default_output_hook

    outputs: list[dict] = []
    client = runtime.kernel_client._manager.client
    msg_id = client.execute(code, allow_stdin=True)
    idle = timeout if timeout and timeout > 0 else None
    last_activity = time.monotonic()

    def _idle_remaining() -> float | None:
        """Seconds left before the idle limit, or None when unlimited."""
        if idle is None:
            return None
        return idle - (time.monotonic() - last_activity)

    def _check_idle():
        remaining = _idle_remaining()
        if remaining is not None and remaining <= 0:
            raise TimeoutError(
                f"No output from the kernel for {idle:g}s. "
                "Press Stop, or raise the timeout in Settings."
            )

    def _next_wait() -> float:
        """One slice, shortened to the remaining idle budget."""
        remaining = _idle_remaining()
        return 1.0 if remaining is None else max(0.0, min(1.0, remaining))

    def _interrupt():
        try:
            # `interrupt` is on the KernelClient, not the websocket client.
            runtime.kernel_client.interrupt()
        except Exception:
            logger.warning("Kernel interrupt failed", exc_info=True)

    def _check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            cancel_event.clear()
            threading.Thread(target=_interrupt, daemon=True).start()
            raise RuntimeError("Execution cancelled by user")

    def _send_empty_reply(request):
        try:
            reply = client.session.msg("input_reply", {"value": ""})
            if isinstance(request, dict) and "header" in request:
                reply["parent_header"] = request["header"]
            client.stdin_channel.send(reply)
        except Exception:
            logger.warning("Could not answer stdin", exc_info=True)

    def _pending_stdin():
        channel = getattr(client, "stdin_channel", None)
        if channel is None:
            return None
        try:
            return channel.get_msg(timeout=0)
        except (queue.Empty, TimeoutError):
            return None

    while True:
        if not client.connection_ready.is_set():
            raise RuntimeError("Connection was lost.")
        _check_cancel()
        _check_idle()
        request = _pending_stdin()
        if request is not None:
            if stdin_hook is not None:
                stdin_hook(request)
            else:
                _send_empty_reply(request)
            # Waiting for the user is not the kernel being silent.
            last_activity = time.monotonic()
            continue
        try:
            msg = client.get_iopub_msg(timeout=_next_wait())
        except (queue.Empty, TimeoutError):
            continue
        header = msg.get("header") or {}
        content = msg.get("content") or {}
        if header.get("msg_type") == "status" and content.get(
            "execution_state"
        ) in ("dead", "restarting"):
            raise RuntimeError(
                "Kernel "
                f"{content.get('execution_state')} before the code finished."
            )
        if (msg.get("parent_header") or {}).get("msg_id") != msg_id:
            continue
        last_activity = time.monotonic()
        new_indexes = default_output_hook(outputs, msg)
        if on_output and new_indexes:
            for index in sorted(new_indexes):
                if index < len(outputs):
                    on_output(_to_cell_output(outputs[index]))
        if header.get("msg_type") == "status" and content.get(
            "execution_state"
        ) == "idle":
            break

    reply_deadline = time.monotonic() + _SHELL_REPLY_TIMEOUT_SEC
    while True:
        if not client.connection_ready.is_set():
            raise RuntimeError("Connection was lost.")
        _check_cancel()
        remaining = reply_deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(
                "The kernel finished but did not send its result. "
                "Reopen the session to reconnect."
            )
        try:
            reply = client.get_shell_msg(timeout=min(1.0, remaining))
        except (queue.Empty, TimeoutError):
            continue
        if (reply.get("parent_header") or {}).get("msg_id") == msg_id:
            break

    reply_content = reply.get("content", {}) if reply else {"status": "error"}
    if reply_content.get("status") == "error" and not any(
        out.get("output_type") == "error" for out in outputs
    ):
        error = {
            "output_type": "error",
            "ename": reply_content.get("ename", "Error"),
            "evalue": reply_content.get("evalue", "Unknown error"),
            "traceback": reply_content.get("traceback", []),
        }
        outputs.append(error)
        if on_output:
            on_output(_to_cell_output(error))
    return outputs


async def exec_code_impl(
    service,
    code: str,
    session_name: str,
    timeout: float = 30.0,
    auth_method: str = "oauth2",
    on_output: Callable | None = None,
    intercept_oauth: bool = True,
    stdin_hook: Callable | None = None,
    env: dict | None = None,
    interactive: bool = False,
) -> dict:
    """Execute Python code in a session.

    ``interactive`` selects the kernel path: a cell, script or auth dialog
    streams through the app's slice-polled loop (``_stream_interactive``);
    batch work (AI tools, installs, zip, keep-alive) uses colab_cli's
    ``execute_code``. For both paths ``timeout`` is an idle limit (no new
    output for N seconds); ``0`` disables it. Cells and scripts pass 0 and are
    ended by Stop; mount/auth pass 600.

    `env` maps KEY -> VALUE for remote-kernel environment injection (upstream
    `colab run/exec --env` analog). Values travel to the kernel ONLY — history
    logs the user code plus key NAMES (`env_keys`), never values. This is a
    deliberate divergence from upstream, which logs the prelude verbatim.
    """
    await service._ensure_online()
    service._cancel_event.clear()

    def _exec():
        import re

        from colab_cli.runtime import ColabRuntime

        from services.colab.session_ops import (
            _cli_state,
            _store_call,
            load_session_fresh,
        )
        from services.colab.session_ops import (
            _refresh_runtime_token_sync as _heal_runtime_token,
        )

        if service._cancel_event.is_set():
            service._cancel_event.clear()
            raise RuntimeError("Execution cancelled by user")

        st = _cli_state(auth_method)
        s = load_session_fresh(st, session_name)
        if not s:
            raise ValueError(f"Session '{session_name}' not found")

        # Validate env keys with upstream `colab exec --env` semantics
        # (colab_cli/commands/execution.py: _parse_env_vars/_build_env_prelude).
        # The upstream helpers call typer.Exit on bad input; the GUI needs a
        # ValueError instead, so the two rules are mirrored here: strict KEY
        # regex + split("=", 1).
        env_vars: dict = {}
        if env:
            for raw_key, raw_value in dict(env).items():
                key = str(raw_key)
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                    raise ValueError(
                        f"Invalid environment variable key {key!r}. Expected a "
                        "valid environment variable name (KEY=VALUE)."
                    )
                env_vars[key] = str(raw_value)
        if env_vars:
            lines = ["import os"]
            lines.extend(f"os.environ[{k!r}] = {v!r}" for k, v in env_vars.items())
            env_prelude = "\n".join(lines) + "\n"
        else:
            env_prelude = ""

        def on_started(kid):
            s.kernel_id = kid
            _store_call(st.store.add,s)

        def on_sess(sid):
            s.session_id = sid
            _store_call(st.store.add,s)

        def _new_runtime():
            return ColabRuntime(
                s.url,
                s.token,
                kernel_id=s.kernel_id,
                session_id=s.session_id,
                on_kernel_started=on_started,
                on_session_started=on_sess,
            )

        runtime = _new_runtime()
        preflight_code = (
            "import os; os.makedirs('/content', exist_ok=True); os.chdir('/content')"
        )

        for attempt in range(2):
            try:
                # Bounded: the preflight is two fast statements, so a long
                # silence means a wedged/running kernel, not slow code. 120 s
                # still absorbs a previous cell that is finishing.
                runtime.execute_code(preflight_code, timeout=120.0)
                break
            except Exception as e:
                from colab_cli.utils import is_terminal_error

                if not is_terminal_error(e):
                    raise
                # 404/401 can mean a stale proxy token or an unavailable
                # runtime. Refresh once, but never infer assignment death here.
                if attempt == 0 and _heal_runtime_token(st, session_name):
                    fresh = load_session_fresh(st, session_name)
                    if fresh:
                        s = fresh
                        runtime = _new_runtime()
                        continue
                raise ValueError(
                    "Colab could not reach this runtime (401/404). "
                    "The local session record and documents were kept; "
                    "verify the runtime in Colab before retrying."
                ) from e

        service._track_runtime(runtime)
        s.running = "exec(code)"
        s.last_execution = (
            "code",
            None,
            datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d %H:%M:%S"),
        )
        _store_call(st.store.add,s)

        def output_hook(out):
            if service._cancel_event.is_set():
                service._cancel_event.clear()
                try:
                    runtime.kernel_client.interrupt()
                except Exception:
                    logger.exception("Suppressed exception")
                raise RuntimeError("Execution cancelled by user")
            if on_output:
                on_output(_to_cell_output(out))

        if intercept_oauth:
            from colab_cli.auth import get_credentials
            from colab_cli.utils import get_status_code

            def ephemeral_auth_hook(deserialize_msg, wsclient):
                content = deserialize_msg.get("content", {})
                auth_type = str(
                    content.get("request", {}).get("authType") or ""
                ).lower()
                meta = _EPHEMERAL_AUTH.get(auth_type)
                if meta is None:
                    return False
                is_gcp = auth_type == "auth_user_ephemeral"
                auth_label = meta["label"]
                service_label = meta["service"]
                ephemeral_kind = meta["kind"]

                msg_id = deserialize_msg.get("metadata", {}).get("colab_msg_id")
                if on_output:
                    on_output(
                        f"{service_label} needs Google credentials — checking authorization..."
                    )

                url = f"{st.client.colab_domain}/tun/m/credentials-propagation/{s.endpoint}"
                base_params = {
                    "authuser": "0",
                    "authtype": auth_type,
                    "version": "2",
                    "propagate": "true",
                    "record": "false",
                }
                creds = get_credentials(
                    st.client_oauth_config, provider=st.auth_provider
                )

                def _post(dryrun: str):
                    # Refresh the propagation token, then POST. Returns
                    # (status_code, parsed_json_body, raw_text).
                    params = dict(base_params, dryrun=dryrun)
                    resp = creds.request("GET", url, params=params)
                    token = None
                    if get_status_code(resp) == 200:
                        parsed = _parse_propagation_response(resp)
                        token = parsed.get("token") or parsed.get("xsrfToken")
                    headers = {"x-goog-colab-token": token}
                    post_kwargs = {}
                    if auth_type == "dfs_ephemeral":
                        post_kwargs["files"] = {"file_id": (None, "empty.ipynb")}
                    resp = creds.request(
                        "POST",
                        url,
                        params=params,
                        headers=headers,
                        **post_kwargs,
                    )
                    return (
                        get_status_code(resp),
                        _parse_propagation_response(resp),
                        getattr(resp, "text", "") or "",
                    )

                def _send_reply():
                    reply = wsclient.session.msg(
                        "input_reply",
                        {
                            "value": {
                                "type": "colab_reply",
                                "colab_msg_id": msg_id,
                            }
                        },
                    )
                    if "header" in deserialize_msg:
                        reply["parent_header"] = deserialize_msg["header"]
                    wsclient.stdin_channel.send(reply)

                def _report_failure(status, data, body):
                    message = _drive_propagation_failure_message(status, data)
                    if on_output:
                        on_output(message)
                    history_logger().log_event(
                        session_name,
                        "gcp_auth_failed" if is_gcp else "drive_auth_failed",
                        {"status": status, "body": (body or "")[:2000]},
                    )

                completion: dict = {}

                def _auth_cancelled() -> bool:
                    return (
                        service._cancel_event.is_set()
                        or completion.get("outcome", {}).get("value") == "cancelled"
                    )

                def _finish_auth(success=True, message=None):
                    callback = completion.get("fn")
                    if callable(callback):
                        try:
                            callback(success, message)
                        except Exception:
                            logger.debug(
                                "Ephemeral auth dialog close failed", exc_info=True
                            )

                def _abort_cancelled():
                    if on_output:
                        on_output(
                            f"{auth_label} authorization cancelled — {service_label} aborted."
                        )
                    if is_gcp:
                        try:
                            service._gcp_auth_cancelled = True
                        except Exception:
                            pass
                    _finish_auth(False, None)
                    _send_reply()
                    return True

                if _auth_cancelled():
                    return _abort_cancelled()

                # 1) Dry-run check: are credentials already authorized for this VM?
                status, data, body = _post("true")
                if _auth_cancelled():
                    return _abort_cancelled()
                if not data.get("success"):
                    uri = data.get("unauthorized_redirect_uri") or data.get(
                        "unauthorizedRedirectUri"
                    )
                    if uri:
                        if active_stdin_hook:
                            if on_output:
                                on_output(
                                    f"{auth_label} authorization required — opening sign-in dialog."
                                )
                            prompt_text = (
                                f"{auth_label} Authorization Required\n\n"
                                f"Click 'Open Link in Browser' below and grant access to your {auth_label}.\n\n"
                                "After granting access, return here and tap 'Confirm & Continue'.\n\n"
                                + uri
                            )
                            try:
                                active_stdin_hook(
                                    prompt_text,
                                    on_complete=completion,
                                    ephemeral_kind=ephemeral_kind,
                                )
                            except TypeError:
                                # Custom hooks in tests/embedders accept only the prompt.
                                active_stdin_hook(prompt_text)
                            if _auth_cancelled():
                                return _abort_cancelled()
                        elif on_output:
                            on_output(
                                f"ERROR: {auth_label} authorization required. Visit: {uri}"
                            )
                            _send_reply()
                            return True
                    else:
                        # Not an auth challenge: approving again cannot fix it.
                        _report_failure(status, data, body)
                        _send_reply()
                        return True

                # 2) Propagate credentials to the VM (dryrun=false). Retry briefly
                #    to absorb Google's backend sync delay right after the user
                #    grants access.
                for attempt in range(6):
                    if _auth_cancelled():
                        return _abort_cancelled()
                    status, data, body = _post("false")
                    if _auth_cancelled():
                        return _abort_cancelled()
                    if status == 200:
                        if on_output:
                            on_output(
                                f"Credentials propagated — resuming {service_label}..."
                            )
                        _finish_auth(True)
                        _send_reply()
                        return True
                    if attempt < 5:
                        deadline = time.monotonic() + 2.0
                        while time.monotonic() < deadline:
                            if _auth_cancelled():
                                return _abort_cancelled()
                            time.sleep(
                                min(0.2, max(0.0, deadline - time.monotonic()))
                            )

                _report_failure(status, data, body)
                _finish_auth(False, None)
                # Reply anyway so the kernel resumes and reports the real mount
                # error instead of hanging until the execution timeout.
                _send_reply()
                return True

            runtime.colab_request_hook = ephemeral_auth_hook

        active_stdin_hook = stdin_hook or service.default_stdin_hook
        wrapped_user_stdin_hook = None
        if active_stdin_hook is not None:

            def _app_stdin_hook(prompt, *args, **kwargs):
                try:
                    res = active_stdin_hook(prompt, *args, **kwargs)
                except TypeError:
                    res = active_stdin_hook(prompt)
                try:
                    kc = runtime.kernel_client
                    wsclient = (
                        getattr(kc._manager, "client", None)
                        if kc and hasattr(kc, "_manager")
                        else None
                    )
                    if wsclient and hasattr(wsclient, "stdin_channel"):
                        content = {"value": res}
                        reply_msg = wsclient.session.msg("input_reply", content)
                        if isinstance(prompt, dict) and "header" in prompt:
                            reply_msg["parent_header"] = prompt["header"]
                        wsclient.stdin_channel.send(reply_msg)
                        logger.info(
                            "[colab_service] Successfully sent input_reply over WebSocket from our app code."
                        )
                except Exception:
                    logger.exception(
                        "[colab_service] Failed to send input_reply over WebSocket: %s"
                    )
                return res

            wrapped_user_stdin_hook = _app_stdin_hook

        def _execute_interactive(code_to_run):
            return _stream_interactive(
                runtime,
                code_to_run,
                on_output=on_output,
                stdin_hook=wrapped_user_stdin_hook,
                cancel_event=service._cancel_event,
                timeout=timeout,
            )

        def _execute_main():
            # Env prelude goes AFTER the /content preflight (separate call
            # above) and BEFORE user code — upstream execution.py:234-235.
            code_to_run = env_prelude + code
            if interactive:
                return _execute_interactive(code_to_run)
            return runtime.execute_code(
                code_to_run,
                output_hook=output_hook if on_output else None,
                timeout=timeout,
            )

        try:
            for attempt in range(2):
                try:
                    outputs = _execute_main()
                except Exception as e:
                    err_str = str(e)
                    status = (
                        getattr(getattr(e, "response", None), "status_code", None)
                    )
                    # 401 and 404 can both mean a stale/expired runtime-proxy
                    # token OR a dead runtime — never infer assignment death
                    # from the status alone; heal the token and retry first.
                    lost = (
                        "Connection was lost" in err_str
                        or "Kernel dead" in err_str
                        or "Kernel restarting" in err_str
                    )
                    is_runtime_gone = (
                        lost
                        or status in (401, 404)
                        or "404" in err_str
                        or "401" in err_str
                        or "Not Found" in err_str
                        or "Unauthorized" in err_str
                    )
                    if not is_runtime_gone:
                        raise
                    # A stale runtime-proxy token 401/404s exactly like a
                    # dead kernel. Heal once before removing a live session.
                    if attempt == 0 and _heal_runtime_token(st, session_name):
                        fresh = load_session_fresh(st, session_name)
                        if fresh:
                            s = fresh
                            old_runtime = runtime
                            runtime = _new_runtime()
                            service._untrack_runtime(old_runtime)
                            service._track_runtime(runtime)
                            if intercept_oauth:
                                runtime.colab_request_hook = ephemeral_auth_hook
                            continue
                    logger.warning(
                        "Kernel execution lost the runtime for session %s; "
                        "preserving its local record",
                        session_name,
                    )
                    if lost:
                        raise RuntimeError(
                            "The runtime disconnected while the code was "
                            "running. Reopen the session to reconnect; the "
                            "session record and documents were kept."
                        ) from e
                    raise RuntimeError(
                        "Colab could not reach this runtime (401/404). "
                        "The local session record and documents were kept; "
                        "verify the runtime in Colab before retrying."
                    ) from e
                history_logger().log_event(
                    session_name,
                    "execution",
                    {
                        # DIVERGENCE from upstream (deliberate): upstream logs
                        # the prelude WITH plaintext values. We log user code
                        # plus key NAMES only — values never touch history,
                        # logs passthrough, or export.
                        "code": code,
                        "env_keys": sorted(env_vars),
                        "outputs": outputs,
                    },
                )
                return outputs
        finally:
            service._untrack_runtime(runtime)
            if intercept_oauth and runtime:
                runtime.colab_request_hook = None
            s.running = None
            try:
                if load_session_fresh(st, session_name):
                    _store_call(st.store.add,s)
            except Exception:
                logger.warning(
                    "Could not refresh session state during execution cleanup; "
                    "preserving its local record",
                    exc_info=True,
                )
            finally:
                runtime.stop()

    return await asyncio.to_thread(_exec)
