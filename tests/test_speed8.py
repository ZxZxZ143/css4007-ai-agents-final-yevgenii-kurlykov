import importlib.util
import sys
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "windows_latency", Path(__file__).resolve().parents[1] / "evaluation/windows_latency.py"
)
assert spec and spec.loader
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
benchmark = module.benchmark

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")


def test_benchmark_reports_verified_devices_and_observed_wizard():
    rows = benchmark(1)["rows"]
    assert len(rows) == 5
    assert all(
        row["verified"] and row["outcome"] == "completed" and row["model_calls"] == 0
        for row in rows[:2]
    )
    wizard = rows[2]
    assert wizard["effect_observed"] and wizard["outcome"] == "unverified"
    assert wizard["model_calls"] == 7 and wizard["tool_calls"] == 5
    rejected = rows[3]
    assert rejected["attempts"] == 4 and rejected["feedback"]
    assert rejected["outcome"] == "partial" and rejected["stop_reason"] == "no_visible_change"
    assert rejected["model_calls"] == 12
    assert rows[4]["nodes"] == 450 and rows[4]["truncated"]
