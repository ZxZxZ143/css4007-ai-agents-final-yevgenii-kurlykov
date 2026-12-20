from dataclasses import replace

import pytest

from deskpilot.desktop.policy import is_paint_tool_toggle
from deskpilot.desktop.types import AppWindow, Rect, UiElement

R = Rect(0, 0, 100, 100)
PACKAGE = (
    r"C:\Program Files\WindowsApps\Microsoft.Paint_11.2609.441.0_x64__8wekyb3d8bbwe"
    r"\PaintApp\mspaint.exe"
)
WIN = AppWindow(
    1,
    1,
    "mspaint.exe",
    PACKAGE,
    "Paint",
    "\u0411\u0435\u0437 \u0438\u043c\u0435\u043d\u0438 - Paint",
    R,
)
EL = UiElement(
    "e",
    "button",
    "Eraser",
    R,
    automation_id="EraserTool",
    checked=False,
    actions=frozenset({"toggle"}),
)


@pytest.mark.parametrize(
    ("name", "ident"),
    [
        ("Eraser", "EraserTool"),
        ("\u041b\u0430\u0441\u0442\u0438\u043a", "EraserTool"),
        ("Pencil", "PencilTool"),
        ("\u041a\u0430\u0440\u0430\u043d\u0434\u0430\u0448", "PencilTool"),
    ],
)
def test_tool(name, ident, monkeypatch):
    monkeypatch.setenv("SYSTEMDRIVE", "C:")
    assert is_paint_tool_toggle(replace(EL, name=name, automation_id=ident), "toggle", WIN)


@pytest.mark.parametrize(
    "element",
    [
        replace(EL, role="checkbox"),
        replace(EL, checked=True),
        replace(EL, checked=None),
        replace(EL, name="Erase all"),
        replace(EL, automation_id="PencilTool"),
        replace(EL, enabled=False),
        replace(EL, offscreen=True),
        replace(EL, password=True),
        replace(EL, actions=frozenset()),
        replace(EL, parent_name="Delete account"),
        replace(EL, value="Delete files"),
    ],
)
def test_reject_element(element, monkeypatch):
    monkeypatch.setenv("SYSTEMDRIVE", "C:")
    assert not is_paint_tool_toggle(element, "toggle", WIN)


def test_reject_spoofs(monkeypatch):
    monkeypatch.setenv("SYSTEMDRIVE", "C:")
    assert not is_paint_tool_toggle(EL, "invoke", WIN)
    for win in (
        replace(WIN, exe="other.exe"),
        replace(WIN, elevated=True),
        replace(WIN, class_name="#32770"),
        replace(WIN, image=r"C:\Temp\mspaint.exe"),
        replace(WIN, image=PACKAGE.replace("8wekyb3d8bbwe", "attacker")),
        replace(WIN, image=PACKAGE.replace("Program Files", "Users")),
        replace(WIN, title="Delete files"),
    ):
        assert not is_paint_tool_toggle(EL, "toggle", win)


@pytest.mark.parametrize("limited", [True, False])
@pytest.mark.parametrize(("name", "ident"), [("Eraser", "EraserTool"), ("Pencil", "PencilTool")])
def test_limited_toggle_through_gate(tmp_path, monkeypatch, name, ident, limited):
    from test_desktop_flows import FINISH, Stage, start
    from test_desktop_tools import box

    from deskpilot.policy.approvals import ApprovalStore

    monkeypatch.setenv("SYSTEMDRIVE", "C:")
    from deskpilot.policy.gate import ActionGate
    from deskpilot.policy.types import ProvenanceFlag

    seen = []
    evaluate = ActionGate.evaluate

    def record_evaluate(self, action, *args, **kwargs):
        if action.tool == "desktop.act":
            seen.append(action.provenance)
        return evaluate(self, action, *args, **kwargs)

    monkeypatch.setattr(ActionGate, "evaluate", record_evaluate)
    original = ApprovalStore.request

    def select(self, action, *args, **kwargs):
        req = original(self, action, *args, **kwargs)
        if action.tool == "desktop.use" and limited:
            assert self.select_click_only(req.approval_id)
        return req

    monkeypatch.setattr(ApprovalStore, "request", select)
    stage = Stage(tmp_path)
    win = stage.src.add(WIN.title, exe="mspaint.exe")
    win = stage.src.update(win.hwnd, image=PACKAGE)
    element = stage.uia.add(
        win,
        "button",
        name,
        automation_id=ident,
        actions={"toggle"},
        rect=box(0),
        checked=False,
        parent_name="\u0418\u043d\u0441\u0442\u0440\u0443\u043c\u0435\u043d\u0442\u044b",
    )
    flow = stage.run(
        [
            *start(stage),
            stage.do("desktop.act", ref=lambda: stage.ref(name), action="toggle"),
            FINISH,
        ],
        approver=lambda req: req.tool == "desktop.use",
        goal=f"Select {name} in Paint",
    )
    state = next(e for e in stage.uia.snapshot(win).elements if e.key == element.key)
    assert state.checked is True
    actions = [step for step in flow.result.steps if step.tool == "desktop.act"]
    assert len(actions) == 1 and actions[0].ok and actions[0].verified
    assert len(flow.cards) == 1
    assert seen and ProvenanceFlag.UNTRUSTED_CONTENT in seen[0]


def test_permission_trace_for_upgrade(tmp_path, monkeypatch):
    import json

    from test_desktop_flows import FINISH, Stage, start
    from test_desktop_tools import APP

    from deskpilot.policy.approvals import ApprovalStore

    original = ApprovalStore.request

    def select(self, action, *args, **kwargs):
        req = original(self, action, *args, **kwargs)
        if action.tool == "desktop.use" and not action.args.get("upgrade"):
            assert self.select_click_only(req.approval_id)
        return req

    monkeypatch.setattr(ApprovalStore, "request", select)
    stage = Stage(tmp_path)
    stage.src.add("Editor", exe=APP)
    flow = stage.run([*start(stage), stage.call("desktop.use", window="w1", upgrade=True), FINISH])
    events = [
        json.loads(line)
        for line in (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    permissions = [
        e["payload"].get("permission")
        for e in events
        if e["kind"] == "tool_result"
        and e["payload"].get("tool") == "desktop.use"
        and e["payload"].get("ok")
    ]
    assert permissions == ["click_only_window", "full_program"]
    assert len(flow.cards) == 2
