"""M12-FIX round 1: one test (or more) per finding of the whole-loop review of desktop control.

Everything runs on the mock layers through the real registry and the real gate (`Rig.call`).
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import ToolMessage
from test_desktop_tools import Rig, ScriptedUser, box, takeover_rig

from deskpilot.adapters import ToolError, ToolOutcome
from deskpilot.adapters.desktop_models import ElementsResult
from deskpilot.adapters.desktop_runtime import DesktopRuntime, digest_of
from deskpilot.agent.graph import supersede_listings
from deskpilot.desktop import policy as dp
from deskpilot.desktop import screen as screen_module
from deskpilot.desktop.pointer import MockInput
from deskpilot.desktop.screen import ImageStore, MockScreen
from deskpilot.desktop.secret_fields import is_secret, policy_label
from deskpilot.desktop.types import AppWindow, DesktopError, Rect, UiElement
from deskpilot.desktop.uia import RawElement, to_element
from deskpilot.desktop.windows import MockWindowSource, plan_move
from deskpilot.policy import RiskClass

# ---- 1: nothing acts, reads or takes a picture after a halt ------------------------------------


def _halted_rig(tmp_path: Path) -> tuple[Rig, str, str]:
    rig = Rig(tmp_path, user=ScriptedUser("Stop"))
    wid, win = rig.open_app("Editor")
    rig.uia.add(win, "edit", "Notes text", actions={"focus", "set_text"}, rect=box(0), focused=True)
    rig.uia.add(win, "button", "Bold", actions={"invoke"}, rect=box(1))
    rig.allow(wid)
    rig.refs(wid)
    shot = rig.call("desktop.look", window=wid).data["shot_id"]
    return rig, wid, shot


def _calls_for(rig: Rig, wid: str, shot: str) -> dict[str, dict[str, Any]]:
    refs = rig.refs(wid)
    return {
        "desktop.windows": {},
        "desktop.use": {"window": wid},
        "desktop.elements": {"window": wid},
        "desktop.act": {"ref": refs["Bold"], "action": "invoke"},
        "desktop.set_text": {"ref": refs["Notes text"], "text": "x"},
        "desktop.scroll": {"window": wid, "direction": "down"},
        "desktop.look": {"window": wid},
        "desktop.click": {"shot_id": shot, "mark": 1},
        "desktop.type": {"text": "x"},
        "desktop.key": {"chord": "tab"},
    }


def test_after_a_halt_no_tool_acts_reads_or_asks(tmp_path: Path) -> None:
    rig, wid, shot = _halted_rig(tmp_path)
    calls = _calls_for(rig, wid, shot)
    rig.runtime.halt()
    uia_before, win_before, events = len(rig.uia.calls), len(rig.src.calls), len(rig.input.events)
    for tool, args in calls.items():
        with pytest.raises(ToolError, match="took over"):
            rig.call(tool, approve=False, **args)  # the summary stops it: no card is built
    assert (len(rig.uia.calls), len(rig.input.events)) == (uia_before, events)
    assert len(rig.src.calls) == win_before and not rig.user.questions  # type: ignore[union-attr]


def test_execute_itself_refuses_after_a_halt(tmp_path: Path) -> None:
    """Even when a prepared call reaches execute, the halted run reads and sends nothing."""
    rig, wid, shot = _halted_rig(tmp_path)
    calls = _calls_for(rig, wid, shot)
    rig.runtime.halt()
    uia_before, events = len(rig.uia.calls), len(rig.input.events)
    for tool, args in calls.items():
        spec = rig.deps.registry.get(tool)
        assert spec is not None and spec.execute is not None
        with pytest.raises(ToolError, match="took over"):
            spec.execute(spec.args_model(**args), rig.deps.ctx)
    assert (len(rig.uia.calls), len(rig.input.events)) == (uia_before, events)


def test_cancel_stops_every_tool_too(tmp_path: Path) -> None:
    rig, wid, shot = _halted_rig(tmp_path)
    calls = _calls_for(rig, wid, shot)
    rig.runtime._cancel = threading.Event()
    rig.runtime._cancel.set()
    for tool, args in calls.items():
        with pytest.raises(ToolError, match="cancelled"):
            rig.call(tool, approve=False, **args)


# ---- 2: the card names the real pointer action --------------------------------------------------


def _send_window(rig: Rig) -> dict[str, Any]:
    wid, win = rig.open_app("Chat")
    rig.uia.add(win, "edit", "Message", actions={"set_text", "focus"}, rect=box(0))
    rig.uia.add(win, "button", "Send", actions={"invoke"}, rect=box(1))
    rig.allow(wid)
    rig.refs(wid)
    return rig.call("desktop.look", window=wid).data


KINDS = {
    "en": {
        "left": "click",
        "double": "double-click",
        "right": "right-click",
        "hover": "move the pointer",
    },
    "ru": {
        "left": "нажать",
        "double": "дважды нажать",
        "right": "нажать правой кнопкой",
        "hover": "навести указатель",
    },
}


@pytest.mark.parametrize("language", ["en", "ru"])
@pytest.mark.parametrize("kind", ["left", "double", "right", "hover"])
def test_click_card_names_the_real_action(tmp_path: Path, language: str, kind: str) -> None:
    rig = Rig(tmp_path, language=language)
    shot = _send_window(rig)
    phrase = KINDS[language][kind]
    unclear = rig.call(
        "desktop.click",
        approve=False,
        shot_id=shot["shot_id"],
        x=shot["width"] - 10,
        y=shot["height"] - 10,
        kind=kind,
    )
    assert unclear.asked and phrase in unclear.action.summary.lower(), unclear.action.summary
    mark = next(int(m.split()[0]) for m in shot["marks"] if "Send" in m)
    known = rig.call("desktop.click", approve=False, shot_id=shot["shot_id"], mark=mark, kind=kind)
    if known.asked:
        assert phrase in known.action.summary and "«Send»" in known.action.summary


def test_click_phrases_are_distinct_and_default_to_click() -> None:
    for lang in ("en", "ru"):
        phrases = {dp.click_phrase(k, lang) for k in ("left", "double", "right", "hover")}  # type: ignore[arg-type]
        assert len(phrases) == 4
    assert dp.click_phrase("left", "en") == "click"


# ---- 3: set_text replaces; foreign text is dangerous ---------------------------------------------


def _edit_rig(tmp_path: Path, value: str, language: str = "en") -> tuple[Rig, str, dict[str, str]]:
    rig = Rig(tmp_path, language=language)
    wid, win = rig.open_app("Editor")
    rig.uia.add(win, "edit", "Title", actions={"set_text", "focus"}, rect=box(0), value=value)
    rig.allow(wid)
    return rig, wid, rig.refs(wid)


def test_set_text_into_an_empty_field_is_a_plain_type(tmp_path: Path) -> None:
    rig, _wid, refs = _edit_rig(tmp_path, "")
    out = rig.call("desktop.set_text", ref=refs["Title"], text="hello")
    assert out.risk is RiskClass.MODIFY and not out.asked and "type into" in out.action.summary


@pytest.mark.parametrize(
    ("language", "phrase"), [("en", "replace the text in"), ("ru", "заменить текст в")]
)
def test_set_text_over_foreign_text_asks_and_says_replace(
    tmp_path: Path, language: str, phrase: str
) -> None:
    rig, _wid, refs = _edit_rig(tmp_path, "the user's own words", language)
    out = rig.call("desktop.set_text", approve=False, ref=refs["Title"], text="hello")
    assert out.risk is RiskClass.DANGEROUS and out.asked and phrase in out.action.summary


def test_text_deskpilot_wrote_can_be_replaced_without_a_card(tmp_path: Path) -> None:
    rig, wid, refs = _edit_rig(tmp_path, "")
    assert rig.call("desktop.set_text", ref=refs["Title"], text="first").outcome.ok  # type: ignore[union-attr]
    again = rig.call("desktop.set_text", ref=refs["Title"], text="second")
    assert again.risk is RiskClass.MODIFY and not again.asked
    assert "replace the text in" in again.action.summary
    win = rig.runtime.window_of(wid)
    el = next(e for e in rig.uia.snapshot(win).elements if e.name == "Title")
    rig.uia.change(el.key, value="changed by the person")  # somebody typed there since
    third = rig.call("desktop.set_text", approve=False, ref=refs["Title"], text="third")
    assert third.risk is RiskClass.DANGEROUS and third.asked


# ---- 4: one secret test everywhere ---------------------------------------------------------------


def _el(name: str, role: str = "edit", **kw: Any) -> UiElement:
    return UiElement(**{"key": "k", "role": role, "name": name, "rect": Rect(0, 0, 10, 10), **kw})


@pytest.mark.parametrize(
    "name",
    [
        "Password",
        "Pin",
        "Card CVV",
        "Введите пароль",
        "Код из SMS",
        "API token",
        "Secret answer",
        "OTP",
    ],
)
@pytest.mark.parametrize("role", ["edit", "combobox", "document", "custom", "spinner"])
def test_secret_names_are_secret_in_every_value_role(name: str, role: str) -> None:
    assert is_secret(_el(name, role))


@pytest.mark.parametrize(
    "name", ["Postal code", "Код города", "Shipping address", "Search", "Zip code"]
)
def test_ordinary_labels_stay_ordinary(name: str) -> None:
    assert not is_secret(_el(name)) and not dp._is_secret(_el(name))


def test_policy_and_screen_share_one_function_and_old_cases_hold() -> None:
    assert screen_module.is_secret is is_secret
    assert not is_secret(_el("Password", "button")) and policy_label(_el("Password", "button"))
    assert dp._is_secret(_el("Password", "button"))  # a button called Password stays risky
    assert is_secret(_el("x", password=True)) and is_secret(_el("new_password_field", "edit"))


def test_secret_values_are_blank_in_listings_and_never_typed(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    wid, win = rig.open_app("Login")
    rig.uia.add(
        win, "edit", "API token", actions={"set_text", "focus"}, rect=box(0), value="s3cr3t-value"
    )
    rig.uia.add(win, "edit", "Login", actions={"set_text", "focus"}, rect=box(1), value="alice")
    rig.allow(wid)
    listing = rig.call("desktop.elements", window=wid).data["text"]
    assert "s3cr3t-value" not in listing and "alice" in listing
    token = rig.refs(wid)["API token"]
    denied = rig.call("desktop.set_text", approve=False, ref=token, text="x")
    assert denied.decision.verdict.name == "DENY" and not rig.input.events
    found = rig.call("desktop.elements", window=wid, query="s3cr3t").data
    assert found["total"] == 0  # the value cannot even be searched
    assert digest_of((_el("API token", value="one"),)) == digest_of(
        (_el("API token", value="two"),)
    )


def test_uia_blanks_the_value_of_a_secret_that_has_no_password_flag() -> None:
    secret = RawElement(
        handle=object(),
        runtime_id=(1,),
        control_type=50004,
        name="Card CVV",
        value="123",
        rect=Rect(0, 0, 5, 5),
    )
    assert to_element(secret, "k").value == ""
    plain = RawElement(
        handle=object(),
        runtime_id=(2,),
        control_type=50004,
        name="Nickname",
        value="bob",
        rect=Rect(0, 0, 5, 5),
    )
    assert to_element(plain, "k").value == "bob"


# ---- 5: DeskPilot's own always-on-top window --------------------------------------------------


class TopSource(MockWindowSource):
    """Own windows stay on top of everything, as DeskPilot's island does."""

    def windows(self) -> list[AppWindow]:
        found = super().windows()
        return [w for w in found if w.own] + [w for w in found if not w.own]


def _covered_rig(tmp_path: Path, own: Rect) -> tuple[Rig, dict[str, Any], AppWindow]:
    rig = Rig(tmp_path, source=TopSource())
    wid, win = rig.open_app("Canvas app")
    rig.uia.add(win, "button", "Zoom in", actions={"invoke"}, rect=box(0))
    rig.allow(wid)
    rig.refs(wid)
    shot = rig.call("desktop.look", window=wid).data
    island = rig.src.add("DeskPilot", exe="deskpilot.exe", own=True, front=False, rect=own)
    return rig, shot, island


def test_own_window_over_the_click_point_is_moved_away_and_restored(tmp_path: Path) -> None:
    rig, shot, island = _covered_rig(tmp_path, Rect(100, 100, 500, 200))
    assert rig.runtime.own_covers(box(0).center)
    out = rig.call("desktop.click", shot_id=shot["shot_id"], mark=1)
    assert out.outcome.ok and rig.input.events[-1][0] == "click"  # type: ignore[union-attr]
    moved = rig.src.window(island.hwnd)
    assert moved is not None and not rig.runtime.own_covers(box(0).center)
    assert moved.rect.width == 400 and moved.rect.height == 100  # moved, never resized
    rig.runtime.close()
    restored = rig.src.window(island.hwnd)
    assert restored is not None and restored.rect == island.rect


def test_another_dangerous_button_below_the_own_window_is_not_clicked(tmp_path: Path) -> None:
    rig = Rig(tmp_path, source=TopSource())
    wid, win = rig.open_app("Canvas app")
    rig.uia.add(win, "button", "Delete draft", actions={"invoke"}, rect=box(0))
    wide = replace(box(0), right=box(0).right + 5)  # really on top, seen only once uncovered
    rig.uia.add(win, "button", "Delete account", actions={"invoke"}, rect=wide)
    rig.allow(wid)
    rig.refs(wid)
    shot = rig.call("desktop.look", window=wid).data
    rig.src.add("DeskPilot", exe="deskpilot.exe", own=True, front=False, rect=box(0))
    x, y = box(0).center
    picture = rig.runtime.images.get(shot["shot_id"])
    assert picture is not None
    px = round((x - win.rect.left) * picture.width / win.rect.width)
    py = round((y - win.rect.top) * picture.height / win.rect.height)
    out = rig.call("desktop.click", shot_id=shot["shot_id"], x=px, y=py)
    assert "Delete draft" in out.action.summary
    assert out.outcome is not None and not out.outcome.ok and "target changed" in out.error
    assert not rig.input.events


def test_own_window_that_cannot_move_gives_a_clear_error(tmp_path: Path) -> None:
    rig, shot, _island = _covered_rig(tmp_path, Rect(100, 100, 500, 200))
    rig.src.work_area = Rect(100, 100, 500, 200)  # no room anywhere
    out = rig.call("desktop.click", shot_id=shot["shot_id"], mark=1)
    assert out.outcome is not None and not out.outcome.ok
    assert "DeskPilot's own window covers" in out.error and "desktop.act" in out.error
    assert not rig.input.events


def test_other_programs_windows_are_never_moved(tmp_path: Path) -> None:
    rig, _shot, _island = _covered_rig(tmp_path, Rect(0, 0, 10, 10))
    other = rig.src.add("Other", exe="other.exe", front=False, rect=Rect(100, 100, 500, 200))
    rig.src.move_own_away(Rect(100, 100, 500, 200))
    after = rig.src.window(other.hwnd)
    assert after is not None and after.rect == other.rect
    assert all(call[1] != other.hwnd for call in rig.src.calls if call[0] == "move_own")


def test_plan_move_stays_inside_the_work_area_and_clear_of_the_target() -> None:
    work = Rect(0, 0, 1000, 800)
    spot = plan_move(Rect(100, 100, 300, 160), Rect(90, 90, 200, 130), work)
    assert spot is not None
    moved = Rect(spot[0], spot[1], spot[0] + 200, spot[1] + 60)
    assert not (moved.left < 200 and moved.right > 90 and moved.top < 130 and moved.bottom > 90)
    assert moved.left >= 0 and moved.top >= 0 and moved.right <= 1000 and moved.bottom <= 800
    assert plan_move(Rect(0, 0, 2000, 60), Rect(0, 0, 10, 10), work) is None


# ---- 6: type/key without a reported focus -----------------------------------------------------


def test_type_with_no_focus_asks_and_is_sent_when_nothing_changes(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    wid, win = rig.open_app("Canvas")
    rig.uia.add(win, "text", "Caption", rect=box(0))
    rig.allow(wid)
    rig.refs(wid)
    pending = rig.call("desktop.type", approve=False, text="hi")
    assert pending.asked and pending.risk is RiskClass.DANGEROUS
    done = rig.call("desktop.type", text="hi")
    assert done.outcome.ok and rig.input.typed == "hi"  # type: ignore[union-attr]


class FocusStealer(MockInput):
    """A field takes the focus right after the approval (before the first batch)."""

    def __init__(self) -> None:
        super().__init__()
        self.steal: Any = None

    def _batch(self, still_ok: Any) -> None:
        if self.steal is not None:
            steal, self.steal = self.steal, None
            steal()
        super()._batch(still_ok)


def test_type_stops_when_a_concrete_other_field_gets_the_focus(tmp_path: Path) -> None:
    stealer = FocusStealer()
    rig = Rig(tmp_path, input_layer=stealer)
    wid, win = rig.open_app("Canvas")
    other = rig.uia.add(win, "edit", "Other box", actions={"focus"}, rect=box(1))
    rig.allow(wid)
    rig.refs(wid)
    stealer.steal = lambda: rig.uia.change(other.key, focused=True)
    out = rig.call("desktop.type", text="hi")
    assert out.outcome is not None and not out.outcome.ok
    assert "nothing was sent" in out.error and not rig.input.events


def test_a_window_level_focus_does_not_stop_the_input(tmp_path: Path) -> None:
    stealer = FocusStealer()
    rig = Rig(tmp_path, input_layer=stealer)
    wid, win = rig.open_app("Canvas")
    rig.uia.add(win, "text", "Caption", rect=box(0))
    pane = rig.uia.add(win, "pane", "Client", rect=win.rect)
    rig.allow(wid)
    rig.refs(wid)
    stealer.steal = lambda: rig.uia.change(pane.key, focused=True)
    assert rig.call("desktop.key", chord="tab").outcome.ok  # type: ignore[union-attr]
    assert rig.input.events[-1] == ("key", "tab")


# ---- 7: no_visible_change digest and views ----------------------------------------------------


def test_digest_ignores_keys_and_changes_with_content() -> None:
    a = (_el("Name", value="x", key="m1"),)
    b = (_el("Name", value="x", key="m77"),)
    assert digest_of(a) == digest_of(b)
    assert digest_of(a) != digest_of((_el("Name", value="y"),))
    assert digest_of(a) != digest_of((replace(a[0], checked=True),))


def test_listing_carries_digest_and_a_view_per_query_and_offset(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    wid, win = rig.open_app("List")
    for i in range(5):
        rig.uia.add(win, "listitem", f"Item {i}", actions={"select"}, rect=box(i))
    rig.allow(wid)
    full = ElementsResult(**rig.call("desktop.elements", window=wid).data)
    again = ElementsResult(**rig.call("desktop.elements", window=wid).data)
    other = ElementsResult(**rig.call("desktop.elements", window=wid, query="Item 1").data)
    paged = ElementsResult(**rig.call("desktop.elements", window=wid, offset=2).data)
    assert full.digest and full.digest == again.digest == other.digest
    assert len({full.view, other.view, paged.view}) == 3 and full.view == again.view


# ---- 8 and 9: the send card shows the entered text; the approval is bound to it ---------------


def _chat(tmp_path: Path, language: str = "en") -> tuple[Rig, str, dict[str, str]]:
    rig = Rig(tmp_path, language=language)
    wid, win = rig.open_app("Chat")
    rig.uia.add(win, "edit", "Message", actions={"set_text", "focus"}, rect=box(0))
    rig.uia.add(win, "button", "Send", actions={"invoke"}, rect=box(1))
    rig.allow(wid)
    return rig, wid, rig.refs(wid)


def test_send_card_shows_the_text_deskpilot_entered(tmp_path: Path) -> None:
    rig, _wid, refs = _chat(tmp_path)
    assert rig.call("desktop.set_text", ref=refs["Message"], text='Hello "team"').outcome.ok  # type: ignore[union-attr]
    card = rig.call("desktop.act", approve=False, ref=refs["Send"], action="invoke")
    assert card.risk is RiskClass.DANGEROUS and card.asked
    assert "Text entered by DeskPilot: \"Hello 'team'\"" in card.action.summary


def test_send_card_in_russian_is_bounded_and_keeps_the_last_two(tmp_path: Path) -> None:
    rig, _wid, refs = _chat(tmp_path, "ru")
    for text in ("a" * 500, "второе"):
        rig.call("desktop.set_text", ref=refs["Message"], text=text)
    card = rig.call("desktop.act", approve=False, ref=refs["Send"], action="invoke")
    assert "Текст, введённый DeskPilot: «" in card.action.summary
    assert "«второе»" in card.action.summary and len(card.action.summary) < 800


def test_a_secret_field_text_never_reaches_the_card(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    wid, win = rig.open_app("Chat")
    rig.uia.add(win, "edit", "Message", actions={"set_text", "focus"}, rect=box(0), focused=True)
    rig.uia.add(win, "button", "Send", actions={"invoke"}, rect=box(1))
    rig.allow(wid)
    refs = rig.refs(wid)
    rig.runtime.note_entered(wid, ("edit", "API token", "", ""), "hunter2", "hunter2")
    state = rig.runtime.state(wid)
    assert state.recent  # even a stale record is only text of fields DeskPilot wrote itself
    state.recent.clear()
    card = rig.call("desktop.act", approve=False, ref=refs["Send"], action="invoke")
    assert "hunter2" not in card.action.summary


def test_text_changing_after_the_card_is_refused(tmp_path: Path) -> None:
    rig, _wid, refs = _chat(tmp_path)
    rig.call("desktop.set_text", ref=refs["Message"], text="one")
    deps = rig.deps
    action = deps.registry.build_action(
        deps.run_id, "desktop.act", {"ref": refs["Send"], "action": "invoke"}
    )
    request = deps.gate.request_approval(action, deps.gate.evaluate(action))
    deps.approvals.resolve_text(request.approval_id, True)
    permit = deps.gate.authorize(action, approval_id=request.approval_id)
    rig.call("desktop.set_text", ref=refs["Message"], text="two")  # the text changed meanwhile
    outcome = deps.registry.dispatch(action, permit, deps.ctx)
    assert not outcome.ok and "changed after it was approved" in outcome.error.message  # type: ignore[union-attr]


def test_dangerous_approval_is_bound_to_the_window_title(tmp_path: Path) -> None:
    rig, wid, refs = _chat(tmp_path)
    deps = rig.deps

    def approved() -> Any:
        action = deps.registry.build_action(
            deps.run_id, "desktop.act", {"ref": refs["Send"], "action": "invoke"}
        )
        request = deps.gate.request_approval(action, deps.gate.evaluate(action))
        deps.approvals.resolve_text(request.approval_id, True)
        return action, deps.gate.authorize(action, approval_id=request.approval_id)

    action, permit = approved()
    win = rig.runtime.window_of(wid)
    rig.src.update(win.hwnd, title="Chat - other conversation")
    outcome = deps.registry.dispatch(action, permit, deps.ctx)
    assert not outcome.ok and "changed after it was approved" in outcome.error.message  # type: ignore[union-attr]
    rig.src.update(win.hwnd, title="Chat")
    action, permit = approved()  # a new proposal replaces the old record
    assert deps.registry.dispatch(action, permit, deps.ctx).ok


def test_recall_removes_the_record_and_a_new_proposal_replaces_it() -> None:
    rt = DesktopRuntime(mode="mock")
    rt.remember("k", RiskClass.MODIFY, ("a",))
    rt.remember("k", RiskClass.MODIFY, ("b",))
    assert rt.recall("k") == (RiskClass.MODIFY, ("b",))
    with pytest.raises(ToolError, match="not prepared"):
        rt.recall("k")


# ---- 10: permission once per program ------------------------------------------------------------


def test_second_use_of_an_allowed_program_is_not_a_card(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    wid, _win = rig.open_app("Notes")
    first = rig.call("desktop.use", window=wid, approve=False)
    assert first.asked and "until the task ends" in first.action.summary
    assert "program" in first.action.summary
    rig.allow(wid)
    with pytest.raises(ToolError, match="already allowed.*desktop.elements"):
        rig.call("desktop.use", approve=False, window=wid)
    second = rig.src.add("Notes - second", exe="myapp.exe")  # another window of the same program
    wid2 = rig.window(second.title)
    rig.uia.add(second, "button", "Bold", actions={"invoke"}, rect=box(0))
    assert not rig.call("desktop.elements", window=wid2).asked


# ---- 11: listings are not stubbed after actions -------------------------------------------------


def _listing(obs: str, window: str) -> ToolMessage:
    head = f"[observation_id={obs} tool=desktop.elements] OK\n"
    body = f"{window} «Settings» (myapp.exe): 3 elements"
    return ToolMessage(content=head + body, tool_call_id=obs)


def _outcome(tool: str, **data: Any) -> ToolOutcome:
    return ToolOutcome(tool=tool, ok=True, data=data, risk_class=RiskClass.MODIFY)


def test_a_listing_survives_actions_and_dies_only_by_a_newer_listing_of_that_window() -> None:
    messages = [_listing("obs_1", "w1"), _listing("obs_2", "w2")]
    for name in ("act", "set_text", "scroll", "click", "type", "key"):
        kept = supersede_listings(list(messages), _outcome(f"desktop.{name}", window="w1"))
        assert kept == messages
    newer = supersede_listings(list(messages), _outcome("desktop.elements", window="w1"))
    assert newer[0] != messages[0] and newer[1] == messages[1]


# ---- 12: pictures and secrets ------------------------------------------------------------------


class AppearingSecret(MockScreen):
    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.hook: Any = None

    def capture(self, win: AppWindow, marks: Any = ()) -> Any:
        shot = super().capture(win, marks)
        if self.hook is not None:
            self.hook()
        return shot


def test_a_secret_that_appears_during_the_capture_discards_the_picture(tmp_path: Path) -> None:
    store = ImageStore()
    screen = AppearingSecret(store=store)
    rig = Rig(tmp_path, screen=screen)
    wid, win = rig.open_app("Canvas")
    rig.uia.add(win, "button", "Zoom in", actions={"invoke"}, rect=box(0))
    rig.allow(wid)
    rig.refs(wid)
    screen.hook = lambda: rig.uia.add(win, "edit", "Password", password=True, rect=box(3))
    out = rig.call("desktop.look", window=wid)
    assert out.outcome is not None and not out.outcome.ok
    assert out.outcome.error.kind == "transient"  # type: ignore[union-attr]
    assert not store._shots
    screen.hook = None
    assert rig.call("desktop.look", window=wid).outcome.ok  # type: ignore[union-attr]


@pytest.mark.parametrize("language", ["en", "ru"])
def test_consent_card_warns_when_the_window_has_few_elements(tmp_path: Path, language: str) -> None:
    rig = Rig(tmp_path, language=language)
    wid, win = rig.open_app("Canvas")
    rig.uia.add(win, "button", "Zoom in", actions={"invoke"}, rect=box(0))
    rig.allow(wid)
    rig.refs(wid)
    card = rig.call("desktop.look", window=wid, approve=False)
    assert "cannot be detected" in card.action.summary or "нельзя обнаружить" in card.action.summary


def test_consent_card_has_no_warning_when_elements_are_plenty(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    wid, win = rig.open_app("Rich")
    for i in range(6):
        rig.uia.add(win, "button", f"Tool {i}", actions={"invoke"}, rect=box(i))
    rig.allow(wid)
    rig.refs(wid)
    card = rig.call(
        "desktop.look",
        window=wid,
        approve=False,
        why_not_elements="the toolbar is a drawing canvas",
    )
    assert card.asked and "cannot be detected" not in card.action.summary


# ---- 13: takeover is checked before the window is raised ---------------------------------------


@pytest.mark.parametrize(
    "tool",
    [
        "desktop.look",
        "desktop.use",
        "desktop.click",
        "desktop.type",
        "desktop.key",
        "desktop.scroll",
    ],
)
def test_takeover_is_seen_before_the_window_is_activated(tmp_path: Path, tool: str) -> None:
    rig, wid = takeover_rig(tmp_path, "Stop")
    shot = rig.call("desktop.look", window=wid).data["shot_id"]
    rig.src.add("Other", exe="other2.exe", front=False)
    args = {
        "desktop.look": {"window": wid},
        "desktop.use": {"window": rig.window("Other")},
        "desktop.click": {"shot_id": shot, "mark": 1},
        "desktop.type": {"text": "x"},
        "desktop.key": {"chord": "tab"},
        "desktop.scroll": {"window": wid, "direction": "down"},
    }[tool]
    rig.input.simulate_takeover()
    activations = [c for c in rig.src.calls if c[0] == "activate"]
    out = rig.call(tool, **args)
    assert out.outcome is not None and not out.outcome.ok
    assert [c for c in rig.src.calls if c[0] == "activate"] == activations
    assert not rig.input.events


def test_no_consent_card_when_pictures_are_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = Rig(tmp_path)
    wid, win = rig.open_app("Canvas")
    rig.uia.add(win, "button", "Zoom in", actions={"invoke"}, rect=box(0))
    rig.allow(wid)
    rig.refs(wid)
    rig.runtime._screen = None

    def no_pillow(_self: Any) -> Any:
        raise ImportError("no PIL", name="PIL")

    monkeypatch.setattr("deskpilot.adapters.desktop_runtime.LazyImages.store", no_pillow)
    with pytest.raises(ToolError, match="Pillow"):
        rig.call("desktop.look", approve=False, window=wid)


# ---- 14: layer errors become typed tool errors -----------------------------------------------


def test_windows_layer_errors_are_typed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(tmp_path)

    def boom() -> Any:
        raise DesktopError("unsupported", "the window list is not available")

    monkeypatch.setattr(rig.src, "windows", boom)
    out = rig.call("desktop.windows")
    assert out.outcome is not None and out.outcome.error.kind == "unsupported"  # type: ignore[union-attr]
    assert "window list" in out.error


def test_errors_of_the_input_hook_and_of_before_are_typed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = Rig(tmp_path)
    wid, win = rig.open_app("Settings")
    rig.uia.add(win, "checkbox", "Dark mode", actions={"toggle"}, rect=box(0), checked=False)
    rig.allow(wid)
    refs = rig.refs(wid)

    def hook_gone() -> bool:
        raise DesktopError("unsupported", "the input hook is gone")

    monkeypatch.setattr(rig.input, "user_active", hook_gone)
    out = rig.call("desktop.act", ref=refs["Dark mode"], action="toggle")
    assert out.outcome is not None and "input hook is gone" in out.error
    monkeypatch.undo()

    def busy() -> Any:
        raise DesktopError("transient", "the window list is busy")

    monkeypatch.setattr(
        rig.runtime, "check_takeover", lambda: monkeypatch.setattr(rig.src, "windows", busy)
    )
    out = rig.call("desktop.act", ref=refs["Dark mode"], action="toggle")
    assert out.outcome is not None and not out.outcome.ok and "window list is busy" in out.error


# ---- 15: pictures die after a partly sent action ----------------------------------------------


@pytest.mark.parametrize(("fail_after", "dropped"), [(1, True), (0, False)])
def test_a_cut_short_double_click_drops_the_picture_only_if_something_was_sent(
    tmp_path: Path, fail_after: int, dropped: bool
) -> None:
    rig = Rig(tmp_path)
    wid, win = rig.open_app("Canvas")
    rig.uia.add(win, "button", "Zoom in", actions={"invoke"}, rect=box(0))
    rig.allow(wid)
    rig.refs(wid)
    shot = rig.call("desktop.look", window=wid).data["shot_id"]
    rig.input.fail_after = fail_after
    out = rig.call("desktop.click", shot_id=shot, mark=1, kind="double")
    assert out.outcome is not None and not out.outcome.ok
    assert rig.runtime._shots[shot].live is (not dropped)


# ---- 16: Pillow and the image store are loaded by the first desktop.look only -----------------


def test_images_object_works_for_the_graph_and_is_cleared_at_the_end(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    wid, win = rig.open_app("Canvas")
    rig.uia.add(win, "button", "Zoom in", actions={"invoke"}, rect=box(0))
    rig.allow(wid)
    rig.refs(wid)
    shot = rig.call("desktop.look", window=wid).data["shot_id"]
    assert rig.deps.images.get(shot) is not None  # the graph reads pictures through deps.images
    rig.runtime.close()
    assert rig.deps.images.get(shot) is None


@pytest.mark.skipif(sys.platform != "win32", reason="subprocess on Windows")
def test_importing_the_runtime_does_not_import_pillow() -> None:
    code = (
        "import sys\n"
        "import deskpilot.agent.deps as d\n"
        "rt = d.DesktopRuntime(mode='mock')\n"
        "assert rt.images.get('x') is None\n"
        "assert 'PIL' not in sys.modules and 'deskpilot.desktop.screen' not in sys.modules\n"
        "print('ok')\n"
    )
    src = Path(__file__).resolve().parents[1] / "src"
    env = {**os.environ, "PYTHONPATH": str(src)}
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60
    )
    assert done.returncode == 0 and "ok" in done.stdout, done.stderr[-600:]
