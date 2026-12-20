import pytest
from test_policy_gate_reversible import _gate

from deskpilot.policy import ActionRequest, ProvenanceFlag, ReasonCode, RiskClass, Verdict


def action(**changes):
    data = dict(
        run_id="run",
        tool="app.launch",
        risk_class=RiskClass.MODIFY,
        args={"name": "notepad"},
        summary="launch",
    )
    data.update(changes)
    return ActionRequest(**data)


def test_trusted_launch_and_recheck(tmp_path):
    gate, _ = _gate(tmp_path, {"app.launch": RiskClass.MODIFY})
    gate._trusted_launch = lambda _: True
    assert gate.evaluate(action()).reason is ReasonCode.TRUSTED_APP_LAUNCH
    gate._trusted_launch = lambda _: False
    assert gate.evaluate(action()).verdict is Verdict.NEEDS_APPROVAL


@pytest.mark.parametrize(
    "changes",
    [
        {"provenance": {ProvenanceFlag.FAST_PATH}},
        {"provenance": {ProvenanceFlag.CACHE_REPLAY}},
        {"args": {"name": "notepad", "extra": 1}},
        {"args": {}},
        {"risk_class": RiskClass.DANGEROUS},
    ],
)
def test_untrusted_shapes_never_use_launch_exception(tmp_path, changes):
    gate, _ = _gate(tmp_path, {"app.launch": RiskClass.MODIFY})
    gate._trusted_launch = lambda _: True
    assert gate.evaluate(action(**changes)).reason is not ReasonCode.TRUSTED_APP_LAUNCH


def test_risky_and_callback_failure_fall_back(tmp_path):
    gate, _ = _gate(tmp_path, {"app.launch": RiskClass.MODIFY})

    def broken(_):
        raise RuntimeError("failure")

    gate._trusted_launch = broken
    assert gate.evaluate(action()).verdict is Verdict.NEEDS_APPROVAL
    gate._trusted_launch = lambda _: True
    gate.mark_risky("flag")
    assert gate.evaluate(action()).verdict is Verdict.NEEDS_APPROVAL
