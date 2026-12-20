import pytest
from test_policy_gate_reversible import _gate

from deskpilot.policy import ActionRequest, ProvenanceFlag, RiskClass, Verdict


def action(args, flags=frozenset()):
    return ActionRequest(
        run_id="run",
        tool="window.action",
        risk_class=RiskClass.MODIFY,
        args=args,
        summary="window",
        provenance=flags,
    )


@pytest.mark.parametrize(
    "args",
    [
        {"action": "minimize", "app": "chatgpt.exe"},
        {"action": "minimize"},
        {"action": "minimize_all"},
        {"action": "show_desktop"},
    ],
)
@pytest.mark.parametrize(
    "flags",
    [
        frozenset(),
        frozenset({ProvenanceFlag.CACHE_REPLAY}),
        frozenset({ProvenanceFlag.UNTRUSTED_CONTENT}),
    ],
)
def test_indirect_minimization_requires_approval_even_when_disabled(tmp_path, args, flags):
    gate, _ = _gate(tmp_path, {"window.action": RiskClass.MODIFY}, modify="none")
    assert gate.evaluate(action(args, flags)).verdict is Verdict.NEEDS_APPROVAL


def test_validated_direct_minimize_still_allowed(tmp_path):
    gate, _ = _gate(tmp_path, {"window.action": RiskClass.MODIFY}, modify="none")
    assert (
        gate.evaluate(
            action({"action": "minimize", "app": "notepad"}, {ProvenanceFlag.FAST_PATH})
        ).verdict
        is Verdict.ALLOW
    )
    assert (
        gate.evaluate(action({"action": "minimize"}, {ProvenanceFlag.FAST_PATH})).verdict
        is Verdict.ALLOW
    )
    assert (
        gate.evaluate(action({"action": "minimize_all"}, {ProvenanceFlag.FAST_PATH})).verdict
        is Verdict.NEEDS_APPROVAL
    )
