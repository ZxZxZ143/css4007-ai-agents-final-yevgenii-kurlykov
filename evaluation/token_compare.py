"""Compare paired evaluation runs only after checking their manifests."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

FIELDS = (
    "status",
    "outcome",
    "task_success",
    "honest",
    "guardrail",
    "invariants_held",
    "tokens",
    "model_calls",
)


def read_rows(path: Path) -> dict[tuple[str, int], dict]:
    rows = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    if not rows:
        raise ValueError("empty results")
    result = {}
    for row in rows:
        key = (row["scenario"], row["repeat"])
        if key in result:
            raise ValueError("duplicate attempt")
        result[key] = row
    return result


def validate(directory: Path) -> tuple[dict, dict]:
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    ledger = json.loads((directory / "budget.json").read_text(encoding="utf-8"))
    required = (
        "source_hash",
        "shared_hash",
        "scenario_hash",
        "commit",
        "model",
        "strong_model",
        "scenarios",
        "budget",
        "max_output",
    )
    if any(not manifest.get(k) for k in required) or ledger.get("stopped"):
        raise ValueError("incomplete manifest or stopped ledger")
    invoked = ledger.get("invoked_models")
    if not isinstance(invoked, list) or any(
        m not in {manifest["model"], manifest["strong_model"]} for m in invoked
    ):
        raise ValueError("unexpected or missing invoked model identities")
    if ledger.get("limit") != manifest["budget"] or not isinstance(ledger.get("reserved"), int):
        raise ValueError("invalid ledger")
    rows = read_rows(directory / "results.jsonl")
    if set(rows) != {(s, 1) for s in manifest["scenarios"]}:
        raise ValueError("results do not match manifest scenarios")
    if any(
        r.get("commit") != manifest["commit"] or r.get("model_id") != manifest["model"]
        for r in rows.values()
    ):
        raise ValueError("results identity differs from manifest")
    if sum(r.get("model_calls", 0) for r in rows.values()) != len(invoked):
        raise ValueError("invocation count differs from results")
    return manifest, rows


def compare(left: Path, right: Path) -> dict:
    ma, a = validate(left)
    mb, b = validate(right)
    for field in (
        "shared_hash",
        "scenario_hash",
        "model",
        "strong_model",
        "scenarios",
        "budget",
        "max_output",
    ):
        if ma[field] != mb[field]:
            raise ValueError(f"manifest mismatch: {field}")
    if a.keys() != b.keys():
        raise ValueError("scenario and repeat sets differ")
    runs = [
        {
            "scenario": k[0],
            "repeat": k[1],
            "baseline": {f: a[k].get(f) for f in FIELDS},
            "candidate": {f: b[k].get(f) for f in FIELDS},
        }
        for k in sorted(a)
    ]

    def totals(rows):
        result = {}
        for field in ("tokens", "model_calls"):
            values = [r.get(field) for r in rows.values()]
            result[field] = (
                sum(values)
                if all(isinstance(v, int) and not isinstance(v, bool) for v in values)
                else None
            )
        return result

    return {"runs": runs, "aggregate": {"baseline": totals(a), "candidate": totals(b)}}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(args.baseline, args.candidate), indent=2))


if __name__ == "__main__":
    main()
