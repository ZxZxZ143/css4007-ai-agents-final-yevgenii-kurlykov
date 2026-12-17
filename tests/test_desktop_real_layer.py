"""desktop.* tools on the real `ComtypesUia` layer with a scripted COM backend.

The mock layer returns the same element object from a snapshot and from a screen point. The real one
does not: a point gives a fresh element without its ancestors, often the text inside a button.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_desktop_tools import APP, Rig, box
from test_desktop_uia import BUTTON, EDIT, TEXT, WINDOW, FakeBackend, raw

from deskpilot.adapters import ToolError
from deskpilot.desktop.pointer import MockInput
from deskpilot.desktop.types import Rect
from deskpilot.desktop.uia import ComtypesUia, RawElement
from deskpilot.desktop.windows import MockWindowSource
from deskpilot.policy import RiskClass

INVOKE = frozenset({"invoke"})


class PointBackend(FakeBackend):
    """Answers a screen point like Windows: the deepest (last) element there, no ancestors."""

    def at_point(self, x: int, y: int) -> tuple[RawElement, int] | None:
        hits = [r for r in self.items if r.rect.contains(x, y)]
        return (hits[-1], self.root) if hits else None


def start(tmp_path: Path, *items: RawElement) -> tuple[Rig, str, PointBackend, dict[str, Any]]:
    source = MockWindowSource()
    win = source.add("Друзья - Discord", exe=APP)
    area = raw(WINDOW, "Друзья - Discord", rect=win.rect)
    backend = PointBackend([area, *items])
    backend.root = win.hwnd
    layer = ComtypesUia(source, backend_factory=lambda: backend)
    rig = Rig(tmp_path, source=source, uia=layer, input_layer=MockInput())
    wid = rig.window(win.title)
    rig.allow(wid)
    rig.call("desktop.elements", window=wid)
    return rig, wid, backend, look(rig, wid)


def look(rig: Rig, wid: str) -> dict[str, Any]:
    shot = rig.call("desktop.look", window=wid, why_not_elements="no elements here").data
    marks = {m.split(" ", 2)[2].strip("«»"): int(m.split(" ", 1)[0]) for m in shot["marks"]}
    return {"shot_id": shot["shot_id"], "marks": marks}


def test_a_mark_inside_a_named_window_can_be_clicked(tmp_path: Path) -> None:
    rig, _, _, shot = start(
        tmp_path, raw(BUTTON, "Магазин", parent=0, patterns=INVOKE, rect=box(0))
    )
    out = rig.call("desktop.click", shot_id=shot["shot_id"], mark=shot["marks"]["Магазин"])
    assert out.risk is RiskClass.MODIFY and not out.asked
    assert rig.input.events[-1][0] == "click"


def test_a_mark_whose_centre_is_its_own_text_can_be_clicked(tmp_path: Path) -> None:
    rig, _, _, shot = start(
        tmp_path,
        raw(BUTTON, "Магазин", parent=0, patterns=INVOKE, rect=box(0)),
        raw(TEXT, "Новые товары", parent=1, rect=Rect(160, 112, 300, 138)),
    )
    out = rig.call("desktop.click", shot_id=shot["shot_id"], mark=shot["marks"]["Магазин"])
    assert out.risk is RiskClass.MODIFY
    assert rig.input.events[-1][0] == "click"


@pytest.mark.parametrize(
    ("button", "text"), [("Магазин", "Удалить сервер"), ("Удалить сервер", "Магазин")]
)
def test_the_riskier_of_the_mark_and_its_text_decides(
    tmp_path: Path, button: str, text: str
) -> None:
    rig, _, _, shot = start(
        tmp_path,
        raw(BUTTON, button, parent=0, patterns=INVOKE, rect=box(0)),
        raw(TEXT, text, parent=1, rect=Rect(160, 112, 300, 138)),
    )
    out = rig.call(
        "desktop.click", shot_id=shot["shot_id"], mark=shot["marks"][button], approve=False
    )
    assert out.risk is RiskClass.DANGEROUS and out.asked
    assert "Удалить сервер" in out.action.summary
    assert not rig.input.events


def test_another_control_over_the_mark_is_named_and_not_clicked(tmp_path: Path) -> None:
    rig, _, backend, shot = start(
        tmp_path, raw(BUTTON, "Магазин", parent=0, patterns=INVOKE, rect=box(0))
    )
    backend.items.append(raw(BUTTON, "Реклама", parent=0, patterns=INVOKE, rect=box(0)))
    with pytest.raises(ToolError, match="Реклама"):
        rig.call("desktop.click", shot_id=shot["shot_id"], mark=shot["marks"]["Магазин"])
    assert not rig.input.events


def test_the_focused_field_is_the_one_from_the_listing(tmp_path: Path) -> None:
    field = raw(EDIT, "Поиск", parent=0, patterns=frozenset({"value"}), rect=box(0), focusable=True)
    rig, _, _, _ = start(tmp_path, field)
    layer, win = rig.uia, rig.src.windows()[0]
    listed = next(e for e in layer.snapshot(win).elements if e.name == "Поиск")
    pointed = layer.element_at(*box(0).center)
    assert listed.parent_name == pointed.parent_name == "Друзья - Discord"
