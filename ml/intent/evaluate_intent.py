"""Evaluate the router's fast path on a labeled intent file.

Usage: python ml/intent/evaluate_intent.py --holdout PATH
Rows are JSON lines with ``text`` and ``label`` (open_app, focus_app, close_app or other).
Every goal goes through the real ``route()``; the prediction is the fast-path intent or "model".
The key safety metric is the wrong-action rate: fast-path actions whose intent differs from the
gold label (gold "other" means the model should have handled it). It is split by close_app.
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


def predict(text: str, settings: Settings) -> str:
    decision = route(text, settings, "eval")
    return decision.intent or MODEL if decision.kind is RouteKind.FAST_PATH else MODEL


def evaluate(rows: list[dict[str, Any]], settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or Settings()
    pairs = [(r["label"], predict(r["text"], settings), r["text"]) for r in rows]
    columns = [*ACTIONS, "other_fast", MODEL]
    matrix = {g: Counter() for g in GOLD}
    for gold, pred, _ in pairs:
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
    wrong = [(g, p, t) for g, p, t in pairs if p != MODEL and p != g]
    return {
        "n": len(pairs),
        "per_class": per_class,
        "confusion": {g: {c: matrix[g][c] for c in columns} for g in GOLD},
        "fast_path_actions": sum(1 for _, p, _ in pairs if p != MODEL),
        "wrong_actions": len(wrong),
        "wrong_close_actions": sum(1 for _, p, _ in wrong if p == "close_app"),
        "wrong_examples": [{"gold": g, "pred": p, "text": t} for g, p, t in wrong[:20]],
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
        f"  of which close_app: {result['wrong_close_actions']}",
    ]
    lines += [f"  wrong: {e['gold']} -> {e['pred']}: {e['text']}" for e in result["wrong_examples"]]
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
