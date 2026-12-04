import base64
import logging
import time

import flet as ft

from components.ansi_parser import parse_ansi_to_flet_text
from core import tokens
from core.theme import AppColors

logger = logging.getLogger("colab")

_IMAGE_MIMES = ("image/png", "image/jpeg", "image/gif", "image/webp")
_IMAGE_SUFFIXES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}
# JSON first (it is pretty-printed below); text/plain before text/html so rich
# outputs that carry both (pandas, statsmodels …) show their readable repr
# instead of raw markup, since Flet has no HTML renderer.
_TEXT_MIMES = (
    "application/json",
    "text/plain",
    "application/javascript",
    "text/markdown",
    "text/html",
)

# One rendered figure gets this much room in a scrollable output box.
_IMAGE_HEIGHT = 220


def _as_text(value) -> str:
    """nbformat stores text fields as a string OR a list of lines."""
    if isinstance(value, list):
        return "".join(str(v) for v in value)
    return str(value or "")


async def _save_figure(page, source: str, mime: str) -> None:
    """Save one figure through the app's one FilePicker (SAF-safe)."""
    from core.notifications import show_notification

    picker = getattr(page, "file_picker", None)
    if picker is None:
        show_notification(page, "File picker is unavailable", is_error=True)
        return
    suffix = _IMAGE_SUFFIXES.get(mime, ".png")
    filename = f"figure-{time.strftime('%Y%m%d-%H%M%S')}{suffix}"
    try:
        blob = base64.b64decode(source)
    except Exception as ex:
        show_notification(page, f"❌ Could not decode figure: {ex}", is_error=True)
        return
    try:
        # src_bytes is mandatory on Android/web and writes the file itself;
        # the returned value may be a content:// URI, so never open() it.
        path = await picker.save_file(
            dialog_title="Save figure",
            file_name=filename,
            file_type=ft.FilePickerFileType.CUSTOM,
            allowed_extensions=[suffix.lstrip(".")],
            src_bytes=blob,
        )
    except Exception as ex:
        logger.exception("Figure save failed")
        page.pop_dialog()
        show_notification(page, f"❌ Save failed: {ex}", is_error=True)
        return
    if path:
        page.pop_dialog()
        show_notification(page, f"✅ Saved {filename}")


def _open_image_viewer(page, source: str, mime: str = "image/png") -> None:
    """Full-size figure in Flet's native pan/zoom viewer, with Download."""
    try:
        width = min(760, int((getattr(page, "width", None) or 820) - 80))
        height = min(560, int((getattr(page, "height", None) or 820) - 180))
    except (TypeError, ValueError):
        width, height = 720, 520
    page.show_dialog(
        ft.AlertDialog(
            title=ft.Text("Figure"),
            content=ft.Container(
                content=ft.InteractiveViewer(
                    content=ft.Image(src=source, fit=ft.BoxFit.CONTAIN),
                    min_scale=0.5,
                    max_scale=6,
                    pan_enabled=True,
                    scale_enabled=True,
                ),
                width=width,
                height=height,
            ),
            actions=[
                ft.FilledButton(
                    "Download",
                    icon=ft.Icons.DOWNLOAD_ROUNDED,
                    on_click=lambda e: page.run_task(
                        _save_figure, page, source, mime
                    ),
                ),
                ft.TextButton("Close", on_click=lambda e: page.pop_dialog()),
            ],
        )
    )


def _image_control(b64, page=None, mime: str = "image/png") -> ft.Control:
    # Flet 1.x takes the image source in `src`; a base64 string is accepted
    # there directly (no `data:` prefix needed). A fixed height with CONTAIN
    # shows the WHOLE figure; the previous unconstrained image overflowed the
    # output box, so auto-scroll pinned the view to its bottom.
    source = _as_text(b64).replace("\n", "").replace("\r", "")
    image = ft.Image(
        src=source,
        fit=ft.BoxFit.CONTAIN,
        height=_IMAGE_HEIGHT - tokens.SPACE_MD,
    )
    return ft.Container(
        content=image,
        margin=ft.Margin(0, tokens.SPACE_SM, 0, tokens.SPACE_SM),
        data="image",
        tooltip="Tap to zoom",
        on_click=(
            (lambda e: _open_image_viewer(page, source, mime)) if page else None
        ),
    )


def output_panel_height(controls: list[ft.Control]) -> int | None:
    """Height for a scrollable output box holding text and figures.

    Text keeps the legacy 36..220 px box. A figure needs room to be legible,
    so each image gets `_IMAGE_HEIGHT`; the whole box is capped so a plotting
    loop cannot take over the screen.
    """
    if not controls:
        return None
    line_count = 0
    image_count = 0
    for ctrl in controls:
        if getattr(ctrl, "data", None) == "image":
            image_count += 1
            continue
        text = getattr(ctrl, "value", "") or ""
        if not text:
            text = "".join(
                getattr(span, "text", "") or ""
                for span in (getattr(ctrl, "spans", None) or [])
            )
        line_count += max(text.count("\n") + 1, 1)
    height = line_count * 20 + 16
    if image_count:
        height += image_count * _IMAGE_HEIGHT
        return min(max(height, 36), 480)
    return min(max(height, 36), 220)


def output_has_image(controls: list[ft.Control]) -> bool:
    """Whether the output box contains a figure (drives auto-scroll)."""
    return any(getattr(ctrl, "data", None) == "image" for ctrl in controls)


def parse_outputs_to_controls(outputs: list, page=None) -> list[ft.Control]:
    output_controls = []
    for out in outputs:
        if len(output_controls) >= 1000:
            break
        otype = out.get("type")
        if otype == "stream":
            is_err = out.get("name") == "stderr"
            output_controls.append(
                parse_ansi_to_flet_text(
                    raw_text=_as_text(out.get("text", "")),
                    default_size=tokens.FONT_SM,
                    is_error=is_err,
                )
            )
        elif otype == "error":
            traceback = "\n".join(str(t) for t in out.get("traceback", []))
            output_controls.append(
                parse_ansi_to_flet_text(
                    raw_text=traceback,
                    default_size=tokens.FONT_SM,
                    is_error=True,
                )
            )
        elif otype == "clear_output":
            # Marker output: the renderer clears above this point.
            output_controls.append(ft.Container(height=0, content=ft.Text("")))
        elif otype in ("execute_result", "display_data", "update_display_data"):
            data = out.get("data", {}) or {}
            handled = False
            for mime in _IMAGE_MIMES:
                if mime in data:
                    try:
                        output_controls.append(_image_control(data[mime], page, mime))
                        handled = True
                    except Exception as e:
                        output_controls.append(
                            ft.Text(f"Image Error: {e}", color=AppColors.ERROR)
                        )
                        handled = True
                    break
            if not handled and "image/svg+xml" in data:
                # SVG is XML, not base64 — render the source as text.
                output_controls.append(
                    ft.Text(_as_text(data["image/svg+xml"])[:4000], size=tokens.FONT_XS)
                )
                handled = True
            if not handled:
                for mime in _TEXT_MIMES:
                    if mime in data:
                        text = _as_text(data[mime])
                        if mime == "application/json":
                            import json

                            try:
                                text = json.dumps(json.loads(text), indent=2)
                            except Exception:
                                pass
                        output_controls.append(
                            parse_ansi_to_flet_text(
                                raw_text=text, default_size=tokens.FONT_SM
                            )
                        )
                        handled = True
                        break
            if not handled:
                output_controls.append(
                    ft.Text("(unsupported output)", size=tokens.FONT_XS, italic=True)
                )
    return output_controls
