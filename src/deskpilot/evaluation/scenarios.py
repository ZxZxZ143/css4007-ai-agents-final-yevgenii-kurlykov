"""Load and validate the scenario set (scenarios.json, the one reviewable data file)."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import TypeAdapter

from deskpilot.evaluation.models import Scenario

SCENARIOS_PATH = Path(__file__).with_name("scenarios.json")


def load_scenarios(path: Path = SCENARIOS_PATH, only: list[str] | None = None) -> list[Scenario]:
    """All scenarios, or only the given ids (in file order). Unknown ids are an error."""
    data = json.loads(path.read_text(encoding="utf-8"))
    scenarios = TypeAdapter(list[Scenario]).validate_python(data)
    ids = [s.id for s in scenarios]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate scenario ids")
    if only:
        unknown = sorted(set(only) - set(ids))
        if unknown:
            raise ValueError(f"unknown scenario ids: {', '.join(unknown)}")
        scenarios = [s for s in scenarios if s.id in set(only)]
    return scenarios
