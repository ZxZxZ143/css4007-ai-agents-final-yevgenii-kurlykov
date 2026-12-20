"""Replay seven December 21 local-time requests (December 20 UTC) through the runner."""

import sys
from pathlib import Path

import pytest

from deskpilot.adapters import system, window
from deskpilot.agent import build_deps, run_goal
from deskpilot.agent import deps as deps_module
from deskpilot.settings import Approvals, Settings
from deskpilot.trace import Outcome

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")

GOALS = (
    "Разверни окно Блокнота.",
    "Разверни Блокнот на весь экран.",
    "Разверни Блокнот на весь экран.",
    "Закрой окно Блокнота.",
    "Создай в загрузках папку DeskPilotTest021.",
    (
        "Создай в папке DeskPilotTest021 в загрузках файл test.txt и напиши в него "
        "«Проверка автоподтверждения»"
    ),
    "Удали файл test.txt из папки DeskPilotTest021 в загрузках.",
)
TOOLS = (
    "window.action",
    "window.action",
    "window.action",
    "app.close",
    "files.create_folder",
    "files.create_file",
    "files.delete",
)


def test_recorded_seven_requests_and_delete_denial(tmp_path, monkeypatch):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    layer = window.MockWindowLayer()
    monkeypatch.setattr(
        deps_module,
        "register_system_tools",
        lambda registry: system.register_system_tools(registry, app_mock_layer=layer),
    )
    monkeypatch.setattr(
        deps_module,
        "register_window_tools",
        lambda registry: window.register_window_tools(registry, mock_layer=layer),
    )
    asked = []
    model_calls = []

    def no_model(model_id):
        model_calls.append(model_id)
        raise AssertionError("replay must not call a model")

    def run(goal, index, *, allow=True):
        settings = Settings(
            allowed_roots=(downloads,),
            sandbox_dir=tmp_path,
            language="ru",
            approvals=Approvals(modify="text" if index <= 3 else "auto"),
        )
        deps = build_deps(
            settings,
            goal,
            chat_factory=no_model,
            trace_path=tmp_path / f"trace-{index}-{'approved' if allow else 'denied'}.jsonl",
            approver=lambda request: asked.append(request.tool) or allow,
        )
        result = run_goal(goal, deps)
        assert result.model_calls == result.tokens == 0
        assert len(result.steps) == 1
        assert result.steps[0].tool == TOOLS[index]
        return result

    hwnd = layer.foreground().hwnd
    for index, goal in enumerate(GOALS):
        if index < 3:
            layer.states[hwnd] = "minimized"
            assert layer.state(hwnd) == "minimized"
        if index == 6:
            target = downloads / "DeskPilotTest021" / "test.txt"
            assert target.read_text(encoding="utf-8") == "Проверка автоподтверждения"
            denied = run(goal, index, allow=False)
            assert denied.outcome is not Outcome.COMPLETED
            assert not denied.steps[0].ok
            assert Path(denied.steps[0].args["path"]) == target
            assert denied.steps[0].error_kind == "approval_denied"
            assert target.read_text(encoding="utf-8") == "Проверка автоподтверждения"
        result = run(goal, index)
        assert result.outcome is Outcome.COMPLETED
        assert result.steps[0].ok and result.steps[0].verified
        if index < 3:
            assert layer.state(hwnd) == "maximized"
            assert layer.shown[-1] == (hwnd, "maximize")
        if index == 3:
            assert all(win.hwnd != hwnd for win in layer.windows())
    assert not target.exists()
    assert asked == ["app.close", "files.delete", "files.delete"]
    assert model_calls == []
