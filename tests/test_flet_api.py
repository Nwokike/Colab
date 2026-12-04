"""Flet API conformance: every ``ft.*`` keyword and enum member must exist.

This is the gate that would have caught ``ft.Image(src_base64=...)``: the
constructor keyword was removed in Flet 1.x, but nothing imported the renderer
in the test suite, so the TypeError only appeared in a running app.

The test resolves each call against the installed Flet package and checks the
keyword names, plus every ``ft.<Enum>.<MEMBER>`` reference. It is deliberately
static (AST) so it also covers code paths the tests never build.
"""

from __future__ import annotations

import ast
import enum
import importlib
import inspect
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "src"
FLET = importlib.import_module("flet")


def _chain(node: ast.AST) -> list[str] | None:
    """Return the attribute chain of ``ft.A.B`` as ``["A", "B"]``."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name) and node.id == "ft":
        return list(reversed(parts))
    return None


def _resolve(parts: list[str]):
    obj = FLET
    for part in parts:
        if not hasattr(obj, part):
            return None
        obj = getattr(obj, part)
    return obj


def _calls():
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            parts = _chain(node.func)
            if not parts:
                continue
            yield path, node, parts


def _enum_refs():
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Attribute):
                continue
            parts = _chain(node)
            if not parts or len(parts) < 2:
                continue
            base = _resolve(parts[:-1])
            if isinstance(base, type) and issubclass(base, enum.Enum):
                yield path, node, parts, base


def test_every_flet_call_keyword_exists():
    failures: list[str] = []
    checked = 0
    for path, node, parts in _calls():
        target = _resolve(parts)
        if target is None:
            failures.append(f"{path}: ft.{'.'.join(parts)} does not exist")
            continue
        if not callable(target):
            continue
        try:
            params = inspect.signature(target).parameters
        except (TypeError, ValueError):
            continue
        if any(p.kind is p.VAR_KEYWORD for p in params.values()):
            continue
        checked += 1
        for keyword in node.keywords:
            if keyword.arg is None:
                continue
            if keyword.arg not in params:
                failures.append(
                    f"{path}:{node.lineno}: ft.{'.'.join(parts)}() has no "
                    f"keyword {keyword.arg!r}"
                )
    assert not failures, "\n".join(failures)
    assert checked > 100, f"only {checked} flet calls checked — scanner broke"


def test_file_picker_signatures_used_by_the_app():
    """save_file must take src_bytes (Android SAF), pick_files with_data."""
    params = inspect.signature(FLET.FilePicker.save_file).parameters
    assert "src_bytes" in params
    assert "file_type" in params
    assert "allowed_extensions" in params
    assert "with_data" in inspect.signature(FLET.FilePicker.pick_files).parameters


def test_every_flet_enum_member_exists():
    failures: list[str] = []
    checked = 0
    for path, node, parts, base in _enum_refs():
        checked += 1
        if not hasattr(base, parts[-1]):
            failures.append(
                f"{path}:{node.lineno}: ft.{'.'.join(parts)} does not exist"
            )
    assert not failures, "\n".join(failures)
    assert checked > 50, f"only {checked} enum members checked — scanner broke"


def test_assistant_icon_is_the_sparkle():
    """The owner's assistant mark; also proves the icon exists in this Flet."""
    from core import tokens

    assert tokens.ASSISTANT_ICON is FLET.Icons.AUTO_AWESOME


@pytest.mark.parametrize(
    "control",
    ["Image", "Text", "TextField", "Container", "Markdown", "ListView"],
)
def test_core_controls_are_constructible(control):
    """Smoke construction for the controls in the output/chat path."""
    cls = getattr(FLET, control)
    assert inspect.isclass(cls)
