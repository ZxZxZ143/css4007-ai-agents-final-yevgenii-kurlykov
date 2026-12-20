from pathlib import Path

from deskpilot.adapters import ToolRegistry, register_file_tools
from deskpilot.policy import (
    ActionGate,
    ApprovalChannel,
    ApprovalStore,
    BudgetTracker,
    PathPolicy,
    ProvenanceFlag,
    Verdict,
)
from deskpilot.settings import Settings


def test_fast_file_gate(tmp_path: Path):
    settings = Settings(allowed_roots=(tmp_path,), approvals={"modify": "auto"})
    registry = ToolRegistry()
    register_file_tools(registry)
    gate = ActionGate(
        settings,
        tool_risks=registry.tool_risks(),
        paths=PathPolicy([tmp_path], settings_dir=tmp_path / "settings"),
        budgets=BudgetTracker(settings.budgets),
        approvals=ApprovalStore(),
    )
    fast = frozenset({ProvenanceFlag.FAST_PATH})
    create = registry.build_action(
        "run", "files.create_file", {"path": str(tmp_path / "a.txt")}, fast
    )
    assert gate.evaluate(create).verdict is Verdict.ALLOW
    delete = registry.build_action(
        "run", "files.delete", {"path": str(tmp_path / "a.txt"), "file_only": True}, fast
    )
    decision = gate.evaluate(delete)
    assert decision.verdict is Verdict.NEEDS_APPROVAL
    assert decision.approval_channel is ApprovalChannel.TEXT
    gate.mark_risky("test")
    assert gate.evaluate(create).verdict is Verdict.NEEDS_APPROVAL


def test_file_only_dispatch_rejects_directory_and_keeps_default(tmp_path: Path):
    from deskpilot.adapters import ToolContext

    settings = Settings(allowed_roots=(tmp_path,))
    paths = PathPolicy([tmp_path], settings_dir=tmp_path / "settings")
    registry = ToolRegistry()
    register_file_tools(registry)
    approvals = ApprovalStore()
    gate = ActionGate(
        settings,
        tool_risks=registry.tool_risks(),
        paths=paths,
        budgets=BudgetTracker(settings.budgets),
        approvals=approvals,
    )
    ctx = ToolContext(
        run_id="run", settings=settings, path_policy=paths, mode="mock", sandbox_dir=tmp_path
    )
    folder = tmp_path / "folder.txt"
    folder.mkdir()

    def delete(file_only: bool):
        action = registry.build_action(
            "run", "files.delete", {"path": str(folder), "file_only": file_only}
        )
        decision = gate.evaluate(action)
        request = gate.request_approval(action, decision)
        approvals.resolve_text(request.approval_id, True)
        return registry.dispatch(
            action, gate.authorize(action, approval_id=request.approval_id), ctx
        )

    assert not delete(True).ok
    assert folder.is_dir()
    assert delete(False).ok
    assert not folder.exists()


def test_direct_path_rejects_linked_parent(tmp_path: Path):
    import pytest

    from deskpilot.adapters import ToolContext, ToolError
    from deskpilot.adapters.files import check_direct_file_path

    settings = Settings(allowed_roots=(tmp_path,))
    paths = PathPolicy([tmp_path], settings_dir=tmp_path / "settings")
    ctx = ToolContext(
        run_id="run", settings=settings, path_policy=paths, mode="mock", sandbox_dir=tmp_path
    )
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(ToolError):
        check_direct_file_path(ctx, str(link / "file.txt"))


def test_fast_delete_rejects_untrusted_or_non_file_arguments(tmp_path: Path):
    from deskpilot.policy import RiskClass

    settings = Settings(allowed_roots=(tmp_path,))
    registry = ToolRegistry()
    register_file_tools(registry)
    gate = ActionGate(
        settings,
        tool_risks=registry.tool_risks(),
        paths=PathPolicy([tmp_path], settings_dir=tmp_path / "settings"),
        budgets=BudgetTracker(settings.budgets),
        approvals=ApprovalStore(),
    )
    fast = frozenset({ProvenanceFlag.FAST_PATH})
    action = registry.build_action(
        "run", "files.delete", {"path": str(tmp_path / "a"), "file_only": True}, fast
    )
    assert gate.evaluate(action).verdict is Verdict.NEEDS_APPROVAL
    for args in (
        {"path": str(tmp_path / "a"), "file_only": False},
        {"path": str(tmp_path / "a")},
        {"path": str(tmp_path / "a"), "file_only": True, "extra": 1},
    ):
        assert gate.evaluate(action.model_copy(update={"args": args})).verdict is Verdict.DENY
    assert (
        gate.evaluate(
            action.model_copy(update={"provenance": fast | {ProvenanceFlag.UNTRUSTED_CONTENT}})
        ).verdict
        is Verdict.DENY
    )
    assert (
        gate.evaluate(action.model_copy(update={"paths": (str(tmp_path / "b"),)})).verdict
        is Verdict.DENY
    )
    assert (
        gate.evaluate(action.model_copy(update={"risk_class": RiskClass.MODIFY})).verdict
        is Verdict.DENY
    )


def test_create_verifier_rejects_same_size_wrong_content(tmp_path: Path):
    from deskpilot.adapters import ToolContext
    from deskpilot.adapters.files import CreateFileArgs, FileResult, _verify_created_file

    settings = Settings(allowed_roots=(tmp_path,))
    paths = PathPolicy([tmp_path], settings_dir=tmp_path / "settings")
    ctx = ToolContext(
        run_id="run", settings=settings, path_policy=paths, mode="mock", sandbox_dir=tmp_path
    )
    path = tmp_path / "file.txt"
    path.write_text("wrong", encoding="utf-8")
    args = CreateFileArgs(path=str(path), text="right")
    assert not _verify_created_file(args, FileResult(path=str(path), bytes=5), ctx).ok
    path.write_text("right", encoding="utf-8")
    assert _verify_created_file(args, FileResult(path=str(path), bytes=5), ctx).ok
