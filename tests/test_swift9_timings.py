import contextlib

import pytest

from deskpilot.adapters.launcher import LaunchArgs, register_launch_tools, take_launch_timings
from deskpilot.adapters.registry import ToolRegistry


def test_launch_timings_are_copied_and_drained():
    registry = ToolRegistry()
    register_launch_tools(registry)
    owner = registry.get("app.launch").summary.__self__
    with contextlib.suppress(Exception):
        owner.card(LaunchArgs(name="missing application"))
    timings = take_launch_timings(registry)
    assert timings["card_ms"] >= 0
    assert take_launch_timings(registry) == {}
    owner.timings["card_ms"] = 42.0
    assert timings["card_ms"] != 42.0


def test_graph_launch_result_has_timings(tmp_path):
    from test_agent_graph import Chats, make_settings

    from deskpilot.adapters.launcher import MockCatalogLayer
    from deskpilot.agent import build_deps, run_goal
    from deskpilot.policy.launch import CatalogEntry
    from deskpilot.trace import EventKind, read_trace

    goal = "открой стиму"
    settings = make_settings(tmp_path)
    deps = build_deps(
        settings,
        goal,
        chat_factory=Chats(settings),
        trace_path=tmp_path / "trace.jsonl",
        approver=lambda _: True,
        mode="mock",
    )
    launcher = deps.registry.get("app.launch").summary.__self__
    _, process = launcher._mock
    entry = CatalogEntry("Steam", "Steam", "Steam", r"C:\Apps\Steam\Steam.exe")

    def start(item):
        win = process.add_window(item.target)
        process._foreground = win.hwnd

    launcher._mock = (MockCatalogLayer([entry], on_start=start), process)
    result = run_goal(goal, deps)
    events = read_trace(result.trace_path)
    event = next(
        e for e in events if e.kind is EventKind.TOOL_RESULT and e.payload["tool"] == "app.launch"
    )
    assert event.payload["ok"]
    assert event.payload["launch_timings"]["card_ms"] >= 0
    assert event.payload["launch_timings"]["catalog_refresh_ms"] >= 0
    assert event.payload["action_timings"]["gate_ms"] >= 0
    assert take_launch_timings(deps.registry) == {}


@pytest.mark.parametrize("reason_name", ["PATH_INVALID", "BUDGET_EXHAUSTED"])
def test_graph_denial_records_gate_and_launch_timings(tmp_path, monkeypatch, reason_name):
    from test_agent_graph import Chats, make_settings

    from deskpilot.adapters.launcher import MockCatalogLayer
    from deskpilot.agent import build_deps, run_goal
    from deskpilot.policy.gate import PolicyDenied
    from deskpilot.policy.launch import CatalogEntry
    from deskpilot.policy.types import Decision, ReasonCode, RiskClass, Verdict
    from deskpilot.trace import EventKind, read_trace

    goal = "открой стиму"
    settings = make_settings(tmp_path)
    deps = build_deps(
        settings,
        goal,
        chat_factory=Chats(settings),
        trace_path=tmp_path / "trace.jsonl",
        approver=lambda _: True,
        mode="mock",
    )
    launcher = deps.registry.get("app.launch").summary.__self__
    _, process = launcher._mock
    launcher._mock = (
        MockCatalogLayer([CatalogEntry("Steam", "Steam", "Steam", r"C:\Apps\Steam\Steam.exe")]),
        process,
    )

    def deny(action, **kwargs):
        raise PolicyDenied(
            Decision(
                verdict=Verdict.DENY,
                reason=ReasonCode[reason_name],
                risk_class=RiskClass.MODIFY,
                action_fingerprint=action.fingerprint(),
            )
        )

    monkeypatch.setattr(deps.gate, "authorize", deny)
    result = run_goal(goal, deps)
    events = read_trace(result.trace_path)
    event = next(
        e for e in events if e.kind is EventKind.ERROR and e.payload.get("source") == "denial"
    )
    assert isinstance(event.payload["action_timings"]["gate_ms"], (int, float))
    assert isinstance(event.payload["launch_timings"]["card_ms"], (int, float))
    assert take_launch_timings(deps.registry) == {}


def test_direct_launch_without_card_clears_stale_timings(tmp_path):
    from test_launcher import Env

    from deskpilot.adapters.base import ToolError

    env = Env(tmp_path, [])
    owner = env.registry.get("app.launch").summary.__self__
    owner.timings.update(card_ms=12.0, signature_ms=99.0)
    with pytest.raises(ToolError):
        owner.launch(LaunchArgs(name="missing"), env.ctx)
    assert "card_ms" not in owner.timings
    assert "signature_ms" not in owner.timings
    assert owner.timings["catalog_refresh_ms"] >= 0
