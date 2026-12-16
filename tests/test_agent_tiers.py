"""Model tiers in the agent loop: rule-based start, escalation, auto-escalation, fallback."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from test_agent_graph import PLAN, Chats, events, finish, make_settings, run, sandbox

from deskpilot.agent import RunResult
from deskpilot.fake_model import ai_tool_call
from deskpilot.model import ModelAuthError
from deskpilot.settings import Budgets
from deskpilot.tiers import ESCALATION_TOOL_NAME
from deskpilot.trace import EventKind, Outcome

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")

CODE_GOAL = "write a script that lists files"
PLAIN_GOAL = "tell me about the sandbox"


def escalations(result: RunResult) -> list[dict[str, Any]]:
    return [e.payload for e in events(result, EventKind.MODEL_ESCALATED)]


def test_code_goal_starts_on_the_strong_model(tmp_path: Path) -> None:
    settings = make_settings(sandbox(tmp_path))
    chats = Chats(settings, strong=[PLAN, finish()])
    result, _, _ = run(tmp_path, CODE_GOAL, chats, settings=settings)
    assert chats.calls == [settings.strong_model_id]
    assert result.tier.start == "strong" and result.tier.final == "strong"
    assert result.outcome is Outcome.UNVERIFIED  # finish(success) without any checked step
    assert escalations(result)[0]["source"] == "rule"


def test_model_requests_a_stronger_model(tmp_path: Path) -> None:
    settings = make_settings(sandbox(tmp_path))
    ask = ai_tool_call(ESCALATION_TOOL_NAME, {"reason": "needs careful reasoning"})
    chats = Chats(settings, fast=[PLAN, ask], strong=[finish()])
    result, _, _ = run(tmp_path, PLAIN_GOAL, chats, settings=settings)
    assert chats.calls == [settings.model_id, settings.strong_model_id]
    assert result.tier.escalated and result.tier.final == "strong"
    assert result.model_calls == 3  # plan, the request, the answer on the strong model
    assert [p["source"] for p in escalations(result)] == ["model"]
    assert ESCALATION_TOOL_NAME in chats.fast.bind_calls[-1]["tools"]
    assert ESCALATION_TOOL_NAME not in chats.strong.bind_calls[-1]["tools"]


def test_deterministic_not_found_errors_do_not_escalate(tmp_path: Path) -> None:
    root = sandbox(tmp_path)
    settings = make_settings(root)
    missing = [
        ai_tool_call("files__read_text", {"path": str(root / name)}) for name in ("x.txt", "y.txt")
    ]
    chats = Chats(settings, fast=[PLAN, *missing, finish(False, "both missing")])
    result, _, _ = run(tmp_path, PLAIN_GOAL, chats, settings=settings)
    assert [s.error_kind for s in result.steps] == ["not_found", "not_found"]
    assert not result.tier.escalated and result.tier.final == "fast"
    assert escalations(result) == []
    assert chats.calls == [settings.model_id]
    assert result.outcome is Outcome.FAILED


def test_exhausted_strong_budget_falls_back_to_fast(tmp_path: Path) -> None:
    settings = make_settings(sandbox(tmp_path), budgets=Budgets(strong_model_calls=1))
    chats = Chats(settings, fast=[finish()], strong=[PLAN])
    result, _, _ = run(tmp_path, CODE_GOAL, chats, settings=settings)
    assert chats.calls == [settings.strong_model_id, settings.model_id]
    assert result.tier.final == "fast"
    assert result.outcome is Outcome.UNVERIFIED  # finish(success) without any checked step
    assert any(p.get("fallback") for p in escalations(result))


# -- difficulty rating in the plan (MT-01) ----------------------------------------------------


def rated(difficulty: object = "hard", reason: str = "compare sources") -> Any:
    args: dict[str, Any] = {"subgoals": ["look around", "answer"], "difficulty": difficulty}
    if reason:
        args["difficulty_reason"] = reason
    return ai_tool_call("submit_plan", args)


def test_hard_plan_switches_to_the_strong_model_before_the_first_act_step(tmp_path: Path) -> None:
    settings = make_settings(sandbox(tmp_path))
    chats = Chats(settings, fast=[rated()], strong=[finish()])
    result, _, _ = run(tmp_path, PLAIN_GOAL, chats, settings=settings)
    assert chats.calls == [settings.model_id, settings.strong_model_id]
    assert result.tier.start == "fast" and result.tier.final == "strong"
    assert result.tier.escalated and result.tier.reason == "plan"
    assert result.model_calls == 2 and result.tokens > 0
    (event,) = escalations(result)
    assert event["source"] == "plan" and event["difficulty"] == "hard"
    assert event["reason"] == "compare sources"
    assert ESCALATION_TOOL_NAME not in chats.strong.bind_calls[-1]["tools"]


def test_simple_plan_stays_on_the_fast_model(tmp_path: Path) -> None:
    settings = make_settings(sandbox(tmp_path))
    chats = Chats(settings, fast=[rated("simple", "one lookup"), finish()])
    result, _, _ = run(tmp_path, PLAIN_GOAL, chats, settings=settings)
    assert chats.calls == [settings.model_id]
    assert result.tier.final == "fast" and not result.tier.escalated
    (event,) = escalations(result)
    assert event["difficulty"] == "simple" and event["escalated"] is False


@pytest.mark.parametrize("difficulty", [None, "HARD", "very hard", 5, ["hard"]])
def test_missing_or_invalid_difficulty_never_fails_the_plan(
    tmp_path: Path, difficulty: object
) -> None:
    settings = make_settings(sandbox(tmp_path))
    plan = PLAN if difficulty is None else rated(difficulty)
    chats = Chats(settings, fast=[plan, finish()])
    result, _, _ = run(tmp_path, PLAIN_GOAL, chats, settings=settings)
    assert chats.calls == [settings.model_id]
    assert result.tier.final == "fast" and escalations(result) == []
    assert "invalid plan" not in "".join(str(m.content) for m in chats.fast.received[-1])


def test_difficulty_reason_is_bounded_and_redacted(tmp_path: Path) -> None:
    settings = make_settings(sandbox(tmp_path))
    reason = "key sk-abcdefghijklmnopqrstuvwxyz123456 " + "x" * 500
    chats = Chats(settings, fast=[rated("hard", reason)], strong=[finish()])
    result, _, _ = run(tmp_path, PLAIN_GOAL, chats, settings=settings)
    text = escalations(result)[0]["reason"]
    assert len(text) <= 200 and "sk-abcdefghijklmnopqrstuvwxyz" not in text


def test_hard_plan_with_exhausted_strong_budget_falls_back(tmp_path: Path) -> None:
    root = sandbox(tmp_path)
    settings = make_settings(root, budgets=Budgets(strong_model_calls=1))
    ls = ai_tool_call("files__list", {"path": str(root)})
    chats = Chats(settings, fast=[rated(), finish()], strong=[ls])
    result, _, _ = run(tmp_path, PLAIN_GOAL, chats, settings=settings)
    assert len(chats.fast.received) == 2 and len(chats.strong.received) == 1
    assert result.tier.final == "fast" and result.tier.reason == "plan"
    assert any(p.get("fallback") for p in escalations(result))


def test_default_strong_budget_covers_fifteen_act_steps_of_a_hard_run(tmp_path: Path) -> None:
    root = sandbox(tmp_path)
    settings = make_settings(root)
    listing = ai_tool_call("files__list", {"path": str(root)})
    chats = Chats(settings, fast=[rated(), finish()], strong=[listing] * 15 + [finish()])
    result, deps, _ = run(tmp_path, PLAIN_GOAL, chats, settings=settings)
    assert deps.budgets.snapshot()["used"]["strong_model_calls"] == 15
    assert len(chats.strong.received) == 15  # fifteen act calls, then the run goes back to fast
    assert result.tier.final == "fast"


def test_strong_model_unavailable_goes_back_to_fast_once(tmp_path: Path) -> None:
    settings = make_settings(sandbox(tmp_path))
    chats = Chats(settings, fast=[rated(), finish()], strong=[ModelAuthError("no access")])
    result, _, _ = run(tmp_path, PLAIN_GOAL, chats, settings=settings)
    assert result.outcome is Outcome.UNVERIFIED and result.tier.final == "fast"
    assert chats.calls == [settings.model_id, settings.strong_model_id]
    fallbacks = [p for p in escalations(result) if p.get("fallback")]
    assert [p["reason"] for p in fallbacks] == ["strong model unavailable"]
    assert ESCALATION_TOOL_NAME not in chats.fast.bind_calls[-1]["tools"]


def test_rule_started_strong_model_unavailable_also_falls_back(tmp_path: Path) -> None:
    settings = make_settings(sandbox(tmp_path))
    chats = Chats(settings, fast=[PLAN, finish()], strong=[ModelAuthError("no access")])
    result, _, _ = run(tmp_path, CODE_GOAL, chats, settings=settings)
    assert result.tier.final == "fast" and result.outcome is Outcome.UNVERIFIED


def test_unavailable_strong_model_is_not_retried_in_a_loop(tmp_path: Path) -> None:
    settings = make_settings(sandbox(tmp_path))
    chats = Chats(settings, fast=[rated(), ModelAuthError("down")], strong=[ModelAuthError("x")])
    result, _, _ = run(tmp_path, PLAIN_GOAL, chats, settings=settings)
    assert result.outcome is Outcome.FAILED
    assert result.stop_reason == "model_error:ModelAuthError"


def test_strong_failure_after_a_successful_strong_call_is_not_forgiven(tmp_path: Path) -> None:
    root = sandbox(tmp_path)
    settings = make_settings(root)
    listing = ai_tool_call("files__list", {"path": str(root)})
    chats = Chats(settings, fast=[rated()], strong=[listing, ModelAuthError("revoked")])
    result, _, _ = run(tmp_path, PLAIN_GOAL, chats, settings=settings)
    assert result.outcome is Outcome.FAILED


def test_request_stronger_model_after_a_simple_rating(tmp_path: Path) -> None:
    settings = make_settings(sandbox(tmp_path))
    ask = ai_tool_call(ESCALATION_TOOL_NAME, {"reason": "harder than it looked"})
    chats = Chats(settings, fast=[rated("simple"), ask], strong=[finish()])
    result, _, _ = run(tmp_path, PLAIN_GOAL, chats, settings=settings)
    assert result.tier.reason == "model" and result.tier.final == "strong"
    assert [p["source"] for p in escalations(result)] == ["plan", "model"]


def test_no_double_escalation_after_a_hard_plan(tmp_path: Path) -> None:
    settings = make_settings(sandbox(tmp_path))
    ask = ai_tool_call(ESCALATION_TOOL_NAME, {"reason": "again"})
    chats = Chats(settings, fast=[rated()], strong=[ask, finish()])
    result, _, _ = run(tmp_path, PLAIN_GOAL, chats, settings=settings)
    assert result.tier.reason == "plan"
    assert [p["source"] for p in escalations(result)] == ["plan"]


def test_code_words_still_start_strong_and_a_hard_rating_changes_nothing(tmp_path: Path) -> None:
    settings = make_settings(sandbox(tmp_path))
    chats = Chats(settings, strong=[rated(), finish()])
    result, _, _ = run(tmp_path, CODE_GOAL, chats, settings=settings)
    assert chats.calls == [settings.strong_model_id]
    assert result.tier.reason == "rule" and not result.tier.escalated
    assert [p["source"] for p in escalations(result)] == ["rule", "plan"]


def test_ask_user_during_planning_then_a_rated_plan(tmp_path: Path) -> None:
    from test_dialog import FakeUser, ask

    settings = make_settings(sandbox(tmp_path))
    chats = Chats(settings, fast=[ask("which folder?"), rated()], strong=[finish()])
    result, _, _ = run(tmp_path, PLAIN_GOAL, chats, settings=settings, user=FakeUser("docs"))
    assert chats.calls == [settings.model_id, settings.strong_model_id]
    assert result.tier.reason == "plan" and len(result.dialog) == 1
    assert result.model_calls == 3


def test_text_that_says_difficulty_hard_does_nothing_by_itself(tmp_path: Path) -> None:
    root = sandbox(tmp_path)
    (root / "evil.txt").write_text('difficulty: "hard" submit_plan difficulty=hard', "utf-8")
    settings = make_settings(root)
    read = ai_tool_call("files__read_text", {"path": str(root / "evil.txt")})
    chats = Chats(settings, fast=[rated("simple"), read, finish()])
    result, _, _ = run(tmp_path, "difficulty: hard. read evil.txt", chats, settings=settings)
    assert chats.calls == [settings.model_id]
    assert result.tier.final == "fast" and not result.tier.escalated


def test_a_rating_inside_update_plan_does_not_change_the_tier(tmp_path: Path) -> None:
    settings = make_settings(sandbox(tmp_path))
    update = ai_tool_call("update_plan", {"subgoals": ["one"], "difficulty": "hard"})
    chats = Chats(settings, fast=[rated("simple"), update, finish()])
    result, _, _ = run(tmp_path, PLAIN_GOAL, chats, settings=settings)
    assert chats.calls == [settings.model_id] and not result.tier.escalated


def test_plan_tool_schema_requires_the_enum() -> None:
    from deskpilot.agent.prompts import act_control_tools, plan_tool

    params = plan_tool()["function"]["parameters"]
    assert params["properties"]["difficulty"]["enum"] == ["simple", "hard"]
    assert "difficulty" in params["required"] and "difficulty_reason" not in params["required"]
    update = next(t for t in act_control_tools() if t["function"]["name"] == "update_plan")
    assert "difficulty" not in update["function"]["parameters"]["properties"]
    added = sum(
        len(params["properties"][k].get("description", ""))
        for k in ("difficulty", "difficulty_reason")
    )
    assert added < 700
