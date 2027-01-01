import asyncio
import logging
import threading
import time

import flet as ft

from core import tokens

logger = logging.getLogger("stdin_hook")


def show_stdin_dialog(
    page: ft.Page, prompt, snack_func=None, cancel_event=None, **kwargs
):
    """Interactive dialog for kernel/GCP OAuth stdin requests."""
    input_event = threading.Event()
    user_input = {"value": ""}
    # pending -> confirmed -> closed (normal flow); cancelled on Cancel/Back
    # or external Stop. The ephemeral auth hook uses this to distinguish
    # Confirm from Cancel before propagating credentials.
    outcome = {"value": "pending"}

    if isinstance(prompt, dict):
        content_dict = prompt.get("content", {})
        prompt_str = content_dict.get("prompt", str(prompt))
        is_password = content_dict.get("password", False)
    else:
        prompt_str = str(prompt) if prompt else "Input required"
        is_password = any(
            kw in prompt_str.lower()
            for kw in ("password", "token", "secret", "hf_", "api_key", "getpass")
        )

    logger.info("[stdin_hook] Prompt requested: %s", prompt_str)

    extracted_url = None
    for word in prompt_str.split():
        if word.startswith(("http://", "https://")):
            extracted_url = word.strip("'\"),;:")
            break

    requested_ephemeral = str(kwargs.get("ephemeral_kind") or "").strip().lower()
    if requested_ephemeral in ("drive", "gcp"):
        ephemeral_kind = requested_ephemeral
    elif extracted_url and "authorize-for-drive-credentials-ephem" in extracted_url:
        ephemeral_kind = "drive"
    else:
        ephemeral_kind = None
    is_ephemeral_oauth = ephemeral_kind is not None
    auth_label = "Google Cloud" if ephemeral_kind == "gcp" else "Google Drive"

    dialog_field = ft.TextField(
        label="Verification Code (Paste code here and click Submit)"
        if extracted_url
        else "Verification Code / Input",
        autofocus=False,
        password=is_password and not bool(extracted_url),
        can_reveal_password=is_password and not bool(extracted_url),
    )

    def _close_dialog(success=True, message=None):
        if not dialog.open:
            return
        if outcome["value"] in ("pending", "confirmed"):
            outcome["value"] = "closed"
        dialog.open = False
        try:
            page.update()
        except Exception:
            logger.debug("Could not close stdin dialog", exc_info=True)
        if snack_func and success and is_ephemeral_oauth:
            snack_func(f"✅ {auth_label} authorized successfully!")
        elif snack_func and not success and message:
            snack_func(f"❌ {message}")

    async def _close_dialog_async(success=True, message=None):
        _close_dialog(success, message)

    def _close_from_thread(success=True, message=None):
        """Schedule the dialog close on the page loop (safe for worker threads)."""
        try:
            page.run_task(_close_dialog_async, success, message)
        except Exception:
            logger.debug("Could not schedule stdin dialog close", exc_info=True)
            _close_dialog(success, message)

    def _cancel_input(message: str):
        outcome["value"] = "cancelled"
        _close_dialog(False, message)
        input_event.set()

    on_complete = kwargs.get("on_complete")
    if isinstance(on_complete, dict):
        on_complete["fn"] = _close_from_thread
        on_complete["outcome"] = outcome

    def _show_verifying():
        dialog.title = ft.Text("Verifying Authorization...")
        dialog.content = ft.Column(
            [
                ft.Row(
                    [
                        ft.ProgressRing(
                            width=tokens.SPINNER_MD,
                            height=tokens.SPINNER_MD,
                            stroke_width=3,
                        ),
                        ft.Text(
                            "Checking credentials with Google servers...",
                            size=tokens.FONT_SM,
                            weight=ft.FontWeight.BOLD,
                        ),
                    ],
                    spacing=tokens.SPACE_MD,
                ),
                ft.Text(
                    "Please wait up to 20 seconds while Google syncs your authorization across their backend...",
                    size=tokens.FONT_XS,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                ),
            ],
            tight=True,
            spacing=tokens.SPACE_SM,
        )
        dialog.actions = [
            ft.TextButton(
                "Cancel",
                on_click=lambda e: _cancel_input("Authorization cancelled"),
            )
        ]
        dialog.update()

    def _submit_input(e=None):
        if not dialog.open:
            return
        if is_ephemeral_oauth:
            outcome["value"] = "confirmed"
            _show_verifying()
        else:
            user_input["value"] = dialog_field.value or ""
            outcome["value"] = "closed"
            dialog.open = False
            try:
                page.update()
            except Exception:
                logger.debug("Could not close stdin dialog", exc_info=True)
        input_event.set()

    def _cancel_handler(e=None):
        if is_ephemeral_oauth:
            _cancel_input("Authorization cancelled")
            return
        user_input["value"] = ""
        outcome["value"] = "closed"
        _close_dialog(False, None)
        input_event.set()

    dialog_field.on_submit = _submit_input

    display_text = prompt_str
    if extracted_url and len(extracted_url) > 60:
        display_text = display_text.replace(extracted_url, "").strip()
        if not display_text or any(
            heading in display_text
            for heading in (
                "Google Drive Authorization Required",
                "Google Cloud Authorization Required",
            )
        ):
            if is_ephemeral_oauth:
                display_text = (
                    f"{auth_label} Authorization Required.\n\n"
                    "1. Click '🌐 Open Link in Browser' below and choose your Google account.\n"
                    "2. Click 'Allow' on the Google permission page.\n\n"
                    "Once the web page says 'Please close this window', return here and click 'Confirm & Continue' below!"
                )
            else:
                display_text = (
                    "GCP / Google Cloud Authorization Required.\n\n"
                    "1. Click '🌐 Open Link in Browser' below and sign into your Google account.\n"
                    "2. Click 'Allow' to grant credentials access.\n"
                    "3. Copy the verification code (`4/0AX...`), paste it into the box below, and click 'Submit'!"
                )

    content_controls = [ft.Text(display_text, size=tokens.FONT_SM, selectable=True)]
    if extracted_url:

        async def _launch_url_task(e=None):
            await ft.UrlLauncher().launch_url(extracted_url)

        async def _copy_url_task(e=None):
            await ft.Clipboard().set(extracted_url)
            if snack_func:
                snack_func("Copied URL to clipboard!")

        content_controls.append(
            ft.Row(
                [
                    ft.FilledButton(
                        "🌐 Open Link in Browser",
                        on_click=lambda e: page.run_task(_launch_url_task, e),
                    ),
                    ft.IconButton(
                        ft.Icons.COPY_ROUNDED,
                        tooltip="Copy URL",
                        on_click=lambda e: page.run_task(_copy_url_task, e),
                    ),
                ],
                wrap=True,
            )
        )
    if not is_ephemeral_oauth:
        content_controls.append(dialog_field)

    dialog = ft.AlertDialog(
        title=ft.Text("Authentication / Input Required"),
        content=ft.Column(
            controls=content_controls, tight=True, spacing=tokens.SPACE_MD
        ),
        actions=[
            ft.TextButton("Cancel", on_click=_cancel_handler),
            ft.FilledButton(
                "Confirm & Continue" if is_ephemeral_oauth else "Submit",
                on_click=_submit_input,
            ),
        ],
        modal=True,
    )

    def _on_dismiss(e=None):
        # Android system Back pops the dialog route directly. Unblock the
        # kernel with an empty reply instead of letting the worker wait out
        # the 300 s timeout with no visible dialog. Anything except a
        # programmatic-closed dialog counts as a cancel for ephemeral OAuth.
        user_input["value"] = ""
        if outcome["value"] != "closed":
            outcome["value"] = "cancelled"
        input_event.set()

    dialog.on_dismiss = _on_dismiss

    async def _show():
        if cancel_event is not None and cancel_event.is_set():
            outcome["value"] = "cancelled"
            return
        page.show_dialog(dialog)
        await asyncio.sleep(0)
        page.update()

    if cancel_event is not None and cancel_event.is_set():
        outcome["value"] = "cancelled"
        return ""
    page.run_task(_show)
    # Wait in short slices so Stop can close the dialog and unblock the
    # execution thread; a plain 300 s wait made Cancel ineffective.
    deadline = time.monotonic() + 300
    while not input_event.is_set():
        if cancel_event is not None and cancel_event.is_set():
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        input_event.wait(min(0.25, remaining))
    if not input_event.is_set():
        outcome["value"] = "cancelled"
        _close_dialog(False, None)
        return ""
    return user_input["value"]


def setup_global_stdin_hook(page: ft.Page, colab_service, snack_func):
    colab_service.default_stdin_hook = lambda prompt, *args, **kwargs: (
        show_stdin_dialog(
            page,
            prompt,
            snack_func,
            *args,
            cancel_event=getattr(colab_service, "_cancel_event", None),
            **kwargs,
        )
    )
