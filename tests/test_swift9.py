import json
import sys
from pathlib import Path
from time import perf_counter

import pytest
from test_agent_graph import Chats, make_settings

from deskpilot.adapters import ToolError
from deskpilot.adapters.launcher import MockCatalogLayer
from deskpilot.agent import build_deps, run_goal
from deskpilot.policy.launch import CatalogEntry
from deskpilot.trace import EventKind, Outcome, read_trace

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")


@pytest.mark.parametrize(
    ("goal", "tool"),
    [
        ("сверни активное окно", "window.action"),
        ("сверни активное окно", "window.action"),
        ("разверни окно чата джипи ти", "window.action"),
        ("установи громкость на сорок", "device.volume"),
        ("установи яркость на шестьдесят", "device.brightness"),
        ("установи яркость на сто", "device.brightness"),
        ("открой стиму", "app.launch"),
        ("открой дискорд", "app.launch"),
    ],
)
def test_recorded_requests(tmp_path: Path, goal: str, tool: str) -> None:
    settings = make_settings(tmp_path)
    chats = Chats(settings)
    approvals = []
    deps = build_deps(
        settings,
        goal,
        chat_factory=chats,
        trace_path=tmp_path / "trace.jsonl",
        approver=lambda request: approvals.append(request) is None,
        mode="mock",
    )
    window = deps.registry.get("window.action").execute.__self__._mock
    win = window.add_window(r"C:\Apps\ChatGPT\chatgpt.exe")
    window._foreground = win.hwnd
    launcher = deps.registry.get("app.launch").summary.__self__
    _, process = launcher._mock
    entries = [
        CatalogEntry(name, name, name, rf"C:\Apps\{name}\{name}.exe")
        for name in ("Steam", "Discord")
    ]

    def start(entry):
        current = process.add_window(entry.target)
        process._foreground = current.hwnd

    launcher._mock = (MockCatalogLayer(entries, on_start=start), process)
    started = perf_counter()
    result = run_goal(goal, deps)
    elapsed = perf_counter() - started
    print(
        json.dumps(
            {
                "goal": goal,
                "seconds": elapsed,
                "approvals": len(approvals),
                "model_calls": result.model_calls,
            },
            ensure_ascii=False,
        )
    )
    assert result.outcome is Outcome.COMPLETED
    assert [s.tool for s in result.steps] == [tool]
    assert result.steps[0].ok and result.steps[0].verified
    if tool.startswith("device."):
        expected = {"сорок": 40, "шестьдесят": 60, "сто": 100}
        level = next(value for word, value in expected.items() if goal.endswith(word))
        assert result.steps[0].args["action"] == "set"
        assert result.steps[0].args["level"] == level
    elif tool == "window.action":
        assert result.steps[0].args["action"] == (
            "minimize" if goal.startswith("сверни") else "maximize"
        )
    assert result.model_calls == 0 and chats.calls == []


def test_window_error_diagnostic_in_trace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    goal = "сверни активное окно"
    settings = make_settings(tmp_path)
    deps = build_deps(
        settings,
        goal,
        chat_factory=Chats(settings),
        trace_path=tmp_path / "trace.jsonl",
        approver=lambda _: True,
        mode="mock",
    )
    window = deps.registry.get("window.action").execute.__self__._mock

    def fail(*args, **kwargs):
        raise ToolError("not_found", "foreground unavailable (no_transition)")

    monkeypatch.setattr(window, "foreground", fail)
    result = run_goal(goal, deps)
    events = read_trace(Path(result.trace_path))
    assert not result.steps[0].ok
    assert any(
        e.kind is EventKind.TOOL_RESULT and e.payload.get("window_diagnostic") == "no_transition"
        for e in events
    )
