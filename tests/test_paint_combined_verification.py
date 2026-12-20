import json
from pathlib import Path

import pytest
from test_desktop_flows import start
from test_drag_progress_recovery import _paint_stage

from deskpilot.policy.approvals import ApprovalStore
from deskpilot.trace import Outcome


@pytest.mark.parametrize("selected,denied", [(False, False), (True, False), (True, True)])
def test_combined_paint_verification(tmp_path, monkeypatch, selected, denied):
    original = ApprovalStore.request
    tools = []

    def select(self, action, *args, **kwargs):
        req = original(self, action, *args, **kwargs)
        tools.append(action.tool)
        if action.tool == "desktop.use" and selected:
            assert self.select_capture_bundle(req.approval_id)
        return req

    monkeypatch.setattr(ApprovalStore, "request", select)
    monkeypatch.setattr("deskpilot.desktop.stroke_pixels.compare_stroke", lambda *_: "changed")
    stage = _paint_stage(tmp_path, monkeypatch)
    steps = [
        *start(stage),
        stage.call("desktop.look", window="w1", why_not_elements="canvas has no controls"),
        stage.do(
            "desktop.drag",
            shot_id=stage.shot,
            x1=350,
            y1=220,
            x2=390,
            y2=200,
            why_not_elements="canvas has no controls",
        ),
        stage.call(
            "desktop.look",
            window="w1",
            why_not_elements="inspect drawing",
            region={"left": 300, "top": 300, "right": 700, "bottom": 750},
        ),
        stage.do(
            "finish",
            summary="done",
            success=True,
            visual_goal_met=True,
            visual_goal_shot_id=stage.shot,
        ),
    ]
    flow = stage.run(
        steps,
        goal="draw a line in Paint",
        approver=lambda _: not denied or tools[-1] != "desktop.drag",
    )
    assert tools == (
        ["desktop.use", "desktop.drag"]
        if selected
        else ["desktop.use", "desktop.look", "desktop.drag"]
    )
    records = [
        json.loads(line)
        for line in Path(flow.result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    finished = next(r for r in records if r["kind"] == "run_finished")
    if denied:
        assert flow.result.outcome is not Outcome.COMPLETED
        assert "visual_verification" not in finished["payload"]
    else:
        assert flow.result.outcome is Outcome.COMPLETED
        drag = next(s for s in flow.result.steps if s.tool == "desktop.drag")
        assert drag.visual_verified
        result = next(
            r
            for r in records
            if r["kind"] == "tool_result" and r["payload"].get("tool") == "desktop.drag"
        )
        assert result["payload"]["stroke_progress"] == "changed"
        assert finished["payload"]["visual_verification"] == [
            {"action_id": drag.action_id, "shot_id": drag.visual_shot_id}
        ]
