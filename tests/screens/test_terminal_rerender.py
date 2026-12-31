"""Flet component diffs a freshly built Terminal in place (no remount).

flet-terminal 0.5 documents building ``Terminal`` on each component render so
property changes (theme, font size, modifiers) reach the same client widget.
This pins that contract so a future Flet change cannot silently replace the
terminal and wipe its buffer.
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[2] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import flet as ft
from flet.controls.base_control import BaseControl
from flet.controls.object_patch import ObjectPatch
from flet_terminal import Terminal, TerminalStyle


def _tree(font_size: float):
    term = Terminal(
        text_style=TerminalStyle(font_family="JetBrains Mono", font_size=font_size),
        expand=True,
    )
    return ft.Column(
        controls=[ft.Container(content=ft.Text("keys")), term],
        spacing=0,
        expand=True,
    )


def test_recreated_terminal_is_patched_not_replaced():
    old = _tree(11.0)
    new = _tree(14.0)
    patch, _added, _removed = ObjectPatch.from_diff(
        old, new, control_cls=BaseControl, frozen=True
    )
    ops = patch.patch
    assert ops == [
        {
            "op": "replace",
            "path": ["controls", 1, "text_style", "font_size"],
            "value": 14.0,
        }
    ]
    # No add/remove of the Terminal node itself.
    assert all(op.get("op") not in ("add", "remove") for op in ops)


def test_reconciled_terminal_object_is_the_live_handle():
    """Flet 1.2 migrates identity/parent/index to the fresh render object.

    The new Terminal takes over the old _i, gets the parent, and session
    patch_control reindexes it as the live control, so storing the latest
    render object on the entry is the correct imperative handle.
    """
    old = _tree(11.0)
    old_term = old.controls[1]
    old_term._i = 42
    new = _tree(14.0)
    new_term = new.controls[1]

    _patch, added, removed = ObjectPatch.from_diff(
        old, new, control_cls=BaseControl, frozen=True
    )
    added_terms = [c for c in added if isinstance(c, Terminal)]
    removed_terms = [c for c in removed if isinstance(c, Terminal)]
    assert new_term in added_terms
    assert old_term in removed_terms
    # The fresh object takes over the logical identity of the old one;
    # session.patch_control indexes added controls and skips will_unmount
    # when the same _i appears in both lists.
    assert new_term._i == old_term._i == 42
    assert new_term._parent is not None
