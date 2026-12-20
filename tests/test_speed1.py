import pytest

from deskpilot.adapters.desktop_runtime import DesktopRuntime


def test_timing_records_success_and_failure_without_sensitive_content():
    runtime = DesktopRuntime()
    with runtime.measure("capture"):
        pass
    with pytest.raises(ValueError), runtime.measure("uia"):
        raise ValueError("secret input")
    assert [item["operation"] for item in runtime.timings] == ["capture", "uia"]
    assert [item["ok"] for item in runtime.timings] == [True, False]
    assert all(item["duration_ms"] >= 0 for item in runtime.timings)
    assert "secret input" not in repr(runtime.timings)


def test_graph_preflight_rejection_and_next_action_timings(tmp_path):
    from test_desktop_flows import FINISH, Stage, start
    from test_desktop_tools import APP, box

    from deskpilot.trace import EventKind, read_trace

    stage = Stage(tmp_path)
    win = stage.src.add("Settings", exe=APP)
    stage.uia.add(win, "checkbox", "Option", actions={"toggle"}, rect=box(0))
    flow = stage.run(
        [
            *start(stage),
            stage.do("desktop.act", ref=lambda: stage.ref("Option"), action="invoke"),
            stage.call("desktop.elements", window="w1"),
            FINISH,
        ]
    )
    events = read_trace(flow.result.trace_path)
    rejection = next(
        event
        for event in events
        if event.kind == EventKind.ERROR and event.payload.get("source") == "proposal"
    )
    assert rejection.payload["desktop_timings"]
    assert all(t["operation"] == "uia" for t in rejection.payload["desktop_timings"])
    results = [
        event
        for event in events
        if event.kind == EventKind.TOOL_RESULT and event.payload.get("tool") == "desktop.elements"
    ]
    assert len(results) == 2
    assert [len(event.payload["desktop_timings"]) for event in results] == [1, 1]
