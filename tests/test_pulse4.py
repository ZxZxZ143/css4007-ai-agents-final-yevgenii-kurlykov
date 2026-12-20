from pathlib import Path
from unittest.mock import patch

import pytest

from deskpilot.agent import build_deps
from deskpilot.agent.graph import AgentNodes, initial_state
from deskpilot.model import ModelResponse, ToolCallRequest
from deskpilot.settings import Settings


def response(args):
    return ModelResponse(
        text="",
        tool_calls=(ToolCallRequest(name="request_tools", args=args, id="1"),),
        model_id="test",
        latency_ms=0,
    )


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows paths")
def test_expand_invalid_and_recover(tmp_path: Path):
    deps = build_deps(
        Settings(allowed_roots=(tmp_path,), language="en"),
        "goal",
        chat_factory=lambda _: None,
        trace_path=tmp_path / "trace.jsonl",
    )
    nodes = AgentNodes(deps)
    state = initial_state(deps, "goal")
    nodes.s.families = frozenset({"app"})
    for args, expected in [
        ({"families": ["bogus"]}, {"app"}),
        ({}, {"app", "desktop"}),
        ({"full": True}, None),
    ]:
        with patch.object(nodes, "_ask", return_value=(response(args), [])):
            nodes.act(state)
        assert nodes.s.families == (frozenset(expected) if expected is not None else None)
    nodes.s.families = frozenset({"files"})
    with patch.object(nodes, "_ask", return_value=(response({}), [])):
        nodes.act(state)
    assert nodes.s.families is None


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows paths")
def test_scripted_graph_expands_after_launch(tmp_path: Path):
    from deskpilot.agent import run_goal
    from deskpilot.fake_model import ScriptedChatModel, ai_tool_call

    model = ScriptedChatModel(
        script=[
            ai_tool_call(
                "submit_plan",
                {"subgoals": ["open Steam", "inspect window"], "tool_families": ["app"]},
            ),
            ai_tool_call("app__launch", {"name": "Steam"}),
            ai_tool_call("request_tools", {}),
            ai_tool_call("finish", {"summary": "Could not verify Steam", "success": False}),
        ]
    )
    deps = build_deps(
        Settings(allowed_roots=(tmp_path,), language="en"),
        "open Steam and inspect its window",
        chat_factory=lambda _: model,
        trace_path=tmp_path / "graph.jsonl",
    )
    run_goal("open Steam and inspect its window", deps)
    catalogs = [x["tools"] for x in model.bind_calls]
    assert any("app__launch" in names and "desktop__elements" not in names for names in catalogs)
    assert any("desktop__elements" in names and len(names) < 73 for names in catalogs)


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows paths")
def test_request_bounds_and_full_catalog(tmp_path: Path):
    deps = build_deps(
        Settings(allowed_roots=(tmp_path,), language="en"),
        "goal",
        chat_factory=lambda _: None,
        trace_path=tmp_path / "bounds.jsonl",
    )
    nodes = AgentNodes(deps)
    state = initial_state(deps, "goal")
    nodes.s.families = frozenset({"app"})
    for args in ({"families": ["app", "app"]}, {"families": ["app"] * 17}):
        with patch.object(nodes, "_ask", return_value=(response(args), [])):
            nodes.act(state)
        assert nodes.s.families == frozenset({"app"})
    with patch.object(nodes, "_ask", return_value=(response({"families": ["desktop"]}), [])):
        nodes.act(state)
    assert nodes.s.families == frozenset({"app", "desktop"})
    nodes.s.families = None
    with patch.object(nodes, "_ask", return_value=(response({"families": ["app"]}), [])):
        nodes.act(state)
    assert nodes.s.families is None
