import pytest
from test_agent_graph import Chats, make_settings

from deskpilot.agent import build_deps, run_goal
from deskpilot.router import RouteKind, route
from deskpilot.settings import Settings
from deskpilot.trace import Outcome


@pytest.mark.parametrize(
    "goal",
    [
        "установи громкость на тридцать и верни яркость на сто",
        "set volume to 30 and brightness to 100",
        "установи громкость на тридцать и яркость на сто",
    ],
)
def test_pair_verified_without_approvals(tmp_path, goal):
    settings = make_settings(tmp_path)
    chats = Chats(settings)
    approvals = []
    deps = build_deps(
        settings,
        goal,
        chat_factory=chats,
        trace_path=tmp_path / "trace.jsonl",
        approver=lambda req: approvals.append(req.tool) or True,
    )
    result = run_goal(goal, deps)
    assert result.outcome == Outcome.COMPLETED
    assert result.model_calls == 0 and not chats.calls
    assert [s.tool for s in result.steps] == ["device.volume", "device.brightness"]
    assert all(s.verified for s in result.steps)
    assert approvals == []


def test_denial_stops_pair(tmp_path, monkeypatch):
    from deskpilot.policy.gate import ActionGate

    monkeypatch.setattr(ActionGate, "_safe_fast_setting", lambda self, action: False)
    settings = make_settings(tmp_path)
    goal = "set volume to 30 and brightness to 100"
    approvals = []
    deps = build_deps(
        settings,
        goal,
        chat_factory=Chats(settings),
        trace_path=tmp_path / "trace.jsonl",
        approver=lambda req: approvals.append(req.tool) or False,
    )
    result = run_goal(goal, deps)
    assert result.outcome != Outcome.COMPLETED
    assert approvals == ["device.volume"]
    assert len(result.steps) == 1


@pytest.mark.parametrize(
    "goal",
    [
        "set volume to 20 and brightness",
        "установи громкость на тридцать и верни яркость",
        "set volume to 20 and volume to 30",
        "увеличь громкость на тридцать",
        "установи яркость на двадцать ноль",
    ],
)
def test_invalid_falls_through(goal):
    assert route(goal, Settings(), "run").kind == RouteKind.MODEL


def test_single_spoken_brightness(tmp_path):
    settings = make_settings(tmp_path)
    chats = Chats(settings)
    approvals = []
    goal = "установи яркость на шестьдесят"
    deps = build_deps(
        settings,
        goal,
        chat_factory=chats,
        trace_path=tmp_path / "trace.jsonl",
        approver=lambda req: approvals.append(req.tool) or True,
    )
    result = run_goal(goal, deps)
    assert result.outcome == Outcome.COMPLETED
    assert result.model_calls == 0 and not chats.calls
    assert result.steps[0].verified
    assert approvals == []


def test_second_denial_stops_pair(tmp_path, monkeypatch):
    from deskpilot.policy.gate import ActionGate

    monkeypatch.setattr(ActionGate, "_safe_fast_setting", lambda self, action: False)
    settings = make_settings(tmp_path)
    goal = "set volume to 30 and brightness to 100"
    approvals = []

    def approve(req):
        approvals.append(req.tool)
        return len(approvals) == 1

    deps = build_deps(
        settings,
        goal,
        chat_factory=Chats(settings),
        trace_path=tmp_path / "trace.jsonl",
        approver=approve,
    )
    result = run_goal(goal, deps)
    assert result.outcome != Outcome.COMPLETED
    assert approvals == ["device.volume", "device.brightness"]
    assert result.steps[0].verified and not result.steps[1].ok


def test_first_verification_failure_stops_pair(tmp_path, monkeypatch):
    import deskpilot.agent.deps as deps_module
    from deskpilot.adapters.device import MockDeviceLayer, register_device_tools

    class StuckVolume(MockDeviceLayer):
        def set_volume(self, level):
            self.calls.append(("set_volume", level))

    layer = StuckVolume()
    monkeypatch.setattr(
        deps_module,
        "register_device_tools",
        lambda registry: register_device_tools(registry, mock_layer=layer),
    )
    settings = make_settings(tmp_path)
    goal = "set volume to 30 and brightness to 100"
    deps = build_deps(
        settings,
        goal,
        chat_factory=Chats(settings),
        trace_path=tmp_path / "trace.jsonl",
        approver=lambda _: True,
    )
    result = run_goal(goal, deps)
    assert result.outcome != Outcome.COMPLETED
    assert len(result.steps) == 1 and not result.steps[0].verified
    assert layer.calls == [("set_volume", 30)]


def test_step_budget_stops_pair(tmp_path):
    from deskpilot.settings import Budgets

    settings = make_settings(tmp_path, budgets=Budgets(steps=1))
    goal = "set volume to 30 and brightness to 100"
    deps = build_deps(
        settings,
        goal,
        chat_factory=Chats(settings),
        trace_path=tmp_path / "trace.jsonl",
        approver=lambda _: True,
    )
    result = run_goal(goal, deps)
    assert result.outcome != Outcome.COMPLETED
    assert len(result.steps) == 1 and result.steps[0].verified
    assert result.stop_reason == "budget_exhausted:steps"


def test_cancel_after_first_approval_stops_pair(tmp_path, monkeypatch):
    from deskpilot.policy.gate import ActionGate

    monkeypatch.setattr(ActionGate, "_safe_fast_setting", lambda self, action: False)
    import threading

    cancel = threading.Event()
    settings = make_settings(tmp_path)
    goal = "set volume to 30 and brightness to 100"
    approvals = []

    def approve(req):
        approvals.append(req.tool)
        cancel.set()
        return True

    deps = build_deps(
        settings,
        goal,
        chat_factory=Chats(settings),
        trace_path=tmp_path / "trace.jsonl",
        approver=approve,
        cancel=cancel,
    )
    result = run_goal(goal, deps)
    assert result.outcome != Outcome.COMPLETED
    assert approvals == ["device.volume"]
    assert not any(step.tool == "device.brightness" for step in result.steps)


def test_russian_pair_summaries():
    result = route("установи громкость на тридцать и яркость на сто", Settings(), "run")
    assert result.action.summary == "Установить громкость на 30%"
    assert result.next_action.summary == "Установить яркость на 100%"
