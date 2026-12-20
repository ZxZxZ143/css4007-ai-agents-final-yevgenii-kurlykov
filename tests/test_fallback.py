import threading

from test_agent_graph import PLAN, Chats, finish, make_settings, sent_text

from deskpilot.adapters import ToolError, ToolRegistry
from deskpilot.adapters.device import MockDeviceLayer, register_device_tools
from deskpilot.agent import build_deps, run_goal
from deskpilot.fake_model import ai_tool_call
from deskpilot.settings import Budgets
from deskpilot.trace import Outcome


def test_failed_prepare_recovers_with_model_tool(tmp_path, monkeypatch):
    original = ToolRegistry.build_action

    def fail_launch(self, run_id, tool, *args, **kwargs):
        if tool == "app.launch":
            raise ToolError("not_found", "private failure text")
        return original(self, run_id, tool, *args, **kwargs)

    monkeypatch.setattr(ToolRegistry, "build_action", fail_launch)
    settings = make_settings(tmp_path)
    chats = Chats(
        settings, fast=[PLAN, ai_tool_call("files__list", {"path": str(tmp_path)}), finish()]
    )
    deps = build_deps(
        settings, "open steam", chat_factory=chats, trace_path=tmp_path / "trace.jsonl"
    )
    result = run_goal("open steam", deps)
    assert result.model_calls > 0
    assert any(step.tool == "files.list" and step.ok for step in result.steps)
    assert "private failure text" not in str(chats.fast.received)


def test_pair_failure_preserves_verified_step(tmp_path, monkeypatch):
    import deskpilot.agent.deps as deps_module

    class StuckBrightness(MockDeviceLayer):
        def set_brightness(self, level):
            self.calls.append(("set_brightness", level))

    layer = StuckBrightness()
    monkeypatch.setattr(
        deps_module,
        "register_device_tools",
        lambda registry: register_device_tools(registry, mock_layer=layer),
    )
    settings = make_settings(tmp_path)
    chats = Chats(
        settings,
        fast=[PLAN, ai_tool_call("device__volume", {"action": "set", "level": 30}), finish(False)],
    )
    goal = "set volume to 30 and brightness to 100"
    deps = build_deps(settings, goal, chat_factory=chats, trace_path=tmp_path / "trace.jsonl")
    result = run_goal(goal, deps)
    assert result.model_calls > 0
    assert result.steps[0].tool == "device.volume" and result.steps[0].verified
    assert result.steps[1].tool == "device.brightness" and not result.steps[1].verified
    assert layer.calls.count(("set_volume", 30)) == 1


def test_cancel_on_failure_prevents_model(tmp_path, monkeypatch):
    cancel = threading.Event()
    original = ToolRegistry.build_action

    def cancel_launch(self, run_id, tool, *args, **kwargs):
        if tool == "app.launch":
            cancel.set()
            raise ToolError("not_found", "missing")
        return original(self, run_id, tool, *args, **kwargs)

    monkeypatch.setattr(ToolRegistry, "build_action", cancel_launch)
    settings = make_settings(tmp_path)
    chats = Chats(settings, fast=[PLAN, finish(False)])
    deps = build_deps(
        settings,
        "open steam",
        chat_factory=chats,
        cancel=cancel,
        trace_path=tmp_path / "trace.jsonl",
    )
    result = run_goal("open steam", deps)
    assert result.outcome != Outcome.COMPLETED
    assert result.model_calls == 0
    assert not chats.fast.received


def test_model_budget_limits_fallback(tmp_path, monkeypatch):
    original = ToolRegistry.build_action

    def fail_launch(self, run_id, tool, *args, **kwargs):
        if tool == "app.launch":
            raise ToolError("not_found", "missing")
        return original(self, run_id, tool, *args, **kwargs)

    monkeypatch.setattr(ToolRegistry, "build_action", fail_launch)
    settings = make_settings(tmp_path, budgets=Budgets(model_calls=1))
    chats = Chats(settings, fast=[PLAN, finish(False)])
    deps = build_deps(
        settings, "open steam", chat_factory=chats, trace_path=tmp_path / "trace.jsonl"
    )
    result = run_goal("open steam", deps)
    assert result.model_calls == 1
    assert result.stop_reason == "budget_exhausted:model_calls"


def test_prepare_value_error_hands_off(tmp_path, monkeypatch):
    original = ToolRegistry.build_action

    def fail_launch(self, run_id, tool, *args, **kwargs):
        if tool == "app.launch":
            raise ValueError("private value error")
        return original(self, run_id, tool, *args, **kwargs)

    monkeypatch.setattr(ToolRegistry, "build_action", fail_launch)
    settings = make_settings(tmp_path)
    chats = Chats(settings, fast=[PLAN, finish(False)])
    deps = build_deps(
        settings, "open steam", chat_factory=chats, trace_path=tmp_path / "trace.jsonl"
    )
    result = run_goal("open steam", deps)
    assert result.model_calls > 0
    assert "private value error" not in str(chats.fast.received)


def test_failed_first_step_never_runs_second(tmp_path, monkeypatch):
    import deskpilot.agent.deps as deps_module

    class FailedVolume(MockDeviceLayer):
        def set_volume(self, level):
            self.calls.append(("set_volume", level))
            raise ToolError("not_found", "device unavailable")

    layer = FailedVolume()
    monkeypatch.setattr(
        deps_module,
        "register_device_tools",
        lambda registry: register_device_tools(registry, mock_layer=layer),
    )
    settings = make_settings(tmp_path)
    chats = Chats(
        settings, fast=[PLAN, ai_tool_call("files__list", {"path": str(tmp_path)}), finish(False)]
    )
    goal = "set volume to 30 and brightness to 100"
    deps = build_deps(settings, goal, chat_factory=chats, trace_path=tmp_path / "trace.jsonl")
    result = run_goal(goal, deps)
    assert result.model_calls > 0
    assert not result.steps[0].ok
    assert result.steps[1].tainted and result.steps[1].source == "model"
    prompt = sent_text(chats.fast)
    assert "UNTRUSTED DATA" in prompt and "device unavailable" in prompt
    assert "device.volume: failed" in prompt and "level=30" in prompt
    assert not any(call[0] == "set_brightness" for call in layer.calls)


def test_unverified_modify_is_not_repeated_by_model(tmp_path, monkeypatch):
    import deskpilot.agent.deps as deps_module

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
    chats = Chats(
        settings,
        fast=[
            PLAN,
            ai_tool_call("device__volume", {"action": "set", "level": 30}),
            finish(False),
        ],
    )
    goal = "set volume to 30"
    deps = build_deps(settings, goal, chat_factory=chats, trace_path=tmp_path / "trace.jsonl")
    result = run_goal(goal, deps)
    assert result.model_calls > 0
    assert result.steps[0].ok and not result.steps[0].verified
    assert layer.calls.count(("set_volume", 30)) == 1
