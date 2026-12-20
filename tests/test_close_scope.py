from pathlib import Path

import pytest

from deskpilot.policy import (
    ActionGate,
    ActionRequest,
    ApprovalChannel,
    ApprovalStore,
    BudgetTracker,
    GrantOffer,
    GrantStore,
    PathPolicy,
    RiskClass,
    Verdict,
)
from deskpilot.policy.gate import PolicyDenied
from deskpilot.settings import Settings


@pytest.mark.parametrize(
    "mode,channel",
    [
        ("none", ApprovalChannel.TEXT),
        ("auto", ApprovalChannel.TEXT),
        ("voice", ApprovalChannel.VOICE),
    ],
)
def test_singular_close_requires_action_bound_approval_with_grant(tmp_path: Path, mode, channel):
    settings = Settings(allowed_roots=(tmp_path,), approvals={"modify": mode})
    paths = PathPolicy([tmp_path], settings_dir=tmp_path / "settings")
    grants = GrantStore(tmp_path / "settings" / "grants.json", paths)
    grants.add(GrantOffer(tool="app.close", app="notepad"), "button")
    approvals = ApprovalStore()
    gate = ActionGate(
        settings,
        tool_risks={"app.close": RiskClass.MODIFY},
        paths=paths,
        budgets=BudgetTracker(settings.budgets),
        approvals=approvals,
        grants=grants,
    )
    action = ActionRequest(
        run_id="run",
        tool="app.close",
        risk_class=RiskClass.MODIFY,
        args={"app": "notepad", "single_window": True},
    )
    decision = gate.evaluate(action)
    assert decision.verdict is Verdict.NEEDS_APPROVAL
    assert decision.approval_channel is channel
    with pytest.raises(PolicyDenied):
        gate.authorize(action)
    regular = action.model_copy(update={"args": {"app": "notepad"}})
    assert gate.evaluate(regular).verdict is Verdict.ALLOW
