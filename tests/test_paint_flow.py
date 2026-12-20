import pytest
from test_desktop_flows import FINISH, Stage, start
from test_desktop_tools import APP, box

from deskpilot.policy.approvals import ApprovalStore


@pytest.mark.parametrize("allow_upgrade", [True, False])
def test_picture_then_upgrade_preserves_scope(tmp_path, monkeypatch, allow_upgrade):
    original = ApprovalStore.request
    requests = []

    def request(self, action, *args, **kwargs):
        req = original(self, action, *args, **kwargs)
        requests.append((action.tool, action.args.get("upgrade", False)))
        if action.tool == "desktop.use" and not action.args.get("upgrade"):
            assert self.select_click_only(req.approval_id)
        return req

    monkeypatch.setattr(ApprovalStore, "request", request)
    stage = Stage(tmp_path)
    win = stage.src.add("Editor", exe=APP)
    stage.uia.add(win, "edit", "Text", actions={"set_text"}, rect=box(0))
    states = []

    def observe_then(name, **args):
        def step(_messages):
            states.append(
                (
                    stage.runtime.session.clicks(win),
                    stage.runtime.session.controls(win),
                    stage.runtime.session.captures(win),
                )
            )
            return stage.do(name, **args)(_messages)

        return step

    steps = [
        *start(stage),
        stage.call("desktop.look", window="w1"),
        observe_then("desktop.set_text", ref=lambda: stage.ref("Text"), text="before"),
        stage.call("desktop.use", window="w1", upgrade=True),
        lambda _: (
            states.append(
                (
                    stage.runtime.session.clicks(win),
                    stage.runtime.session.controls(win),
                    stage.runtime.session.captures(win),
                )
            )
            or stage.do("desktop.set_text", ref=lambda: stage.ref("Text"), text="after")(_)
        ),
        FINISH,
    ]
    flow = stage.run(
        steps,
        approver=lambda req: (
            allow_upgrade if req.tool == "desktop.use" and not req.click_only_offer else True
        ),
    )
    assert states[0] == (True, False, False)
    assert states[1][1:] == (allow_upgrade, False)
    assert states[1][0] or allow_upgrade
    assert requests.count(("desktop.use", True)) == 1
    assert len(flow.cards) == 3
    assert "one picture" in flow.cards[1]
    looks = [
        str(m.content)
        for m in flow.model.received[-1]
        if getattr(m, "tool_call_id", "") == "call_desktop__look"
    ]
    assert len(looks) == 1 and " OK" in looks[0]
    messages = [
        str(m.content)
        for m in flow.model.received[-1]
        if getattr(m, "tool_call_id", "") == "call_desktop__set_text"
    ]
    assert len(messages) == 2
    assert "Invalid call:" in messages[0]
    assert ("Invalid call:" not in messages[1]) == allow_upgrade
    element = stage.uia.snapshot(win).elements[0]
    assert element.value == ("after" if allow_upgrade else "")
    assert not flow.runtime.has_permission
