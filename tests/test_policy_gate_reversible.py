"""LV-04a: fixed set of reversible device/window tools runs without approval."""

import sys
from pathlib import Path

import pytest

from deskpilot import limits
from deskpilot.policy import (
    ActionGate,
    ActionRequest,
    ApprovalStore,
    BudgetTracker,
    PathPolicy,
    ProvenanceFlag,
    ReasonCode,
    RiskClass,
    Verdict,
)
from deskpilot.settings import Budgets, Settings
from deskpilot.trace import TraceRecorder, read_trace

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")

R = RiskClass
FLAGS = [
    frozenset(),
    frozenset({ProvenanceFlag.UNTRUSTED_CONTENT}),
    frozenset({ProvenanceFlag.RISKY_REQUEST}),
]


def _gate(
    tmp: Path, tools: dict[str, RiskClass], tool_calls: int = 100, modify: str = "text"
) -> tuple[ActionGate, Path]:
    root = tmp / "docs"
    root.mkdir(exist_ok=True)
    settings = Settings(
        allowed_roots=(root,),
        approvals={"modify": modify},
        budgets=Budgets(tool_calls=tool_calls),
    )
    trace_path = tmp / "trace.jsonl"
    gate = ActionGate(
        settings,
        tool_risks=tools,
        paths=PathPolicy([root], settings_dir=tmp / "settings"),
        budgets=BudgetTracker(settings.budgets),
        approvals=ApprovalStore(),
        trace=TraceRecorder(trace_path),
    )
    return gate, trace_path


def _act(
    tool: str,
    risk: RiskClass = R.MODIFY,
    flags: frozenset[ProvenanceFlag] = frozenset(),
    paths: tuple[str, ...] = (),
) -> ActionRequest:
    return ActionRequest(
        run_id="run1",
        tool=tool,
        risk_class=risk,
        args={},
        summary="s",
        provenance=flags,
        paths=paths,
    )


@pytest.mark.parametrize("tool", sorted(limits.REVERSIBLE_SETTING_TOOLS))
@pytest.mark.parametrize("flags", FLAGS)
def test_allowed_without_approval(tmp_path: Path, tool: str, flags: frozenset) -> None:
    gate, _ = _gate(tmp_path, {tool: R.MODIFY})
    decision = gate.evaluate(_act(tool, flags=flags))
    assert decision.verdict is Verdict.ALLOW
    assert decision.reason is ReasonCode.REVERSIBLE_SETTING_ALLOWED
    gate.authorize(_act(tool, flags=flags))


def test_trace_records_reason(tmp_path: Path) -> None:
    gate, trace_path = _gate(tmp_path, {"device.volume": R.MODIFY})
    gate.evaluate(_act("device.volume"))
    reasons = [e.payload.get("reason") for e in read_trace(trace_path)]
    assert "reversible_setting_allowed" in reasons


def test_fast_path_keeps_approval(tmp_path: Path) -> None:
    gate, _ = _gate(tmp_path, {"device.volume": R.MODIFY}, modify="none")
    fast = frozenset({ProvenanceFlag.FAST_PATH})
    assert gate.evaluate(_act("device.volume", flags=fast)).verdict is Verdict.NEEDS_APPROVAL


def test_tools_outside_set_need_approval(tmp_path: Path) -> None:
    gate, _ = _gate(tmp_path, {"device.lock": R.MODIFY, "device.radio_off": R.MODIFY})
    for tool in ("device.lock", "device.radio_off"):
        assert gate.evaluate(_act(tool)).verdict is Verdict.NEEDS_APPROVAL


@pytest.mark.parametrize("declared", [R.READ, R.DANGEROUS])
def test_other_declared_risk_no_bypass(tmp_path: Path, declared: RiskClass) -> None:
    gate, _ = _gate(tmp_path, {"device.volume": declared})
    decision = gate.evaluate(_act("device.volume"))
    assert decision.reason is not ReasonCode.REVERSIBLE_SETTING_ALLOWED
    if declared is R.DANGEROUS:
        assert decision.verdict is Verdict.NEEDS_APPROVAL


def test_dangerous_computed_risk_needs_approval(tmp_path: Path) -> None:
    gate, _ = _gate(tmp_path, {"device.volume": R.MODIFY})
    decision = gate.evaluate(_act("device.volume", R.DANGEROUS))
    assert decision.reason is ReasonCode.DANGEROUS_APPROVAL_REQUIRED


def test_forbidden_path_budget_still_denied(tmp_path: Path) -> None:
    gate, _ = _gate(tmp_path, {"device.volume": R.MODIFY}, tool_calls=1)
    assert gate.evaluate(_act("device.volume", R.FORBIDDEN)).verdict is Verdict.DENY
    bad = _act("device.volume", paths=("C:/Windows/System32",))
    assert gate.evaluate(bad).verdict is Verdict.DENY
    gate.authorize(_act("device.volume"))
    assert gate.evaluate(_act("device.volume")).reason is ReasonCode.BUDGET_EXHAUSTED


def test_set_is_a_fixed_constant() -> None:
    assert isinstance(limits.REVERSIBLE_SETTING_TOOLS, frozenset)
    assert not {"device.lock", "device.sleep", "device.shutdown", "device.radio_off"} & (
        limits.REVERSIBLE_SETTING_TOOLS
    )
    assert not [f for f in Settings.model_fields if "reversible" in f]


@pytest.mark.parametrize("tool", sorted(limits.ALWAYS_APPROVE_TOOLS))
@pytest.mark.parametrize("modify", ["none", "text", "voice"])
def test_always_approve_tools_need_approval_whatever_settings(
    tmp_path: Path, tool: str, modify: str
) -> None:
    gate, _ = _gate(tmp_path, {tool: R.MODIFY}, modify=modify)
    decision = gate.evaluate(_act(tool))
    assert decision.verdict is Verdict.NEEDS_APPROVAL
    assert decision.reason is ReasonCode.MODIFY_APPROVAL_REQUIRED


def test_always_approve_and_reversible_sets_are_disjoint() -> None:
    assert not limits.ALWAYS_APPROVE_TOOLS & limits.REVERSIBLE_SETTING_TOOLS
