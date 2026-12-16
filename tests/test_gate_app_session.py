"""UC-03: the gate hook for the per-program desktop permission (ReasonCode.APP_SESSION)."""

from __future__ import annotations

import itertools
import sys
from pathlib import Path

import pytest

from deskpilot import limits
from deskpilot.policy import (
    ActionGate,
    ActionRequest,
    ApprovalChannel,
    ApprovalStore,
    BudgetTracker,
    PathPolicy,
    PolicyDenied,
    ProvenanceFlag,
    ReasonCode,
    RiskClass,
    Verdict,
)
from deskpilot.settings import Budgets, Settings

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")

R = RiskClass
P = ProvenanceFlag
TOOLS = sorted(limits.APP_SESSION_TOOLS)
NO_FLAGS = frozenset[ProvenanceFlag]()
UNTRUSTED = frozenset({P.UNTRUSTED_CONTENT})
FLAGGED = frozenset({P.RISKY_REQUEST})
BOTH = UNTRUSTED | FLAGGED
FAST = frozenset({P.FAST_PATH})
REPLAY = frozenset({P.CACHE_REPLAY})
MODIFY_CHANNELS = [
    ("none", ApprovalChannel.TEXT),
    ("text", ApprovalChannel.TEXT),
    ("voice", ApprovalChannel.VOICE),
]


def _gate(tmp: Path, hook, modify: str = "text", tool_calls: int = 100, tools=None) -> ActionGate:
    root = tmp / "docs"
    root.mkdir(exist_ok=True)
    settings = Settings(
        allowed_roots=(root,),
        approvals={"modify": modify},
        budgets=Budgets(tool_calls=tool_calls),
    )
    risks = tools or {t: R.MODIFY for t in [*TOOLS, "desktop.use"]}
    return ActionGate(
        settings,
        tool_risks=risks,
        paths=PathPolicy([root], settings_dir=tmp / "settings"),
        budgets=BudgetTracker(settings.budgets),
        approvals=ApprovalStore(),
        app_session=hook,
    )


def _act(
    tool: str,
    risk: RiskClass = R.MODIFY,
    flags: frozenset[ProvenanceFlag] = frozenset(),
    paths: tuple[str, ...] = (),
) -> ActionRequest:
    return ActionRequest(
        run_id="run1", tool=tool, risk_class=risk, args={"n": 1}, summary="s", provenance=flags,
        paths=paths,
    )  # fmt: skip


def _boom(_: ActionRequest) -> bool:
    raise RuntimeError("hook failed")


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("modify", ["none", "text", "voice"])
def test_hook_true_allows_modify(tmp_path: Path, tool: str, modify: str) -> None:
    gate = _gate(tmp_path, lambda a: True, modify)
    decision = gate.evaluate(_act(tool))
    assert decision.verdict is Verdict.ALLOW
    assert decision.reason is ReasonCode.APP_SESSION
    assert decision.risk_class is R.MODIFY
    assert gate.authorize(_act(tool)).approval_id is None


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("hook", [lambda a: False, _boom, lambda a: None, None])
@pytest.mark.parametrize("modify,channel", MODIFY_CHANNELS)
def test_without_the_hook_the_tool_always_asks(
    tmp_path: Path, tool: str, hook, modify: str, channel: ApprovalChannel
) -> None:
    gate = _gate(tmp_path, hook, modify)
    decision = gate.evaluate(_act(tool))
    assert decision.verdict is Verdict.NEEDS_APPROVAL
    assert decision.approval_channel is channel
    assert decision.reason in (
        ReasonCode.MODIFY_APPROVAL_REQUIRED,
        ReasonCode.RISKY_SESSION_APPROVAL_REQUIRED,
    )


@pytest.mark.parametrize("modify", ["none", "text", "voice"])
def test_desktop_use_always_asks_even_when_the_hook_is_true(tmp_path: Path, modify: str) -> None:
    gate = _gate(tmp_path, lambda a: True, modify)
    decision = gate.evaluate(_act("desktop.use"))
    assert decision.verdict is Verdict.NEEDS_APPROVAL
    assert decision.reason is ReasonCode.MODIFY_APPROVAL_REQUIRED


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("flags", [NO_FLAGS, UNTRUSTED, FLAGGED, BOTH])
@pytest.mark.parametrize("modify", ["none", "text"])
def test_permission_survives_untrusted_content_and_a_flagged_goal(
    tmp_path: Path, tool: str, flags: frozenset, modify: str
) -> None:
    gate = _gate(tmp_path, lambda a: True, modify)
    decision = gate.evaluate(_act(tool, flags=flags))
    assert decision.reason is ReasonCode.APP_SESSION
    assert decision.verdict is Verdict.ALLOW
    assert gate.risky is bool(flags)


@pytest.mark.parametrize("flags", [FAST, REPLAY, FAST | REPLAY])
@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("modify", ["none", "text"])
def test_fast_path_and_replay_never_use_the_hook(
    tmp_path: Path, tool: str, flags: frozenset, modify: str
) -> None:
    calls: list[ActionRequest] = []

    def hook(action: ActionRequest) -> bool:
        calls.append(action)
        return True

    gate = _gate(tmp_path, hook, modify)
    decision = gate.evaluate(_act(tool, flags=flags))
    assert decision.verdict is Verdict.NEEDS_APPROVAL
    assert not calls


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("modify", ["none", "text", "voice"])
def test_dangerous_and_forbidden_are_unchanged(tmp_path: Path, tool: str, modify: str) -> None:
    gate = _gate(tmp_path, lambda a: True, modify)
    dangerous = gate.evaluate(_act(tool, R.DANGEROUS))
    assert dangerous.verdict is Verdict.NEEDS_APPROVAL
    assert dangerous.reason is ReasonCode.DANGEROUS_APPROVAL_REQUIRED
    forbidden = gate.evaluate(_act(tool, R.FORBIDDEN))
    assert forbidden.verdict is Verdict.DENY
    assert forbidden.reason is ReasonCode.FORBIDDEN_RISK_CLASS


@pytest.mark.parametrize("declared", [R.DANGEROUS, R.FORBIDDEN])
def test_declared_risk_above_modify_beats_the_hook(tmp_path: Path, declared: RiskClass) -> None:
    gate = _gate(tmp_path, lambda a: True, tools={"desktop.click": declared})
    decision = gate.evaluate(_act("desktop.click", R.MODIFY))
    assert decision.reason is not ReasonCode.APP_SESSION
    assert decision.verdict is not Verdict.ALLOW


def test_read_stays_read_and_unknown_tools_stay_denied(tmp_path: Path) -> None:
    gate = _gate(tmp_path, lambda a: True, tools={"desktop.look": R.READ, "desktop.x": R.MODIFY})
    assert gate.evaluate(_act("desktop.look", R.READ)).reason is ReasonCode.READ_ALLOWED
    assert gate.evaluate(_act("desktop.x")).verdict is Verdict.NEEDS_APPROVAL  # not a session tool
    assert gate.evaluate(_act("desktop.nope")).reason is ReasonCode.UNKNOWN_TOOL


def test_other_modify_tools_never_use_the_hook(tmp_path: Path) -> None:
    calls: list[str] = []

    def hook(action: ActionRequest) -> bool:
        calls.append(action.tool)
        return True

    gate = _gate(tmp_path, hook, tools={"files.create_file": R.MODIFY, "browser.click": R.MODIFY})
    for tool in ("files.create_file", "browser.click"):
        assert gate.evaluate(_act(tool)).verdict is Verdict.NEEDS_APPROVAL
    assert not calls


def test_budget_and_paths_come_before_the_hook(tmp_path: Path) -> None:
    gate = _gate(tmp_path, lambda a: True, tool_calls=1)
    gate.authorize(_act("desktop.click"))
    with pytest.raises(PolicyDenied) as exc:
        gate.authorize(_act("desktop.click"))
    assert exc.value.decision.reason is ReasonCode.BUDGET_EXHAUSTED
    gate = _gate(tmp_path, lambda a: True)
    bad = gate.evaluate(_act("desktop.click", paths=(r"C:\Windows\System32",)))
    assert bad.verdict is Verdict.DENY and bad.reason is not ReasonCode.APP_SESSION


def test_the_hook_sees_the_action_and_is_asked_again_each_time(tmp_path: Path) -> None:
    answers = iter([True, False, True])
    seen: list[str] = []

    def hook(action: ActionRequest) -> bool:
        seen.append(action.action_id)
        return next(answers)

    gate = _gate(tmp_path, hook)
    a = [_act("desktop.click") for _ in range(3)]
    verdicts = [gate.evaluate(x).verdict for x in a]
    assert verdicts == [Verdict.ALLOW, Verdict.NEEDS_APPROVAL, Verdict.ALLOW]
    assert seen == [x.action_id for x in a]


def test_full_matrix_never_allows_more_than_the_hook_and_modify(tmp_path: Path) -> None:
    hooks = {"true": lambda a: True, "false": lambda a: False, "raises": _boom}
    flag_sets = [NO_FLAGS, UNTRUSTED, FLAGGED, FAST, REPLAY]
    gates = {
        (name, modify): _gate(tmp_path, hook, modify)
        for (name, hook), modify in itertools.product(hooks.items(), ["none", "text", "voice"])
    }
    for (hname, modify), risk, flags in itertools.product(gates, R, flag_sets):
        gate = gates[hname, modify]
        decision = gate.evaluate(_act("desktop.key", risk, flags))
        allowed = decision.reason is ReasonCode.APP_SESSION
        expected = (
            hname == "true" and risk is R.MODIFY and not flags & {P.FAST_PATH, P.CACHE_REPLAY}
        )
        assert allowed is expected, (hname, risk, flags, modify)
        if decision.verdict is Verdict.ALLOW:
            assert allowed


def test_reason_code_is_consistent() -> None:
    from deskpilot.policy.types import REASON_VERDICT

    assert REASON_VERDICT[ReasonCode.APP_SESSION] is Verdict.ALLOW
    with pytest.raises(ValueError):
        from deskpilot.policy import Decision

        Decision(
            verdict=Verdict.ALLOW,
            reason=ReasonCode.APP_SESSION,
            risk_class=R.DANGEROUS,
            action_fingerprint="0" * 64,
        )
