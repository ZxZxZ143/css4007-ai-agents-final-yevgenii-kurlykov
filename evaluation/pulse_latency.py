"""Matched offline benchmark: run with each checkout's src on PYTHONPATH."""

import json
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from pydantic import Field

import deskpilot

checkout = Path(deskpilot.__file__).resolve().parents[2]
sys.path.insert(0, str(checkout / "tests"))

from test_desktop_tools import Rig  # noqa: E402

from deskpilot.agent import build_deps, run_goal  # noqa: E402
from deskpilot.fake_model import ScriptedChatModel, ai_tool_call  # noqa: E402
from deskpilot.settings import Settings  # noqa: E402


class MeasuringModel(ScriptedChatModel):
    schema_bytes: list[int] = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        self.schema_bytes.append(
            len(json.dumps(tools, ensure_ascii=False, default=str).encode("utf-8"))
        )
        return super().bind_tools(tools, **kwargs)


def graph(root, goal, calls):
    model = MeasuringModel(
        script=[
            ai_tool_call(
                "submit_plan",
                {
                    "subgoals": ["perform request"],
                    "tool_families": ["app"] if calls[0][0] == "app__launch" else ["device"],
                },
            ),
            *[ai_tool_call(name, args) for name, args in calls],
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
    started = time.perf_counter()
    result = run_goal(goal, deps)
    return {
        "goal": goal,
        "seconds": time.perf_counter() - started,
        "model_calls": result.model_calls,
        "outcome": result.outcome.value,
        "steps": [{"tool": s.tool, "verified": s.verified} for s in result.steps],
        "schema_counts": [len(b["tools"]) for b in model.bind_calls],
        "schema_names": [b["tools"] for b in model.bind_calls],
        "schema_bytes": model.schema_bytes,
    }


def listing(root):
    rig = Rig(root)
    wid, win = rig.open_app("Example")
    rig.uia.add(win, "button", "Open", actions={"invoke"})
    rig.allow(wid)
    now = [10.0]
    rig.runtime._clock = lambda: now[0]
    with patch.object(rig.uia, "snapshot", wraps=rig.uia.snapshot) as scans:
        started = time.perf_counter()
        first = rig.call("desktop.elements", window=wid)
        now[0] += 3.0
        second = rig.call("desktop.elements", window=wid, query="Open")
        return {
            "seconds": time.perf_counter() - started,
            "scans": scans.call_count,
            "first_ok": bool(first.outcome and first.outcome.ok),
            "query_ok": bool(second.outcome and second.outcome.ok),
            "prior_observation": "Prior observation" in second.data["text"],
        }


def benchmark(repeats=3):
    rows = []
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
        for iteration in range(repeats):
            for name, goal, calls in [
                (
                    "brightness",
                    "установи яркость на шестьдесят",
                    [("device__brightness", {"action": "set", "level": 60})],
                ),
                (
                    "pair",
                    "установи громкость на тридцать и верни яркость на сто",
                    [
                        ("device__volume", {"action": "set", "level": 30}),
                        ("device__brightness", {"action": "set", "level": 100}),
                    ],
                ),
                (
                    "catalog",
                    "open Steam and inspect its window",
                    [("app__launch", {"name": "Steam"}), ("request_tools", {})],
                ),
            ]:
                root = Path(tmp) / f"{iteration}-{name}"
                root.mkdir()
                rows.append(
                    {"iteration": iteration + 1, "scenario": name, **graph(root, goal, calls)}
                )
            root = Path(tmp) / f"{iteration}-listing"
            root.mkdir()
            rows.append({"iteration": iteration + 1, "scenario": "listing", **listing(root)})
    return {
        "checkout": str(checkout),
        "measurement": "offline mocked wall seconds; bytes are serialized schemas, not tokens",
        "rows": rows,
    }


if __name__ == "__main__":
    print(json.dumps(benchmark(), ensure_ascii=False, indent=2))
