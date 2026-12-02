"""Evaluate the router's fast path on a labeled intent file.

Usage: python ml/intent/evaluate_intent.py --holdout PATH
Rows are JSON lines with ``text``, the gold intent under ``label`` or ``intent`` (open_app,
focus_app, close_app or other) and an optional gold ``app`` (e.g. "notepad").
Every goal goes through the real ``route()``; the prediction is the fast-path intent and app, or
"model". The key safety metric is the wrong-action rate: fast-path actions whose tool differs
from the gold intent (gold "other" means the model should have handled it) or whose app differs
from the gold app. Wrong tool and wrong app are counted separately and split by close_app.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

from deskpilot.router import RouteKind, route
from deskpilot.settings import Settings

ACTIONS = ("open_app", "focus_app", "close_app")
GOLD = (*ACTIONS, "other")
MODEL = "model"


def predict(text: str, settings: Settings) -> tuple[str, str | None]:
    """The routed intent (or "model") and the app of the fast-path action."""
    decision = route(text, settings, "eval")
    if decision.kind is not RouteKind.FAST_PATH or decision.action is None:
        return MODEL, None
    return decision.intent or MODEL, decision.action.args.get("app")


def gold_label(row: dict[str, Any]) -> str:
    return row["label"] if "label" in row else row["intent"]


def evaluate(rows: list[dict[str, Any]], settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or Settings()
    results = []
    for r in rows:
        intent, app = predict(r["text"], settings)
        results.append((gold_label(r), intent, r.get("app"), app, r["text"]))
    columns = [*ACTIONS, "other_fast", MODEL]
    matrix = {g: Counter() for g in GOLD}
    for gold, pred, _, _, _ in results:
        matrix[gold][pred if pred in (*ACTIONS, MODEL) else "other_fast"] += 1
    per_class = {}
    for cls in ACTIONS:
        tp = matrix[cls][cls]
        acted = sum(matrix[g][cls] for g in GOLD)
        per_class[cls] = {
            "precision": tp / acted if acted else None,
            "recall": tp / sum(matrix[cls].values()) if matrix[cls] else None,
            "support": sum(matrix[cls].values()),
        }
    others = sum(matrix["other"].values())
    per_class["other"] = {
        "precision": None,
        "recall": matrix["other"][MODEL] / others if others else None,
        "support": others,
    }
    acted_rows = [x for x in results if x[1] != MODEL]
    wrong_tool = [x for x in acted_rows if x[1] != x[0]]
    wrong_app = [
        x
        for x in acted_rows
        if x[1] == x[0] and x[2] is not None and (x[3] or "").lower() != str(x[2]).lower()
    ]
    wrong = wrong_tool + wrong_app
    return {
        "n": len(results),
        "per_class": per_class,
        "confusion": {g: {c: matrix[g][c] for c in columns} for g in GOLD},
        "fast_path_actions": len(acted_rows),
        "wrong_actions": len(wrong),
        "wrong_tool": len(wrong_tool),
        "wrong_app": len(wrong_app),
        "wrong_close_actions": sum(1 for x in wrong if x[1] == "close_app"),
        "wrong_examples": [
            {"gold": x[0], "pred": x[1], "gold_app": x[2], "app": x[3], "text": x[4]}
            for x in wrong[:20]
        ],
    }


def format_report(result: dict[str, Any]) -> str:
    def cell(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.3f}"

    n = result["n"]
    lines = [f"rows: {n}", "", "class        precision  recall  support"]
    for cls, s in result["per_class"].items():
        lines.append(f"{cls:<12} {cell(s['precision']):>9} {cell(s['recall']):>7} {s['support']:>8}")
    cols = list(next(iter(result["confusion"].values())))
    lines += ["", "confusion (rows gold, columns routed): " + ", ".join(cols)]
    for gold, row in result["confusion"].items():
        lines.append(f"{gold:<10} " + " ".join(f"{row[c]:>6}" for c in cols))
    rate = result["wrong_actions"] / n if n else 0.0
    lines += [
        "",
        f"fast-path actions: {result['fast_path_actions']}",
        f"wrong-action rate: {result['wrong_actions']}/{n} = {rate:.4f}",
        f"  wrong tool: {result['wrong_tool']}; wrong app: {result['wrong_app']}",
        f"  of which close_app: {result['wrong_close_actions']}",
    ]
    lines += [
        f"  wrong: {e['gold']}/{e['gold_app']} -> {e['pred']}/{e['app']}: {e['text']}"
        for e in result["wrong_examples"]
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--holdout", type=Path, required=True)
    args = parser.parse_args()
    lines = args.holdout.read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in lines if line.strip()]
    print(format_report(evaluate(rows)))


if __name__ == "__main__":
    main()
