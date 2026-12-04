"""`colab run`: a fresh VM for one script, then release it (unless kept)."""

from __future__ import annotations

import logging
import uuid

logger = logging.getLogger("fresh_vm")


async def run_on_fresh_vm(
    colab_service,
    state,
    code: str,
    *,
    keep: bool,
    on_output,
    env=None,
    on_created=None,
):
    """Provision a new session, run the script, stop it unless `keep`.

    Returns the generated session name. The stop runs even when the script
    raises, and a provisioning failure gets a best-effort cleanup, so a failed
    run does not knowingly strand a billable VM.
    """
    name = f"run-{uuid.uuid4().hex[:6]}"
    auth_method = getattr(state, "auth_method", "oauth2") or "oauth2"
    cancel = getattr(colab_service, "_cancel_event", None)
    try:
        await colab_service.new_session(
            name=name,
            gpu=getattr(state, "default_gpu", "") or None,
            tpu=getattr(state, "default_tpu", "") or None,
            auth_method=auth_method,
            high_mem=bool(getattr(state, "default_high_mem", False)),
        )
    except Exception:
        # A Stop pressed during provisioning must not leak into the next run:
        # clear it here, since `exec_code` (which normally clears it) never
        # starts.
        if cancel is not None:
            cancel.clear()
        # `new_session` can fail after the backend assigned a runtime (e.g. a
        # store/history write). The local record may still exist, so try to
        # release it before surfacing the error.
        try:
            await colab_service.stop_session(
                name, auth_method=auth_method, reason="fresh_vm_provision_failed"
            )
        except Exception:
            logger.warning(
                "Could not clean up fresh VM %s after a provisioning failure",
                name,
                exc_info=True,
            )
        raise
    try:
        if on_created is not None:
            try:
                on_created(name)
            except Exception:
                logger.warning("Fresh-VM created callback failed", exc_info=True)
        # Stop can be pressed while the VM is still provisioning. `exec_code`
        # clears the flag when it starts, so check it here, before the script.
        if cancel is not None and cancel.is_set():
            cancel.clear()
            raise RuntimeError("Execution cancelled by user")
        await colab_service.exec_code(
            code,
            name,
            timeout=float(getattr(state, "default_timeout", 30.0)),
            auth_method=auth_method,
            on_output=on_output,
            intercept_oauth=True,
            env=env,
            interactive=True,
        )
    finally:
        if not keep:
            try:
                await colab_service.stop_session(
                    name, auth_method=auth_method, reason="fresh_vm_run"
                )
            except Exception:
                logger.warning(
                    "Could not stop fresh VM %s", name, exc_info=True
                )
    return name
