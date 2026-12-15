"""FX-05 (B): "close the browser" is a fast-path MODIFY action in profile mode only."""

from pathlib import Path

import pytest
from langchain_core.language_models.chat_models import BaseChatModel

from deskpilot.adapters.browser import MockBrowserLayer
from deskpilot.agent import build_deps, run_goal
from deskpilot.agent.deps import WebHooks
from deskpilot.policy import ApprovalRequest
from deskpilot.policy.types import ProvenanceFlag, RiskClass
from deskpilot.router import TOOL_BROWSER_CLOSE, RouteKind, route
from deskpilot.settings import Settings
from deskpilot.trace import Outcome

CLOSE_GOALS = [
    "закрой браузер",
    "закрой браузер пожалуйста",
    "закрыть браузер",
    "close the browser",
    "Закрой браузер!",
    "пожалуйста закрой браузер",
    "DeskPilot, закрой браузер",
    "закрой мне браузер",
]
MODEL_GOALS = [
    "закрой вкладку",
    "закрой браузер и открой блокнот",
    "закрой браузер, потом открой блокнот",
    "не закрывай браузер",
    "закрой хром",
    "close the tab",
]


def settings_for(tmp_path: Path, browser: str = "profile") -> Settings:
    root = tmp_path / "sandbox"
    root.mkdir(exist_ok=True)
    return Settings(allowed_roots=(root,), sandbox_dir=root, browser=browser)  # type: ignore[arg-type]


@pytest.mark.parametrize("goal", CLOSE_GOALS)
def test_close_browser_is_fast_path_modify(tmp_path: Path, goal: str) -> None:
    decision = route(goal, settings_for(tmp_path), "r1")
    assert decision.kind is RouteKind.FAST_PATH, decision.reason
    action = decision.action
    assert action is not None
    assert (action.tool, action.args, action.paths) == (TOOL_BROWSER_CLOSE, {}, ())
    assert action.risk_class is RiskClass.MODIFY
    assert ProvenanceFlag.FAST_PATH in action.provenance


@pytest.mark.parametrize("goal", CLOSE_GOALS)
def test_managed_mode_goes_to_model(tmp_path: Path, goal: str) -> None:
    assert route(goal, settings_for(tmp_path, "managed"), "r1").kind is RouteKind.MODEL


@pytest.mark.parametrize("goal", MODEL_GOALS)
def test_other_phrasings_go_to_model(tmp_path: Path, goal: str) -> None:
    decision = route(goal, settings_for(tmp_path), "r1")
    assert decision.kind is RouteKind.MODEL or decision.action.tool != TOOL_BROWSER_CLOSE  # type: ignore[union-attr]
    assert decision.kind is RouteKind.MODEL


def no_model(_model_id: str) -> BaseChatModel:
    raise AssertionError("the fast path must not create a model")


def run(
    tmp_path: Path, answer: bool
) -> tuple[Outcome, int, list[ApprovalRequest], MockBrowserLayer]:
    layer = MockBrowserLayer({"https://example.com/": (200, "<title>Example</title>")})
    layer.goto("https://example.com/", lambda url: url)
    asked: list[ApprovalRequest] = []

    def approver(request: ApprovalRequest) -> bool:
        asked.append(request)
        return answer

    settings = settings_for(tmp_path)
    deps = build_deps(
        settings,
        "закрой браузер",
        chat_factory=no_model,
        trace_path=tmp_path / "t.jsonl",
        approver=approver,
        web=WebHooks(browser_layer=layer),
    )
    result = run_goal("закрой браузер", deps)
    return result.outcome, result.model_calls, asked, layer


def test_graph_approved_closes(tmp_path: Path) -> None:
    outcome, calls, asked, layer = run(tmp_path, True)
    assert outcome is Outcome.COMPLETED
    assert calls == 0
    assert [r.tool for r in asked] == [TOOL_BROWSER_CLOSE]
    assert layer.tab_count() == 0


def test_graph_denied_leaves_it_open(tmp_path: Path) -> None:
    outcome, calls, asked, layer = run(tmp_path, False)
    assert outcome is not Outcome.COMPLETED
    assert calls == 0
    assert len(asked) == 1
    assert layer.tab_count() == 1
