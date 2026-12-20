from pathlib import Path

import pytest

from deskpilot.policy import (
    ActionGate,
    ActionRequest,
    ApprovalChannel,
    ApprovalStore,
    BudgetTracker,
    PathPolicy,
    ProvenanceFlag,
    RiskClass,
    Verdict,
)
from deskpilot.settings import Settings


@pytest.fixture
def setup(tmp_path: Path):
    settings = Settings(allowed_roots=(tmp_path,), approvals={"modify": "auto"})
    tools = {
        name: RiskClass.MODIFY
        for name in (
            "files.create_file",
            "files.create_folder",
            "files.write",
            "files.append",
            "window.action",
            "desktop.click",
        )
    }
    tools.update({"files.delete": RiskClass.DANGEROUS, "system.format": RiskClass.FORBIDDEN})
    gate = ActionGate(
        settings,
        tool_risks=tools,
        paths=PathPolicy([tmp_path], settings_dir=tmp_path / "settings"),
        budgets=BudgetTracker(settings.budgets),
        approvals=ApprovalStore(),
    )

    def action(tool="files.write", *, risk=RiskClass.MODIFY, provenance=frozenset(), **overrides):
        path = str(tmp_path / "new.txt")
        args = {"path": path, "text": "hello", "overwrite": False}
        args.update(overrides)
        return ActionRequest(
            run_id="run",
            tool=tool,
            risk_class=risk,
            args=args,
            paths=(path,),
            provenance=provenance,
        )

    return gate, action


def test_create_only_is_allowed(setup):
    gate, action = setup
    assert gate.authorize(action()).decision.verdict is Verdict.ALLOW


@pytest.mark.parametrize("flag", list(ProvenanceFlag))
def test_provenance_requires_approval(setup, flag):
    gate, action = setup
    decision = gate.evaluate(action(provenance=frozenset({flag})))
    assert (decision.verdict, decision.approval_channel) == (
        Verdict.NEEDS_APPROVAL,
        ApprovalChannel.TEXT,
    )


def test_risky_session_requires_approval(setup):
    gate, action = setup
    gate.mark_risky("test")
    assert gate.evaluate(action()).verdict is Verdict.NEEDS_APPROVAL


@pytest.mark.parametrize("tool", ["files.append", "desktop.click"])
def test_other_modify_requires_text(setup, tool):
    gate, action = setup
    decision = gate.evaluate(action(tool))
    assert (decision.verdict, decision.approval_channel) == (
        Verdict.NEEDS_APPROVAL,
        ApprovalChannel.TEXT,
    )


def test_overwrite_and_unknown_require_approval(setup):
    gate, action = setup
    assert gate.evaluate(action(overwrite=True)).verdict is Verdict.NEEDS_APPROVAL
    assert gate.evaluate(action(extra="x")).verdict is Verdict.NEEDS_APPROVAL
    assert gate.evaluate(action("unknown.tool")).verdict is Verdict.DENY


def test_dangerous_and_forbidden_unchanged(setup):
    gate, action = setup
    assert (
        gate.evaluate(action("files.delete", risk=RiskClass.DANGEROUS)).verdict
        is Verdict.NEEDS_APPROVAL
    )
    assert gate.evaluate(action("system.format", risk=RiskClass.FORBIDDEN)).verdict is Verdict.DENY


def test_hard_path_ceiling(setup):
    gate, action = setup
    request = action().model_copy(update={"paths": (str(Path.home() / "AppData" / "x"),)})
    assert gate.evaluate(request).verdict is Verdict.DENY


def test_window_minimize_ceiling(setup):
    gate, action = setup
    request = action("window.action").model_copy(
        update={"args": {"action": "minimize"}, "paths": ()}
    )
    decision = gate.evaluate(request)
    assert (decision.verdict, decision.approval_channel) == (
        Verdict.NEEDS_APPROVAL,
        ApprovalChannel.TEXT,
    )


def test_registered_adapter_creates_file_in_mock_mode(tmp_path):
    from deskpilot.adapters import ToolContext, ToolRegistry, register_file_tools

    settings = Settings(allowed_roots=(tmp_path,), approvals={"modify": "auto"})
    paths = PathPolicy([tmp_path], settings_dir=tmp_path / "settings")
    registry = ToolRegistry()
    register_file_tools(registry)
    gate = ActionGate(
        settings,
        tool_risks=registry.tool_risks(),
        paths=paths,
        budgets=BudgetTracker(settings.budgets),
        approvals=ApprovalStore(),
        file_ops=registry.file_ops,
    )
    context = ToolContext(
        run_id="run", settings=settings, path_policy=paths, mode="mock", sandbox_dir=tmp_path
    )
    path = tmp_path / "created.txt"
    action = registry.build_action("run", "files.write", {"path": str(path), "text": "hello"})
    permit = gate.authorize(action)
    outcome = registry.dispatch(action, permit, context)
    assert outcome.ok
    assert path.read_text(encoding="utf-8") == "hello"
