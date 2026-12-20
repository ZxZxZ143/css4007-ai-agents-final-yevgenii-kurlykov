import json
from pathlib import Path

import pytest
from test_desktop_flows import FINISH
from test_drag_progress_recovery import _drag_steps, _paint_stage

from deskpilot.adapters.base import ToolErrorInfo
from deskpilot.adapters.registry import ToolRegistry


@pytest.mark.parametrize(
    "progress", ["changed", "unchanged", "unknown", "secret-value", ["changed"], None]
)
@pytest.mark.parametrize("failed", [False, True])
def test_drag_trace_allowlists_progress_and_excludes_other_data(
    tmp_path, monkeypatch, progress, failed
):
    original = ToolRegistry.dispatch

    def dispatch(self, action, permit, ctx):
        result = original(self, action, permit, ctx)
        data = dict(result.data or {})
        data.update(stroke_progress=progress, pixels="private-pixels", key="private-key")
        if action.tool == "desktop.drag" and failed:
            return result.model_copy(
                update={
                    "ok": False,
                    "data": data,
                    "error": ToolErrorInfo(kind="internal", message="failed", retryable=False),
                }
            )
        return result.model_copy(update={"data": data})

    monkeypatch.setattr(ToolRegistry, "dispatch", dispatch)
    stage = _paint_stage(tmp_path, monkeypatch)
    flow = stage.run([*_drag_steps(stage, 1), FINISH])
    events = [
        json.loads(line)
        for line in Path(flow.result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    results = [event["payload"] for event in events if event["kind"] == "tool_result"]
    drag = next(result for result in results if result["tool"] == "desktop.drag")
    assert drag["ok"] is (not failed)
    if isinstance(progress, str) and progress in {"changed", "unchanged", "unknown"}:
        assert drag["stroke_progress"] == progress
    else:
        assert "stroke_progress" not in drag
    assert all(
        "stroke_progress" not in result for result in results if result["tool"] != "desktop.drag"
    )
    serialized = json.dumps(results)
    assert "private-pixels" not in serialized and "private-key" not in serialized
    assert "secret-value" not in serialized
