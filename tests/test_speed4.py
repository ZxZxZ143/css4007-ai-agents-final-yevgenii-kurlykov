import pytest

from deskpilot.policy.types import RiskClass
from deskpilot.router import RouteKind, route
from deskpilot.settings import Settings


@pytest.mark.parametrize(
    ("goal", "tool", "args"),
    [
        ("set volume to 25%", "device.volume", {"action": "set", "level": 25}),
        ("установи яркость на 70 процентов", "device.brightness", {"action": "set", "level": 70}),
        ("выключи звук", "device.volume", {"action": "mute"}),
        ("maximize this window", "window.action", {"action": "maximize"}),
        ("сверни окно", "window.action", {"action": "minimize"}),
    ],
)
def test_strict_routes(goal, tool, args):
    result = route(goal, Settings(), "run")
    assert result.kind == RouteKind.FAST_PATH
    assert result.action.tool == tool
    assert result.action.args == args
    assert result.action.risk_class == RiskClass.MODIFY


@pytest.mark.parametrize(
    "goal",
    [
        "set brightness to 0",
        "set volume to 101",
        "set volume to 20 and mute",
        "increase volume",
        "maximize a window",
    ],
)
def test_unclear_routes_fall_through(goal):
    assert route(goal, Settings(), "run").kind == RouteKind.MODEL


@pytest.mark.parametrize(
    "goal",
    [
        "сверни активное окно",
        "разверни активное окно",
        "minimize the active window",
        "maximize the active window",
    ],
)
def test_active_window_routes(goal):
    result = route(goal, Settings(), "run")
    assert result.kind == RouteKind.FAST_PATH
    assert result.action.tool == "window.action"


@pytest.mark.parametrize(
    "goal",
    [
        "set volume to 25%",
        "установи яркость на 60 процентов",
        "mute",
        "сверни активное окно",
        "maximize the active window",
    ],
)
def test_graph_fast_path_verified(tmp_path, goal):
    from test_agent_graph import Chats, make_settings

    from deskpilot.agent import build_deps, run_goal
    from deskpilot.trace import Outcome

    settings = make_settings(tmp_path)
    chats = Chats(settings)
    approvals = []
    deps = build_deps(
        settings,
        goal,
        chat_factory=chats,
        trace_path=tmp_path / "trace.jsonl",
        approver=lambda request: approvals.append(request.tool) or True,
    )
    result = run_goal(goal, deps)
    assert result.outcome == Outcome.COMPLETED
    assert result.model_calls == 0 and not chats.calls
    assert result.steps[0].verified
    assert approvals == []


def test_graph_failed_device_verification_hands_off_to_model(tmp_path, monkeypatch):
    from test_agent_graph import PLAN, Chats, finish, make_settings

    import deskpilot.agent.deps as deps_module
    from deskpilot.adapters.device import MockDeviceLayer, register_device_tools
    from deskpilot.agent import build_deps, run_goal
    from deskpilot.trace import Outcome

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
    chats = Chats(settings, fast=[PLAN, finish(False)])
    goal = "set volume to 25%"
    deps = build_deps(
        settings,
        goal,
        chat_factory=chats,
        trace_path=tmp_path / "trace.jsonl",
        approver=lambda _: True,
    )
    result = run_goal(goal, deps)
    assert result.outcome != Outcome.COMPLETED
    assert result.model_calls > 0 and chats.calls
    assert not result.steps[0].verified
    assert layer.calls == [("set_volume", 25)]
