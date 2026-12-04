"""Markdown that cannot crash the packaged Flet client on GitHub alerts.

Flet 1.1.4's desktop client pins flutter_markdown_plus 1.0.12, whose inline
builder throws ``Bad state: Too many elements`` on ``> [!NOTE]`` (and TIP /
IMPORTANT / WARNING / CAUTION). Neutralizing the marker keeps the text and
the tables working, including indented and nested blockquotes; fenced code is
left untouched.
"""

from __future__ import annotations

import re

import flet as ft

_ALERT_RE = re.compile(
    r"^(?P<quote>[ \t]{0,3}"
    r"(?:(?:[-*+]|\d{1,3}[.)])[ \t]+)?"
    r"(?:>[ \t]*)+)"
    r"\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\][ \t]*$"
)


def safe_markdown(value: str, **kwargs) -> ft.Markdown:
    lines: list[str] = []
    fence: str | None = None
    for raw in (value or "").splitlines():
        stripped = raw.lstrip()
        if fence is not None:
            if stripped.startswith(fence):
                fence = None
            lines.append(raw)
            continue
        if stripped.startswith(("```", "~~~")):
            fence = stripped[:3]
            lines.append(raw)
            continue
        match = _ALERT_RE.match(raw.rstrip("\r"))
        if match:
            lines.append(
                f"{match.group('quote')}**{match.group(2)}**"
            )
            continue
        lines.append(raw)
    kwargs.setdefault("extension_set", ft.MarkdownExtensionSet.GITHUB_WEB)
    return ft.Markdown("\n".join(lines), **kwargs)
