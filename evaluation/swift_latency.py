"""Measure recorded request regressions against offline mock adapters only."""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = {"tokens": 54831, "model_calls": 15, "approvals": 4, "seconds": 104.967}


def sample() -> list[dict]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/test_swift9.py::test_recorded_requests",
            "-q",
            "-s",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode:
        raise RuntimeError(
            f"pytest failed ({result.returncode}):\n{result.stdout}\n{result.stderr}"
        )
    rows = []
    decoder = json.JSONDecoder()
    for line in result.stdout.splitlines():
        start = line.find("{")
        if start < 0:
            continue
        try:
            row, _ = decoder.raw_decode(line[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and {"goal", "seconds", "model_calls", "approvals"} <= row.keys():
            rows.append(row)
    if len(rows) != 8:
        raise RuntimeError(f"expected 8 metric rows, got {len(rows)}")
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    samples = [sample() for _ in range(args.repeats)]
    cases = []
    for index in range(8):
        rows = [run[index] for run in samples]
        if any(row["goal"] != rows[0]["goal"] for row in rows):
            raise RuntimeError(f"case order changed at index {index}")
        cases.append(
            {
                "case": index + 1,
                "goal": rows[0]["goal"],
                "median_ms": statistics.median(row["seconds"] * 1000 for row in rows),
                "model_calls": [row["model_calls"] for row in rows],
                "approvals": [row["approvals"] for row in rows],
            }
        )
    print(
        json.dumps(
            {
                "mode": "offline mocks; not real app timings",
                "repeats": args.repeats,
                "baseline_aggregate": BASELINE,
                "cases": cases,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
