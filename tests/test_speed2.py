from types import SimpleNamespace

from deskpilot.agent.graph import AgentNodes, _Scratch
from deskpilot.desktop.types import AppWindow, Mark, Rect, Shot


def test_repeated_target_across_fresh_shots_and_changed_target():
    rect = Rect(0, 0, 100, 100)
    win = AppWindow(1, 2, "app.exe", "app", "class", "title", rect)
    shots = {
        "one": Shot("one", win, b"", marks=(Mark(1, Rect(10, 10, 20, 20)),)),
        "two": Shot("two", win, b"", marks=(Mark(2, Rect(10, 10, 20, 20)),)),
        "other": Shot("other", win, b"", marks=(Mark(1, Rect(30, 30, 40, 40)),)),
    }
    nodes = object.__new__(AgentNodes)
    nodes.s = _Scratch()
    nodes.d = SimpleNamespace(images=SimpleNamespace(get=shots.get), desktop=None)
    messages = []
    nodes.s.proposed_target = nodes._click_target("desktop__click", {"shot_id": "one", "mark": 1})
    nodes._failed_click(messages)
    nodes.s.proposed_target = nodes._click_target("desktop__click", {"shot_id": "two", "mark": 2})
    nodes._failed_click(messages)
    assert len(messages) == 1
    assert "fresh UIA" in messages[0].content
    nodes._failed_click(messages)
    assert nodes._failed_click(messages)
    nodes.s.proposed_target = nodes._click_target("desktop__click", {"shot_id": "other", "mark": 1})
    nodes._failed_click(messages)
    assert nodes.s.failed_target_count == 1


def test_graph_rejected_clicks_with_fresh_pictures(tmp_path):
    from test_desktop_flows import FINISH, Stage, start
    from test_desktop_tools import APP

    stage = Stage(tmp_path)
    win = stage.src.add("Paint-like", exe=APP)
    stage.uia.add(win, "pane", "Canvas", rect=win.rect)
    look = stage.do("desktop.look", window="w1")
    bad = stage.do("desktop.click", shot_id=stage.shot, x=300, y=200, invalid=True)
    flow = stage.run([*start(stage), look, bad, look, bad, look, bad, look, bad, FINISH])
    assert flow.result.stop_reason == "no_visible_change"
    assert any(
        "Two attempts at this desktop target failed" in str(message.content)
        for turn in flow.model.received
        for message in turn
    )


def test_user_stop_wins_over_fourth_failure(monkeypatch):
    from deskpilot.adapters.base import ToolErrorInfo, ToolOutcome
    from deskpilot.agent import graph
    from deskpilot.policy import RiskClass

    nodes = object.__new__(AgentNodes)
    nodes.s = _Scratch()
    nodes.s.action = SimpleNamespace(
        tool="desktop.click",
        risk_class=RiskClass.MODIFY,
        fingerprint=lambda: "abc",
        canonical_args=lambda: {},
    )
    nodes.s.outcome = ToolOutcome(
        tool="desktop.click",
        ok=False,
        error=ToolErrorInfo(kind="permission", message="stopped by the user", retryable=False),
    )
    nodes.s.failed_target = nodes.s.proposed_target = ("target",)
    nodes.s.failed_target_count = 3
    nodes.s.source = "fast_path"
    nodes.d = SimpleNamespace(
        tiers=SimpleNamespace(assess_stage=lambda *_: None),
        desktop_stop=True,
    )
    nodes._assess = lambda *_: {}
    monkeypatch.setattr(
        graph,
        "steps_of",
        lambda _: [SimpleNamespace(ok=False, verified=False, error_kind="permission")],
    )
    result = nodes.assess({"messages": [], "failures": {}})
    assert result["stop_reason"] == "stopped_by_user"


def test_jittered_clicks_across_new_pictures_and_distinct_targets():
    rect = Rect(0, 0, 1000, 1000)
    win = AppWindow(1, 2, "app.exe", "app", "class", "title", rect)
    shots = {str(i): Shot(str(i), win, b"", marks=()) for i in range(5)}
    nodes = object.__new__(AgentNodes)
    nodes.s = _Scratch()
    nodes.d = SimpleNamespace(images=SimpleNamespace(get=shots.get), desktop=None)
    messages = []
    for i, (x, y) in enumerate([(556, 386), (558, 384), (555, 386), (555, 387)]):
        nodes.s.proposed_target = nodes._click_target(
            "desktop.click", {"shot_id": str(i), "x": x, "y": y}
        )
        stopped = nodes._failed_click(messages)
    assert stopped
    nodes.s.proposed_target = nodes._click_target(
        "desktop.click", {"shot_id": "4", "x": 570, "y": 386}
    )
    assert not nodes._failed_click(messages)
    assert nodes.s.failed_target_count == 1


def test_graph_system_failures_with_fresh_views_and_jitter(tmp_path):
    from test_desktop_flows import FINISH, Stage, start
    from test_desktop_tools import APP

    from deskpilot.desktop.types import DesktopError

    stage = Stage(tmp_path)
    win = stage.src.add("Paint-like", exe=APP, rect=Rect(0, 0, 1000, 800))
    stage.uia.add(win, "pane", "Canvas", rect=win.rect)
    calls = []

    def failing_click(*args):
        calls.append(args)
        raise DesktopError("not_found" if len(calls) < 3 else "transient", "system failure")

    stage.input.click = failing_click
    steps = start(stage)
    for x, y in [(556, 386), (558, 384), (555, 386), (555, 387), (554, 386)]:
        steps.extend(
            [
                stage.do("desktop.look", window="w1"),
                stage.do("desktop.elements", window="w1"),
                stage.do("desktop.click", shot_id=stage.shot, x=x, y=y),
            ]
        )
    flow = stage.run([*steps, FINISH])
    assert flow.result.stop_reason == "no_visible_change"
    assert len(calls) == 3
