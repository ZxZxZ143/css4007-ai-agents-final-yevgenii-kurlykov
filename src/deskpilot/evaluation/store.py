"""results.jsonl: append rows, read the latest row per run, and scrub private paths."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from deskpilot.evaluation.models import RunRow

RESULTS_NAME = "results.jsonl"


def scrubber(out_dir: Path) -> Any:
    """A function that hides the home folder and the output folder in any text or structure."""
    home = Path.home()
    pairs = [(out_dir.resolve(), "<out>"), (home.resolve(), "~"), (home, "~")]
    patterns = [
        (re.compile(re.escape(str(p)).replace("\\\\", r"[\\/]+"), re.I), repl) for p, repl in pairs
    ]

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            for pattern, repl in patterns:
                value = pattern.sub(repl, value)
            return value
        if isinstance(value, list):
            return [clean(v) for v in value]
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()}
        return value

    return clean


def append_row(out_dir: Path, row: RunRow) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    data = scrubber(out_dir)(row.model_dump(mode="json"))
    with (out_dir / RESULTS_NAME).open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(data, ensure_ascii=False) + "\n")


def load_all(out_dir: Path) -> list[RunRow]:
    """Every row ever written, in order. Unreadable lines are skipped, not trusted."""
    path = out_dir / RESULTS_NAME
    if not path.is_file():
        return []
    rows: list[RunRow] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(RunRow.model_validate_json(line))
        except ValueError:
            continue
    return rows


def latest(rows: list[RunRow]) -> dict[tuple[str, int], RunRow]:
    """The newest row of each (scenario, repeat): a rerun replaces an infrastructure error."""
    return {(r.scenario, r.repeat): r for r in rows}
