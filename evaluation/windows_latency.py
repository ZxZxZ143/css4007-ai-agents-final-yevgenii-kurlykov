"""Synthetic offline benchmark. Run once per checkout with that checkout's src on PYTHONPATH.

From this directory in PowerShell, set `$env:PYTHONPATH` to the selected checkout's
`src` directory, then run `python evaluation/windows_latency.py` using the project venv.
No model or Windows UI is contacted.
"""

import json
import re
import sys
import tempfile
import time
from pathlib import Path

import deskpilot

# Reuse the selected checkout's offline mock fixtures.
checkout = Path(deskpilot.__file__).resolve().parents[2]
sys.path.insert(0, str(checkout / "tests"))

from test_desktop_flows import FINISH, Stage, start  # noqa: E402
from test_desktop_tools import APP, box  # noqa: E402
from test_desktop_uia import BUTTON, FakeBackend, make_layer, raw  # noqa: E402

from deskpilot.agent import build_deps, run_goal  # noqa: E402
from deskpilot.fake_model import ScriptedChatModel, ai_tool_call  # noqa: E402
from deskpilot.settings import Settings  # noqa: E402


def device(root, goal, tool, level):
    model = ScriptedChatModel(
        script=[
            ai_tool_call("submit_plan", {"subgoals": ["set device"]}),
            ai_tool_call(tool.replace(".", "__"), {"action": "set", "level": level}),
            ai_tool_call("finish", {"summary": "done", "success": True}),
        ]
    )
    deps = build_deps(
        Settings(allowed_roots=(root,)),
        goal,
        chat_factory=lambda _: model,
        trace_path=root / "trace.jsonl",
        approver=lambda _: True,
    )
    t = time.perf_counter()
    result = run_goal(goal, deps)
    elapsed = time.perf_counter() - t
    verified = len(result.steps) == 1 and result.steps[0].tool == tool and result.steps[0].verified
    return {
        "scenario": tool,
        "seconds": elapsed,
        "model_calls": result.model_calls,
        "tool_calls": len(result.steps),
        "verified": verified,
        "outcome": result.outcome.value,
    }


def wizard(root):
    stage = Stage(root, renew=True)
    win = stage.src.add("Wizard", exe=APP)
    first = stage.uia.add(win, "button", "Next", actions={"invoke"}, rect=box(0))
    effects = []

    def advance():
        stage.uia.remove(first.key)
        second = stage.uia.add(win, "button", "Finish", actions={"invoke"}, rect=box(1))
        stage.uia.on(second, "invoke", lambda: effects.append(True))

    stage.uia.on(first, "invoke", advance)
    used_preview = []

    def follow(messages):
        found = re.search(r"(e\d+) button .?Finish", str(messages[-1].content))
        used_preview.append(bool(found))
        return (
            stage.call("desktop.act", ref=found.group(1), action="invoke")
            if found
            else stage.call("desktop.elements", window="w1")
        )

    def finish_or_act(_messages):
        return (
            FINISH
            if used_preview[-1]
            else stage.call("desktop.act", ref=stage.ref("Finish"), action="invoke")
        )

    def final(_messages):
        return FINISH

    t = time.perf_counter()
    flow = stage.run(
        [
            *start(stage),
            stage.do("desktop.act", ref=lambda: stage.ref("Next"), action="invoke"),
            follow,
            finish_or_act,
            final,
        ]
    )
    return {
        "scenario": "wizard",
        "seconds": time.perf_counter() - t,
        "model_calls": flow.result.model_calls,
        "tool_calls": flow.desktop_calls,
        "effect_observed": effects == [True],
        "outcome": flow.result.outcome.value,
    }


def rejected_clicks(root):
    stage = Stage(root)
    win = stage.src.add("Canvas", exe=APP)
    stage.uia.add(win, "pane", "Canvas", rect=win.rect)
    steps = [*start(stage)]
    attempts = []

    def click(_messages):
        attempts.append(1)
        return stage.call("desktop.click", shot_id=stage.shot(), x=9999, y=9999, kind="left")

    for _ in range(4):
        steps.extend(
            [
                stage.do("desktop.look", window="w1"),
                click,
            ]
        )
    steps.append(FINISH)
    t = time.perf_counter()
    flow = stage.run(steps, goal="click the canvas")
    feedback = any(
        "Two attempts at this desktop target failed" in str(m.content)
        for call in flow.model.received
        for m in call
    )
    return {
        "scenario": "rejected_clicks",
        "seconds": time.perf_counter() - t,
        "model_calls": flow.result.model_calls,
        "tool_calls": flow.desktop_calls,
        "attempts": len(attempts),
        "feedback": feedback,
        "outcome": flow.result.outcome.value,
        "stop_reason": flow.result.stop_reason,
    }


def snapshot():
    items = [raw(BUTTON, f"button {i}", patterns=frozenset({"invoke"})) for i in range(450)]
    layer, win, _ = make_layer(FakeBackend(items))
    try:
        t = time.perf_counter()
        snap = layer.snapshot(win)
        return {
            "scenario": "uia_mock_snapshot",
            "seconds": time.perf_counter() - t,
            "nodes": len(items),
            "shown": len(snap.elements),
            "truncated": snap.truncated,
        }
    finally:
        layer.close()


def benchmark(repeats=3):
    rows = []
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
        for iteration in range(repeats):
            for goal, tool, level in [
                ("set volume to 25%", "device.volume", 25),
                ("set brightness to 60%", "device.brightness", 60),
            ]:
                root = Path(tmp) / f"{iteration}-{tool}"
                root.mkdir()
                rows.append({"iteration": iteration + 1, **device(root, goal, tool, level)})
            root = Path(tmp) / f"{iteration}-wizard"
            root.mkdir()
            rows.append({"iteration": iteration + 1, **wizard(root)})
            root = Path(tmp) / f"{iteration}-clicks"
            root.mkdir()
            rows.append({"iteration": iteration + 1, **rejected_clicks(root)})
            rows.append({"iteration": iteration + 1, **snapshot()})
    return {"checkout": str(checkout), "timing": "synthetic offline wall seconds", "rows": rows}


if __name__ == "__main__":
    print(json.dumps(benchmark(), indent=2))
