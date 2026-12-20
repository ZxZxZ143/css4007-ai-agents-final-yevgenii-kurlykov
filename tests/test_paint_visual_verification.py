from __future__ import annotations

from pathlib import Path

import pytest
from test_desktop_flows import start
from test_drag_progress_recovery import _paint_stage

from deskpilot.trace import Outcome


@pytest.mark.parametrize(
    "progress,region,confirm,expected",
    [
        ("changed", None, "yes", Outcome.COMPLETED),
        (
            "changed",
            {"left": 300, "top": 300, "right": 700, "bottom": 750},
            "yes",
            Outcome.COMPLETED,
        ),
        ("unchanged", None, "yes", Outcome.UNVERIFIED),
        ("unknown", None, "yes", Outcome.UNVERIFIED),
        ("changed", {"left": 0, "top": 0, "right": 200, "bottom": 200}, "yes", Outcome.UNVERIFIED),
        ("changed", None, "no", Outcome.UNVERIFIED),
        ("changed", None, "wrong", Outcome.UNVERIFIED),
    ],
)
def test_paint_goal_needs_linked_visible_evidence(
    tmp_path, monkeypatch, progress, region, confirm, expected
):
    stage = _paint_stage(tmp_path, monkeypatch)
    monkeypatch.setattr("deskpilot.desktop.stroke_pixels.compare_stroke", lambda *_: progress)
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
        stage.call("desktop.look", window="w1", why_not_elements="inspect drawing", region=region),
        stage.do(
            "finish",
            summary="done",
            success=True,
            visual_goal_met=confirm != "no",
            visual_goal_shot_id=(lambda: stage.shot() if confirm != "wrong" else "stale"),
        ),
    ]
    flow = stage.run(steps, goal="draw a line in Paint")
    drag = next(s for s in flow.result.steps if s.tool == "desktop.drag")
    assert flow.result.outcome is expected
    assert drag.visual_verified is (expected is Outcome.COMPLETED)
    import json

    records = [
        json.loads(line)
        for line in Path(flow.result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    finished = next(record for record in records if record["kind"] == "run_finished")
    if expected is Outcome.COMPLETED:
        assert finished["payload"]["visual_verification"] == [
            {"action_id": drag.action_id, "shot_id": drag.visual_shot_id}
        ]
        drag_result = next(
            record
            for record in records
            if record["kind"] == "tool_result" and record["payload"].get("tool") == "desktop.drag"
        )
        assert drag_result["payload"]["verified"] is False
    else:
        assert "visual_verification" not in finished["payload"]


def test_previously_shown_image_cannot_be_attested_later(tmp_path, monkeypatch):
    stage = _paint_stage(tmp_path, monkeypatch)
    monkeypatch.setattr("deskpilot.desktop.stroke_pixels.compare_stroke", lambda *_: "changed")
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
        stage.call("desktop.look", window="w1", why_not_elements="inspect drawing"),
        stage.call("desktop.elements", window="w1"),
        stage.do(
            "finish",
            summary="done",
            success=True,
            visual_goal_met=True,
            visual_goal_shot_id=stage.shot,
        ),
    ]
    flow = stage.run(steps, goal="draw a line in Paint")
    assert flow.result.outcome is Outcome.UNVERIFIED


def test_unattached_followup_image_cannot_be_attested(tmp_path, monkeypatch):
    from deskpilot.agent.graph import AgentNodes

    stage = _paint_stage(tmp_path, monkeypatch)
    monkeypatch.setattr("deskpilot.desktop.stroke_pixels.compare_stroke", lambda *_: "changed")
    original = AgentNodes._with_picture
    seen = 0

    def omit_second(self, messages):
        nonlocal seen
        sent, attached = original(self, messages)
        if attached:
            seen += 1
            if seen == 2:
                return messages, False
        return sent, attached

    monkeypatch.setattr(AgentNodes, "_with_picture", omit_second)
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
        stage.call("desktop.look", window="w1", why_not_elements="inspect drawing"),
        stage.do(
            "finish",
            summary="done",
            success=True,
            visual_goal_met=True,
            visual_goal_shot_id=stage.shot,
        ),
    ]
    flow = stage.run(steps, goal="draw a line in Paint")
    assert flow.result.outcome is Outcome.UNVERIFIED


def test_wrong_window_and_moved_window_do_not_cover_stroke():
    from types import SimpleNamespace

    from deskpilot.agent.graph import _visual_covers_stroke
    from deskpilot.desktop.types import Rect

    rect = Rect(100, 100, 1000, 800)
    win = SimpleNamespace(hwnd=1, pid=2, image="paint", rect=rect, class_name="Paint")
    source = SimpleNamespace(rect=rect, class_name="Paint")
    shot = SimpleNamespace(window=win, width=640, height=400, crop=None, marks=())
    info = SimpleNamespace(win_id="w1", rect=rect, secrets=frozenset(), marks={})
    target = ("w1", 1, 2, "paint", 400, 400, 500, 450)
    assert _visual_covers_stroke(shot, "w1", target, source, info)
    assert not _visual_covers_stroke(shot, "w2", target, source, info)
    win.hwnd = 9
    assert not _visual_covers_stroke(shot, "w1", target, source, info)
    win.hwnd = 1
    win.rect = Rect(101, 100, 1001, 800)
    assert not _visual_covers_stroke(shot, "w1", target, source, info)


@pytest.mark.parametrize("success", [1, "true"])
def test_coerced_finish_success_cannot_verify_stroke(tmp_path, monkeypatch, success):
    stage = _paint_stage(tmp_path, monkeypatch)
    monkeypatch.setattr("deskpilot.desktop.stroke_pixels.compare_stroke", lambda *_: "changed")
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
        stage.call("desktop.look", window="w1", why_not_elements="inspect drawing"),
        stage.do(
            "finish",
            summary="done",
            success=success,
            visual_goal_met=True,
            visual_goal_shot_id=stage.shot,
        ),
    ]
    flow = stage.run(steps, goal="draw a line in Paint")
    assert flow.result.outcome is Outcome.UNVERIFIED
    assert not next(s for s in flow.result.steps if s.tool == "desktop.drag").visual_verified


def test_finish_without_attestation_cannot_verify_stroke(tmp_path, monkeypatch):
    stage = _paint_stage(tmp_path, monkeypatch)
    monkeypatch.setattr("deskpilot.desktop.stroke_pixels.compare_stroke", lambda *_: "changed")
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
        stage.call("desktop.look", window="w1", why_not_elements="inspect drawing"),
        stage.call("finish", summary="done", success=True),
    ]
    flow = stage.run(steps, goal="draw a line in Paint")
    assert flow.result.outcome is Outcome.UNVERIFIED


def test_failed_stroke_cannot_be_verified_by_later_image(tmp_path, monkeypatch):
    from deskpilot.desktop.types import DesktopError

    stage = _paint_stage(tmp_path, monkeypatch)
    monkeypatch.setattr("deskpilot.desktop.stroke_pixels.compare_stroke", lambda *_: "changed")

    def fail(*_args):
        raise DesktopError("transient", "input failed")

    monkeypatch.setattr(stage.input, "drag", fail)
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
        stage.call("desktop.look", window="w1", why_not_elements="inspect drawing"),
        stage.do(
            "finish",
            summary="done",
            success=True,
            visual_goal_met=True,
            visual_goal_shot_id=stage.shot,
        ),
    ]
    flow = stage.run(steps, goal="draw a line in Paint")
    assert flow.result.outcome is not Outcome.COMPLETED
    assert not next(s for s in flow.result.steps if s.tool == "desktop.drag").visual_verified


def test_redaction_and_marks_obscuring_stroke_are_rejected():
    from types import SimpleNamespace

    from deskpilot.agent.graph import _visual_covers_stroke
    from deskpilot.desktop.types import Rect

    rect = Rect(0, 0, 1000, 1000)
    win = SimpleNamespace(hwnd=1, pid=2, image="paint", rect=rect, class_name="Paint")
    shot = SimpleNamespace(window=win, width=1000, height=1000, crop=None, marks=())
    target = ("w1", 1, 2, "paint", 500, 500, 550, 550)
    info = SimpleNamespace(win_id="w1", rect=rect, secrets=frozenset(), marks={})
    assert _visual_covers_stroke(shot, "w1", target, win, info)
    assert not _visual_covers_stroke(shot, "w1", target, win, None)
    info.secrets = frozenset({("secret", Rect(500, 500, 510, 510))})
    assert not _visual_covers_stroke(shot, "w1", target, win, info)
    info.secrets = frozenset()
    mark_rect = Rect(560, 560, 580, 580)  # Label and outline may extend over the stroke.
    shot.marks = (SimpleNamespace(number=1, rect=mark_rect),)
    info.marks = {1: SimpleNamespace(mark_rect=mark_rect)}
    assert not _visual_covers_stroke(shot, "w1", target, win, info)
    info.marks = {}
    assert not _visual_covers_stroke(shot, "w1", target, win, info)


@pytest.mark.parametrize("obstruction", ["redaction", "mark", "missing"])
def test_graph_rejects_obscured_or_missing_capture_metadata(tmp_path, monkeypatch, obstruction):
    from dataclasses import replace
    from types import SimpleNamespace

    from deskpilot.agent import graph
    from deskpilot.desktop.types import Mark, Rect

    stage = _paint_stage(tmp_path, monkeypatch)
    monkeypatch.setattr("deskpilot.desktop.stroke_pixels.compare_stroke", lambda *_: "changed")
    original = graph._visual_covers_stroke

    def obscured(shot, window, target, source, info):
        if obstruction == "redaction":
            info.secrets = frozenset({("secret", Rect(600, 450, 620, 470))})
        elif obstruction == "mark":
            rect = Rect(600, 450, 620, 470)
            shot = replace(shot, marks=(Mark(1, rect, "fake"),))
            info.marks = {1: SimpleNamespace(mark_rect=rect)}
        else:
            info = None
        return original(shot, window, target, source, info)

    monkeypatch.setattr(graph, "_visual_covers_stroke", obscured)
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
        stage.call("desktop.look", window="w1", why_not_elements="inspect drawing"),
        stage.do(
            "finish",
            summary="done",
            success=True,
            visual_goal_met=True,
            visual_goal_shot_id=stage.shot,
        ),
    ]
    flow = stage.run(steps, goal="draw a line in Paint")
    assert flow.result.outcome is Outcome.UNVERIFIED
