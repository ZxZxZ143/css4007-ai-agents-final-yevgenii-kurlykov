import pytest
from test_desktop_flows import FINISH, Stage, start
from test_desktop_tools import APP, box

from deskpilot.policy.approvals import ApprovalStore


@pytest.mark.parametrize("allow", [True, False])
def test_click_only_picture_requires_fresh_approval(tmp_path, monkeypatch, allow):
    original = ApprovalStore.request

    def select(self, action, *args, **kwargs):
        req = original(self, action, *args, **kwargs)
        if action.tool == "desktop.use":
            assert self.select_click_only(req.approval_id)
        return req

    monkeypatch.setattr(ApprovalStore, "request", select)
    stage = Stage(tmp_path)
    win = stage.src.add("Editor", exe=APP)
    stage.uia.add(win, "button", "Item", actions={"invoke"}, rect=box(0))
    sibling = stage.src.add("Sibling", exe=APP)
    steps = [
        *start(stage),
        stage.call("desktop.look", window="w1"),
        stage.call(
            "desktop.look",
            window="w1",
            region={"left": 250, "top": 250, "right": 750, "bottom": 750},
        ),
        FINISH,
    ]
    if allow:
        steps.insert(-1, stage.do("desktop.click", shot_id=stage.shot, x=5, y=5))
    flow = stage.run(steps, approver=lambda req: req.tool == "desktop.use" or allow)
    assert len(flow.cards) == 3
    assert all("one picture" in card for card in flow.cards[1:])
    looks = [
        str(m.content)
        for m in flow.model.received[-1]
        if getattr(m, "tool_call_id", "") == "call_desktop__look"
    ]
    assert len(looks) >= 1
    assert all((" OK" in m) == allow for m in looks)
    assert not flow.runtime.session.captures(win)
    assert not flow.runtime.session.captures(sibling)
    if allow:
        messages = flow.model.received[-1]
        click = next(
            str(m.content)
            for m in messages
            if getattr(m, "tool_call_id", "") == "call_desktop__click"
        )
        assert "Invalid call:" in click
    assert not stage.input.events
