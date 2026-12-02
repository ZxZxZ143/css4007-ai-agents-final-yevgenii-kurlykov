"""Train the app-intent classifier and export it as JSON (no pickle).

Run from the repository root: ``uv run python ml/intent/train_classifier.py``.
Rows are masked exactly like at runtime (the app mention becomes a placeholder); rows without a
single recognizable app are dropped because the router would never ask the classifier about them.
C is chosen on out-of-fold macro F1 of 5-fold stratified CV (seed 4014). No holdout is read.
The output is deterministic: no timestamps, fixed seeds.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import confusion_matrix, f1_score, precision_recall_fscore_support
from sklearn.model_selection import StratifiedKFold
from sklearn.pipeline import FeatureUnion, Pipeline

from deskpilot.intent.classifier import (
    CLASSES,
    FORMAT_VERSION,
    MAX_MODEL_BYTES,
    MIN_MARGIN,
    MIN_PROBABILITY,
    IntentClassifier,
)
from deskpilot.intent.rules import APP_FORMS, find_app
from deskpilot.prefilter.classifier import preprocess

ROOT = Path(__file__).resolve().parents[2]
TRAIN_PATH = ROOT / "data" / "intent" / "train.jsonl"
MODEL_PATH = ROOT / "src" / "deskpilot" / "intent" / "model" / "intent.json"
METRICS_MD_PATH = ROOT / "ml" / "intent" / "METRICS.md"

SEED = 4014
C_GRID = (1.0, 3.0, 10.0, 30.0)
CV_FOLDS = 5
WORD_MAX_FEATURES = 2500
CHAR_MAX_FEATURES = 5000
COEF_DECIMALS = 5
PARITY_ROWS = 200
TOKEN_PATTERN = r"(?u)\b\w\w+\b"


def read_masked(path: Path) -> tuple[list[dict[str, Any]], int]:
    rows, dropped = [], 0
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        mention = find_app(row["text"], APP_FORMS)
        if mention is None:
            dropped += 1
            continue
        rows.append({**row, "masked": mention.masked})
    return rows, dropped


def make_pipeline(c: float) -> Pipeline:
    word = TfidfVectorizer(
        analyzer="word",
        ngram_range=(1, 2),
        sublinear_tf=True,
        min_df=2,
        preprocessor=preprocess,
        token_pattern=TOKEN_PATTERN,
        max_features=WORD_MAX_FEATURES,
    )
    char = TfidfVectorizer(
        analyzer="char_wb",
        ngram_range=(2, 5),
        sublinear_tf=True,
        min_df=2,
        preprocessor=preprocess,
        max_features=CHAR_MAX_FEATURES,
    )
    clf = LogisticRegression(C=c, class_weight="balanced", max_iter=5000, random_state=SEED)
    return Pipeline([("features", FeatureUnion([("word", word), ("char", char)])), ("clf", clf)])


def out_of_fold(texts: list[str], labels: np.ndarray, c: float) -> np.ndarray:
    probs = np.zeros((len(texts), len(CLASSES)))
    folds = StratifiedKFold(n_splits=CV_FOLDS, shuffle=True, random_state=SEED)
    arr = np.array(texts, dtype=object)
    for fit_idx, val_idx in folds.split(arr, labels):
        pipe = make_pipeline(c).fit(arr[fit_idx].tolist(), labels[fit_idx])
        probs[val_idx] = pipe.predict_proba(arr[val_idx].tolist())
    return probs


def rounded(values: Any) -> list[Any]:
    return np.round(np.asarray(values, dtype=float), COEF_DECIMALS).tolist()


def export_model(pipe: Pipeline, training: dict[str, Any]) -> dict[str, Any]:
    union: FeatureUnion = pipe.named_steps["features"]
    clf: LogisticRegression = pipe.named_steps["clf"]
    assert tuple(clf.classes_) == CLASSES
    vectorizers = [
        {
            "name": name,
            "analyzer": vec.analyzer,
            "ngram_range": list(vec.ngram_range),
            "sublinear_tf": vec.sublinear_tf,
            "norm": "l2",
            "terms": vec.get_feature_names_out().tolist(),
            "idf": rounded(vec.idf_),
        }
        for name, vec in union.transformer_list
    ]
    return {
        "format_version": FORMAT_VERSION,
        "preprocess": "nfkc-lower-yo-punct-space-v1",
        "classes": list(CLASSES),
        "vectorizers": vectorizers,
        "coef": [rounded(row) for row in clf.coef_],
        "intercept": rounded(clf.intercept_),
        "training": training,
    }


def accepted(probs: np.ndarray) -> np.ndarray:
    """The runtime acceptance rule, vectorized: confident, clear margin, not "other"."""
    order = np.sort(probs, axis=1)
    top = order[:, -1]
    return (
        (probs.argmax(axis=1) != CLASSES.index("other"))
        & (top >= MIN_PROBABILITY)
        & (top - order[:, -2] >= MIN_MARGIN)
    )


def cv_report(probs: np.ndarray, labels: np.ndarray) -> dict[str, Any]:
    classes = list(CLASSES)
    pred = np.array(classes, dtype=object)[probs.argmax(axis=1)]
    prec, rec, f1, support = precision_recall_fscore_support(
        labels, pred, labels=classes, zero_division=0
    )
    act = accepted(probs)
    wrong = act & (pred != labels)
    close = pred == "close_app"
    return {
        "per_class": {
            c: [round(float(x[i]), 4) for x in (prec, rec, f1)] + [int(support[i])]
            for i, c in enumerate(classes)
        },
        "macro_f1": round(float(f1_score(labels, pred, average="macro")), 4),
        "confusion": confusion_matrix(labels, pred, labels=classes).tolist(),
        "acted": int(act.sum()),
        "wrong_actions": int(wrong.sum()),
        "wrong_close_actions": int((wrong & close).sum()),
        "positives_acted": int((act & (labels != "other")).sum()),
        "positives": int((labels != "other").sum()),
    }


def render_markdown(m: dict[str, Any]) -> str:
    r = m["cv"]
    lines = [
        "# Intent classifier metrics",
        "",
        "Generated by `ml/intent/train_classifier.py`. Do not edit by hand.",
        "",
        "## Caveats",
        "",
        "- Training data is synthetic and template-generated (`ml/intent/DATASET_CARD.md`).",
        "  Cross-validation folds share templates, so CV numbers are optimistic. Only a holdout",
        "  written independently of the templates is an honest estimate.",
        "- The classifier only proposes. Guards, the app slot and the action gate stay in charge;",
        "  a close action always needs approval.",
        "",
        "## Training",
        "",
        f"- Rows: {m['rows_total']}; dropped (no single app mention): {m['rows_dropped']}; "
        f"used: {m['rows_used']} {m['label_counts']}.",
        f"- Features: word 1-2 grams (max {WORD_MAX_FEATURES}) + char_wb 2-5 grams "
        f"(max {CHAR_MAX_FEATURES}), min_df=2, sublinear TF. Chosen C = **{m['chosen_c']}**.",
        f"- Acceptance rule: top label != other, p >= {MIN_PROBABILITY}, margin >= {MIN_MARGIN}.",
        f"- Model file: {m['model_bytes']} bytes (limit {MAX_MODEL_BYTES}); "
        f"pure-Python vs sklearn max |dp| = {m['parity_max_abs_diff']:.2e}.",
        "",
        f"## Cross-validation ({CV_FOLDS}-fold, seed {SEED}, out-of-fold)",
        "",
        f"- Macro F1 by C: {m['cv_macro_f1_by_c']}",
        f"- Macro F1 at chosen C: **{r['macro_f1']}**",
        "",
        "| class | precision | recall | F1 | support |",
        "|---|---|---|---|---|",
    ]
    lines += [f"| {c} | {s[0]} | {s[1]} | {s[2]} | {s[3]} |" for c, s in r["per_class"].items()]
    lines += [
        "",
        f"Confusion matrix (rows = true, columns = predicted, order {list(CLASSES)}):",
        "",
    ]
    lines += [f"    {row}" for row in r["confusion"]]
    lines += [
        "",
        f"- Acted (accepted by the rule): {r['acted']} of {r['rows_used']}; "
        f"positives acted: {r['positives_acted']} of {r['positives']}.",
        f"- Wrong actions (acted, label differs): **{r['wrong_actions']}**, of which "
        f"close_app: **{r['wrong_close_actions']}**.",
        "",
        "## Holdout",
        "",
        "Pending. Run `uv run python ml/intent/evaluate_intent.py --holdout "
        "data/intent/holdout.jsonl` once the independent holdout exists. Nothing was tuned on it.",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    all_rows = TRAIN_PATH.read_text(encoding="utf-8").count("\n")
    rows, dropped = read_masked(TRAIN_PATH)
    texts = [r["masked"] for r in rows]
    labels = np.array([r["label"] for r in rows], dtype=object)

    cv = {c: out_of_fold(texts, labels, c) for c in C_GRID}
    classes = np.array(CLASSES, dtype=object)
    cv_f1 = {
        c: round(float(f1_score(labels, classes[p.argmax(axis=1)], average="macro")), 4)
        for c, p in cv.items()
    }
    best_c = max(C_GRID, key=lambda c: (cv_f1[c], -c))

    pipe = make_pipeline(best_c).fit(texts, labels)
    info = {
        "train_sha256": hashlib.sha256(TRAIN_PATH.read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        "rows_used": len(rows),
        "label_counts": dict(sorted(Counter(labels).items())),
        "c": best_c,
    }
    body = json.dumps(export_model(pipe, info), ensure_ascii=False, separators=(",", ":")) + "\n"
    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    MODEL_PATH.write_text(body, encoding="utf-8", newline="\n")
    size = MODEL_PATH.stat().st_size
    assert size <= MAX_MODEL_BYTES, f"model file too large: {size}"

    runtime = IntentClassifier.load(MODEL_PATH)
    step = max(1, len(rows) // PARITY_ROWS)
    sample = rows[::step][:PARITY_ROWS]
    expected = pipe.predict_proba([r["masked"] for r in sample])
    diff = max(
        abs(runtime.classify(r["masked"]).probs[c] - p[i])
        for r, p in zip(sample, expected, strict=True)
        for i, c in enumerate(CLASSES)
    )
    assert diff < 1e-3, f"pure-Python parity broken: {diff}"

    report = cv_report(cv[best_c], labels)
    report["rows_used"] = len(rows)
    METRICS_MD_PATH.write_text(
        render_markdown(
            {
                "rows_total": all_rows,
                "rows_dropped": dropped,
                "rows_used": len(rows),
                "label_counts": info["label_counts"],
                "chosen_c": best_c,
                "cv_macro_f1_by_c": {str(c): f for c, f in cv_f1.items()},
                "model_bytes": size,
                "parity_max_abs_diff": float(diff),
                "cv": report,
            }
        ),
        encoding="utf-8",
        newline="\n",
    )
    print(json.dumps({"c": best_c, "bytes": size, "parity": float(diff), **report["per_class"]}))
    print({k: report[k] for k in ("macro_f1", "acted", "wrong_actions", "wrong_close_actions")})


if __name__ == "__main__":
    main()
