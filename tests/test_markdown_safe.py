"""The Markdown wrapper that protects the packaged Flet client."""

from __future__ import annotations

from core.markdown_safe import safe_markdown


def test_github_alerts_are_neutralized():
    """flutter_markdown_plus 1.0.12 crashes on > [!NOTE] (all five kinds)."""
    for kind in ("NOTE", "TIP", "IMPORTANT", "WARNING", "CAUTION"):
        value = safe_markdown(f"> [!{kind}]\nBody")
        assert f"> **{kind}**" in value.value
        assert "[!" not in value.value
        assert "Body" in value.value


def test_indented_and_nested_alerts_are_neutralized():
    for text, expected in (
        ("  > [!NOTE]\n  > body", "  > **NOTE**\n  > body"),
        ("> > [!TIP]\n> > body", "> > **TIP**\n> > body"),
        (">>> [!WARNING]", ">>> **WARNING**"),
    ):
        value = safe_markdown(text).value
        assert value == expected, value
        assert "[!" not in value


def test_alerts_inside_list_items_are_neutralized():
    for text, expected in (
        ("- > [!NOTE]", "- > **NOTE**"),
        ("1. > [!TIP]", "1. > **TIP**"),
        ("  * > [!WARNING]", "  * > **WARNING**"),
    ):
        value = safe_markdown(text).value
        assert value == expected, value
        assert "[!" not in value


def test_crlf_and_plain_text_survive():
    value = safe_markdown("> [!NOTE]\r\nBody\r\n").value
    assert value == "> **NOTE**\nBody"


def test_fenced_code_is_untouched():
    text = "```\n> [!NOTE]\n```"
    assert safe_markdown(text).value == text


def test_blank_line_between_quote_and_alert_is_untouched():
    text = ">\n\n[!NOTE]\nx"
    assert safe_markdown(text).value == text


def test_plain_markdown_and_tables_are_untouched():
    value = "| a | b |\n|---|---|\n| 1 | 2 |"
    assert safe_markdown(value).value == value
