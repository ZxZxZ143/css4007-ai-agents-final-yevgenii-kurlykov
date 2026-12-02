"""LC-04 graph level: fast-path close needs approval, focus does not, no model call either way."""

import sys
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel

from deskpilot.adapters.apps import APPS, MockProcessLayer
from deskpilot.adapters.system import register_system_tools
from deskpilot.agent import RunResult, build_deps, run_goal
from deskpilot.policy import ApprovalRequest
from deskpilot.settings import Settings
from deskpilot.trace import Outcome

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")


def no_model(_model_id: str) -> BaseChatModel:
    raise AssertionError("the fast path must not create a model")


def run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, goal: str, answer: bool, **cfg: Any
) -> tuple[RunResult, MockProcessLayer, list[ApprovalRequest]]:
    layer = MockProcessLayer()
    layer.launch(APPS["notepad"])
    monkeypatch.setattr(
        "deskpilot.agent.deps.register_system_tools",
        lambda registry: register_system_tools(registry, app_mock_layer=layer),
    )
    asked: list[ApprovalRequest] = []

    def approver(request: ApprovalRequest) -> bool:
        asked.append(request)
        return answer

    root = tmp_path / "sandbox"
    root.mkdir(exist_ok=True)
    settings = Settings(allowed_roots=(root,), **cfg)
    deps = build_deps(
        settings, goal, chat_factory=no_model, trace_path=tmp_path / "t.jsonl", approver=approver
    )
    return run_goal(goal, deps), layer, asked


def test_close_approved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, layer, asked = run(tmp_path, monkeypatch, "закрой блокнот", True)
    assert result.outcome is Outcome.COMPLETED
    assert result.model_calls == 0
    assert [s.tool for s in result.steps] == ["app.close"]
    assert [r.tool for r in asked] == ["app.close"]
    assert "close" in layer.calls
    assert layer.windows() == []


def test_close_approved_even_when_modify_approval_is_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, _, asked = run(
        tmp_path, monkeypatch, "close notepad", True, approvals={"modify": "none"}
    )
    assert result.outcome is Outcome.COMPLETED
    assert len(asked) == 1


@pytest.mark.parametrize("modify", ["text", "none"])
def test_close_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, modify: str) -> None:
    result, layer, asked = run(
        tmp_path, monkeypatch, "закрой блокнот", False, approvals={"modify": modify}
    )
    assert result.outcome is not Outcome.COMPLETED
    assert result.model_calls == 0
    assert len(asked) == 1
    assert "close" not in layer.calls
    assert len(layer.windows()) == 1


def test_focus_needs_no_approval(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, layer, asked = run(tmp_path, monkeypatch, "переключись на блокнот", False)
    assert result.outcome is Outcome.COMPLETED
    assert result.model_calls == 0
    assert [s.tool for s in result.steps] == ["app.focus"]
    assert asked == []
    assert "focus" in layer.calls
