import pytest

from deskpilot.policy.approvals import ApprovalStore
from deskpilot.policy.types import ActionRequest, ApprovalChannel, RiskClass


def test_upgrade_cannot_select_click_only_and_is_bound():
    store = ApprovalStore()
    action = ActionRequest(
        run_id="r",
        tool="desktop.use",
        risk_class=RiskClass.MODIFY,
        args={"window": "w1", "upgrade": True},
    )
    req = store.request(action, ApprovalChannel.TEXT)
    assert not req.click_only_offer
    assert not store.select_click_only(req.approval_id)
    other = ActionRequest(
        run_id="r",
        tool="desktop.use",
        risk_class=RiskClass.MODIFY,
        args={"window": "w1", "upgrade": False},
    )
    assert not store.consume(req.approval_id, other)


@pytest.mark.parametrize("approve_upgrade", [True, False])
def test_upgrade_requires_fresh_approval(tmp_path, monkeypatch, approve_upgrade):
    from test_desktop_flows import FINISH, Stage, start
    from test_desktop_tools import APP

    original = ApprovalStore.request

    def select_initial(self, action, *args, **kwargs):
        req = original(self, action, *args, **kwargs)
        if action.tool == "desktop.use" and not action.args.get("upgrade"):
            assert self.select_click_only(req.approval_id)
        return req

    monkeypatch.setattr(ApprovalStore, "request", select_initial)
    stage = Stage(tmp_path)
    win = stage.src.add("Editor", exe=APP)
    states = []
    steps = [
        *start(stage),
        stage.call("desktop.use", window="w1"),
        stage.call("desktop.use", window="w1", upgrade=True),
        lambda _: states.append(stage.runtime.session.controls(win)) or FINISH,
    ]
    flow = stage.run(
        steps, approver=lambda req: approve_upgrade if req.summary.startswith("Upgrade") else True
    )
    assert len(flow.cards) == 2
    assert states == [approve_upgrade]
