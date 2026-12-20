from types import SimpleNamespace

import pytest

from deskpilot.agent.graph import AgentNodes


def test_drag_similarity_uses_screen_coordinates_and_window_identity():
    a = ("w", 1, 2, "paint", 790, 665, 878, 615)
    assert AgentNodes._same_drag(a, ("w", 1, 2, "paint", 795, 670, 882, 620))
    assert not AgentNodes._same_drag(a, ("w", 1, 2, "paint", 810, 665, 878, 615))
    assert not AgentNodes._same_drag(a, ("w", 9, 2, "paint", 790, 665, 878, 615))


def test_drag_target_maps_picture_coordinates_to_screen():
    class Shot:
        window = SimpleNamespace(hwnd=1, pid=2, image="paint")

        def to_screen(self, x, y):
            return x + 100, y + 200

    node = object.__new__(AgentNodes)
    node.d = SimpleNamespace(
        desktop=SimpleNamespace(shot=lambda _: (Shot(), SimpleNamespace(win_id="w")))
    )
    assert node._drag_target("desktop.drag", dict(shot_id="s", x1=1, y1=2, x2=3, y2=4)) == (
        "w",
        1,
        2,
        "paint",
        101,
        202,
        103,
        204,
    )


def _paint_stage(tmp_path, monkeypatch):
    from test_desktop_flows import Stage

    from deskpilot.desktop.types import Rect

    stage = Stage(tmp_path)
    win = stage.src.add("Paint", exe="mspaint.exe", rect=Rect(100, 100, 1000, 800))
    stage.src.update(win.hwnd, image=r"C:\Windows\System32\mspaint.exe")
    stage.uia.add(win, "button", "Pencil", actions={"invoke"}, rect=Rect(110, 110, 150, 140))
    monkeypatch.setattr(stage.uia, "paint_canvas", lambda w: (Rect(110, 180, 990, 790), (1, 2)))
    return stage


def _drag_steps(stage, count):
    from test_desktop_flows import start

    steps = start(stage)
    for i in range(count):
        steps.append(
            stage.call("desktop.look", window="w1", why_not_elements="canvas has no controls")
        )
        steps.append(
            stage.do(
                "desktop.drag",
                shot_id=stage.shot,
                x1=490 + i,
                y1=323 + i,
                x2=553 + i,
                y2=294 + i,
                why_not_elements="canvas has no controls",
            )
        )
        steps.append(stage.call("desktop.elements", window="w1"))
    return steps


@pytest.mark.parametrize(
    "language, expected", [("en", "Repeated strokes"), ("ru", "Повторные штрихи")]
)
def test_graph_stops_similar_unverified_strokes(tmp_path, monkeypatch, language, expected):
    from test_desktop_flows import FINISH

    stage = _paint_stage(tmp_path, monkeypatch)
    stage.language = language
    flow = stage.run([*_drag_steps(stage, 4), FINISH])
    assert expected in flow.result.summary
    assert flow.result.stop_reason == "repeated_failure"
    assert sum(s.tool == "desktop.drag" and s.ok for s in flow.result.steps) == 3


@pytest.mark.parametrize(
    "language, expected", [("en", "stroke was blocked"), ("ru", "повторно заблокировано")]
)
def test_graph_stops_repeated_occlusion_proposals(tmp_path, monkeypatch, language, expected):
    from test_desktop_flows import FINISH

    from deskpilot.adapters import ToolError
    from deskpilot.adapters.desktop_tools import DesktopTools

    stage = _paint_stage(tmp_path, monkeypatch)
    monkeypatch.setattr(
        DesktopTools,
        "_eval_drag",
        lambda *_: (_ for _ in ()).throw(ToolError("not_found", "Stroke blocked (other window).")),
    )
    stage.language = language
    flow = stage.run([*_drag_steps(stage, 3), FINISH])
    assert expected in flow.result.summary
    assert flow.result.stop_reason == "repeated_failure"


def test_graph_stops_alternating_unverified_strokes(tmp_path, monkeypatch):
    from test_desktop_flows import FINISH, start

    stage = _paint_stage(tmp_path, monkeypatch)
    steps = start(stage)
    for i in range(6):
        offset = 40 if i % 2 else 0
        steps += [
            stage.call("desktop.look", window="w1", why_not_elements="canvas has no controls"),
            stage.do(
                "desktop.drag",
                shot_id=stage.shot,
                x1=490 + offset,
                y1=323,
                x2=553 + offset,
                y2=294,
                why_not_elements="canvas has no controls",
            ),
        ]
    flow = stage.run([*steps, FINISH])
    assert flow.result.stop_reason == "repeated_failure"
    assert sum(s.tool == "desktop.drag" and s.ok for s in flow.result.steps) == 5


def test_user_stop_wins_over_repeated_drag(tmp_path, monkeypatch):
    from test_desktop_flows import FINISH

    import deskpilot.agent.graph as graph

    stage = _paint_stage(tmp_path, monkeypatch)
    original = graph._stopped_by_user
    calls = 0

    def stopped(outcome):
        nonlocal calls
        if outcome.tool == "desktop.drag" and outcome.ok:
            calls += 1
            if calls == 3:
                return True
        return original(outcome)

    monkeypatch.setattr(graph, "_stopped_by_user", stopped)
    flow = stage.run([*_drag_steps(stage, 4), FINISH])
    assert flow.result.stop_reason == graph.STOPPED_BY_USER
