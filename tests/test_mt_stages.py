from pathlib import Path

from test_agent_graph import Chats, finish, make_settings, run, sandbox
from test_agent_tiers import rated

from deskpilot.fake_model import ai_tool_call
from deskpilot.tiers import Tier


def test_routine_then_read_restores_strong_for_synthesis(tmp_path: Path) -> None:
    root = sandbox(tmp_path)
    settings = make_settings(root)
    create = ai_tool_call("files__create_file", {"path": str(root / "note.txt"), "text": "hello"})
    read = ai_tool_call("files__read_text", {"path": str(root / "note.txt")})
    chats = Chats(settings, fast=[rated(), read], strong=[create, finish()])
    result, deps, _ = run(
        tmp_path,
        "organize my notes and summarize",
        chats,
        settings=settings,
        approver=lambda _r: True,
        mode="real",
    )
    assert [s.tool for s in result.steps] == ["files.create_file", "files.read_text"], (
        result.steps,
        result.stop_reason,
        chats.calls,
    )
    assert len(chats.fast.received) == 2
    assert len(chats.strong.received) == 2
    assert deps.tiers.tier is Tier.STRONG


def test_failure_restores_strong_for_recovery(tmp_path: Path) -> None:
    root = sandbox(tmp_path)
    settings = make_settings(root)
    create = ai_tool_call("files__create_file", {"path": str(root / "note.txt"), "text": "hello"})
    missing = ai_tool_call("files__read_text", {"path": str(root / "missing.txt")})
    chats = Chats(settings, fast=[rated(), missing], strong=[create, finish(False)])
    result, deps, _ = run(
        tmp_path,
        "organize my notes and summarize",
        chats,
        settings=settings,
        approver=lambda _r: True,
        mode="real",
    )
    assert not result.steps[-1].ok
    assert deps.tiers.tier is Tier.STRONG
    assert len(chats.strong.received) == 2


def test_web_stage_transitions_and_explicit_escalation(tmp_path: Path) -> None:
    from test_tiers import controller

    tiers, _, _ = controller(tmp_path)
    tiers.rate_plan("hard", "compare results")
    tiers.assess_stage("web.search", True, True)
    assert tiers.tier is Tier.FAST
    tiers.assess_stage("browser.navigate", True, True)
    assert tiers.tier is Tier.FAST
    tiers.assess_stage("browser.read", True, True)
    assert tiers.tier is Tier.STRONG
    tiers.assess_stage("browser.tabs", True, True)
    assert tiers.tier is Tier.FAST
    assert tiers.request_escalation("need synthesis", "model")
    assert tiers.tier is Tier.STRONG
    assert tiers.source == "model"


def test_fast_finish_is_reconsidered_without_executing_proposal(tmp_path: Path) -> None:
    root = sandbox(tmp_path)
    settings = make_settings(root)
    create = ai_tool_call("files__create_file", {"path": str(root / "note.txt"), "text": "hello"})
    chats = Chats(
        settings,
        fast=[rated(), finish(True, "fast claim")],
        strong=[create, finish(False, "strong decision")],
    )
    result, _, _ = run(
        tmp_path, "organize notes", chats, settings=settings, approver=lambda _r: True, mode="real"
    )
    assert result.stop_reason == "finished"
    assert "strong decision" in result.summary
    assert all("fast claim" not in str(m.content) for m in chats.strong.received[-1])


def test_failure_lock_persists(tmp_path: Path) -> None:
    from test_tiers import controller

    tiers, _, _ = controller(tmp_path)
    tiers.rate_plan("hard", "hard")
    tiers.assess_stage("web.search", True, True)
    tiers.assess_stage("web.search", False, False)
    tiers.assess_stage("browser.read_text", True, True)
    tiers.assess_stage("web.search", True, True)
    assert tiers.tier is Tier.STRONG


def test_fast_synthesis_write_is_reconsidered(tmp_path: Path) -> None:
    root = sandbox(tmp_path)
    settings = make_settings(root)
    create = ai_tool_call("files__create_file", {"path": str(root / "note.txt"), "text": "hello"})
    write = ai_tool_call("files__write", {"path": str(root / "other.txt"), "text": "draft"})
    chats = Chats(settings, fast=[rated(), write], strong=[create, finish(False, "reviewed")])
    result, _, _ = run(
        tmp_path, "organize notes", chats, settings=settings, approver=lambda _r: True, mode="real"
    )
    assert [step.tool for step in result.steps] == ["files.create_file"]
    assert not (root / "other.txt").exists()


def test_budget_fallback_does_not_reask_in_loop(tmp_path: Path) -> None:
    from test_tiers import controller

    tiers, budgets, _ = controller(tmp_path)
    tiers.rate_plan("hard", "hard")
    tiers.assess_stage("web.search", True, True)
    while budgets.check_model_call(strong=True).ok:
        budgets.charge_model_call(strong=True)
    assert not tiers.restore_for_decision("finish")
    assert not tiers.restore_for_decision("finish")
    assert tiers.tier is Tier.FAST
