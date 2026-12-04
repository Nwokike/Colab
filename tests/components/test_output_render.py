"""The shared notebook/assistant output renderer."""

from __future__ import annotations

import asyncio
import base64

import flet as ft

from components.notebook_cell import output as output_mod
from components.notebook_cell.output import (
    output_panel_height,
    parse_outputs_to_controls,
)


def _text_of(control) -> str:
    value = getattr(control, "value", "") or ""
    if value:
        return value
    return "".join(
        getattr(span, "text", "") or ""
        for span in (getattr(control, "spans", None) or [])
    )


def test_image_output_builds_an_image_not_an_error():
    controls = parse_outputs_to_controls(
        [{"type": "display_data", "data": {"image/png": "iVBORw0KGgo="}}]
    )

    assert len(controls) == 1
    image_box = controls[0]
    assert getattr(image_box, "data", None) == "image"
    assert isinstance(image_box.content, ft.Image)
    assert image_box.content.src == "iVBORw0KGgo="
    assert "Image Error" not in _text_of(image_box)


def test_list_valued_image_data_is_joined():
    controls = parse_outputs_to_controls(
        [{"type": "display_data", "data": {"image/png": ["AAA", "BBB"]}}]
    )

    assert controls[0].content.src == "AAABBB"


def test_pandas_prefers_plain_text_over_raw_html():
    controls = parse_outputs_to_controls(
        [
            {
                "type": "execute_result",
                "data": {
                    "text/html": "<table><tr><td>1</td></tr></table>",
                    "text/plain": "   a\n0  1",
                },
            }
        ]
    )

    text = " ".join(_text_of(control) for control in controls)
    assert "<table>" not in text
    assert "0  1" in text


def test_figure_download_uses_the_app_file_picker(monkeypatch):
    """The viewer's Download button must use save_file(src_bytes=...)."""
    calls = []

    class Picker:
        async def save_file(self, **kwargs):
            calls.append(kwargs)
            return "content://saved"

    class Page:
        file_picker = Picker()

        def pop_dialog(self):
            self.popped = True

    snacks = []
    from core import notifications

    monkeypatch.setattr(
        notifications,
        "show_notification",
        lambda page, message, **kwargs: snacks.append(message),
    )

    page = Page()
    blob = b"\x89PNG\r\n"
    asyncio.run(
        output_mod._save_figure(
            page, base64.b64encode(blob).decode(), "image/png"
        )
    )

    assert calls and calls[0]["src_bytes"] == blob
    assert calls[0]["file_type"] is ft.FilePickerFileType.CUSTOM
    assert calls[0]["allowed_extensions"] == ["png"]
    assert calls[0]["file_name"].endswith(".png")
    assert page.popped is True
    assert snacks and snacks[-1].startswith("✅")


def test_image_output_gets_a_taller_panel():
    images = parse_outputs_to_controls(
        [{"type": "display_data", "data": {"image/png": "AAAA"}}]
    )
    text = parse_outputs_to_controls([{"type": "stream", "text": "hello"}])

    assert output_panel_height(images) >= 220
    assert output_panel_height(text) <= 220
    assert output_panel_height([]) is None
