from pathlib import Path
from unittest.mock import patch

import pytest

from deskpilot.agent import build_deps
from deskpilot.agent.graph import AgentNodes, initial_state
from deskpilot.agent.prompts import plan_tool
from deskpilot.model import ModelResponse, ToolCallRequest
from deskpilot.settings import Settings


def response(name, args):
    return ModelResponse(
        text="",
        tool_calls=(ToolCallRequest(name=name, args=args, id="1"),),
        model_id="test",
        latency_ms=0,
    )


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows paths")
@pytest.mark.parametrize(
    "selection, expected", [(["files"], {"files"}), ([], set()), (["bogus"], None), (None, None)]
)
def test_selection_and_expand(tmp_path: Path, selection, expected):
    settings = Settings(allowed_roots=(tmp_path,), language="en")
    deps = build_deps(
        settings, "goal", chat_factory=lambda _: None, trace_path=tmp_path / "trace.jsonl"
    )
    nodes = AgentNodes(deps)
    state = initial_state(deps, "goal")
    args = {"subgoals": ["answer"]}
    if selection is not None:
        args["tool_families"] = selection
    with patch.object(nodes, "_ask", return_value=(response("submit_plan", args), [])):
        state.update(nodes.plan(state))
    assert nodes.s.families == (frozenset(expected) if expected is not None else None)
    seen = []

    def ask(messages, tools):
        seen.extend(t["function"]["name"] for t in tools)
        return response("request_tools", {}), []

    with patch.object(nodes, "_ask", side_effect=ask):
        nodes.act(state)
    if expected is not None:
        assert "request_tools" in seen
        assert all(n.startswith("files__") for n in seen if "__" in n)
        assert nodes.s.families is None
    else:
        assert "request_tools" not in seen


def test_plan_schema_without_registry_has_no_empty_enum():
    items = plan_tool()["function"]["parameters"]["properties"]["tool_families"]["items"]
    assert "enum" not in items
