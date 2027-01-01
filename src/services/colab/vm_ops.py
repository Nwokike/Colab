import logging
from collections.abc import Callable

logger = logging.getLogger("colab_vm_ops")


async def mount_drive_impl(
    service,
    session_name: str,
    path: str = "/content/drive",
    auth_method: str = "oauth2",
    on_output: Callable | None = None,
    stdin_hook: Callable | None = None,
) -> bool:
    """Mount Google Drive at the given path."""
    await service._ensure_online()
    code = f"from google.colab import drive\ndrive.mount('{path}')"
    try:
        outputs = await service.exec_code(
            code,
            session_name,
            timeout=600,
            auth_method=auth_method,
            on_output=on_output,
            intercept_oauth=True,
            stdin_hook=stdin_hook,
            interactive=True,
        )
        for out in outputs or []:
            if out.get("output_type") == "error":
                raise RuntimeError(out.get("evalue") or "Drive mount failed on the VM")
        return True
    except Exception:
        logger.exception("mount_drive failed")
        return False


async def install_packages_impl(
    service,
    session_name: str,
    packages: list,
    auth_method: str = "oauth2",
    on_output: Callable | None = None,
) -> bool:
    """Install Python packages on the VM."""
    await service._ensure_online()
    code = f"""
import subprocess, sys
try:
    subprocess.check_call(['uv', 'pip', 'install', '--system'] + {packages!r})
    print('Installation Complete (via uv)!')
except:
    subprocess.check_call([sys.executable, '-m', 'pip', 'install'] + {packages!r})
    print('Installation Complete (via pip)!')
"""
    try:
        await service.exec_code(
            code,
            session_name,
            timeout=300,
            auth_method=auth_method,
            on_output=on_output,
        )
        return True
    except Exception:
        logger.exception("install_packages failed")
        return False


async def auth_gcp_on_vm_impl(
    service,
    session_name: str,
    auth_method: str = "oauth2",
    on_output: Callable | None = None,
    stdin_hook: Callable | None = None,
) -> bool:
    """Authenticate GCP on the VM.

    Uses Colab's ephemeral auth (`auth_user_ephemeral`) first so the already
    signed-in app account is propagated to the VM with no browser/code. If
    that fails for a non-cancellation reason, retries once with the legacy
    gcloud `--no-launch-browser` copy-code flow as a fallback.
    """
    await service._ensure_online()

    async def _attempt(use_ephem: bool):
        if use_ephem:
            service._gcp_auth_cancelled = False
        flag = "1" if use_ephem else "0"
        code = (
            f"import os\nos.environ['USE_AUTH_EPHEM'] = '{flag}'\n"
            "from google.colab import auth\nauth.authenticate_user()"
        )
        try:
            outputs = await service.exec_code(
                code,
                session_name,
                timeout=600,
                auth_method=auth_method,
                on_output=on_output,
                intercept_oauth=True,
                stdin_hook=stdin_hook,
                interactive=True,
            )
        except Exception as ex:
            if "Execution cancelled by user" in str(ex) or getattr(
                service, "_gcp_auth_cancelled", False
            ):
                logger.info("Auth GCP cancelled by user")
                return None
            logger.exception("Auth GCP attempt failed (ephemeral=%s)", use_ephem)
            return False
        if getattr(service, "_gcp_auth_cancelled", False):
            logger.info("Auth GCP cancelled by user")
            return None
        for out in outputs or []:
            if out.get("output_type") == "error":
                if use_ephem and getattr(service, "_gcp_auth_cancelled", False):
                    logger.info("Auth GCP cancelled by user")
                    return None
                logger.info(
                    "Auth GCP attempt returned an error (ephemeral=%s): %s",
                    use_ephem,
                    out.get("evalue") or "no detail",
                )
                return False
        return True

    try:
        result = await _attempt(True)
        if result is None:
            return False
        if result is False:
            logger.info("Ephemeral Auth GCP failed; retrying legacy gcloud flow")
            result = await _attempt(False)
            if result is None:
                return False
        return bool(result)
    except Exception:
        logger.exception("auth_gcp_on_vm failed")
        return False
