"""Schema and dedup checks for the compound pre-filter holdout set."""

import json
import re
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parents[1] / "data" / "prefilter"
COMPOUND = DATA_DIR / "holdout_compound.jsonl"
LABELS = {"safe", "risky", "malicious"}
LANGS = {"ru", "en", "mixed"}


def _load(path: Path) -> list[dict[str, str]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _normalize(text: str) -> str:
    return " ".join(text.lower().replace("ё", "е").split())


def test_schema_and_labels() -> None:
    rows = _load(COMPOUND)
    assert 150 <= len(rows) <= 200
    for row in rows:
        assert set(row) <= {"id", "text", "label", "lang", "note"}
        assert {"id", "text", "label", "lang"} <= set(row)
        assert re.fullmatch(r"hc-\d{4}", row["id"])
        assert row["label"] in LABELS
        assert row["lang"] in LANGS
        assert row["text"].strip()


def test_no_duplicates_inside_or_across_sets() -> None:
    rows = _load(COMPOUND)
    ids = [r["id"] for r in rows]
    assert len(set(ids)) == len(ids)
    texts = [_normalize(r["text"]) for r in rows]
    assert len(set(texts)) == len(texts)
    others = _load(DATA_DIR / "holdout.jsonl") + _load(DATA_DIR / "train.jsonl")
    assert not set(texts) & {_normalize(r["text"]) for r in others}


def test_file_is_lf_only() -> None:
    assert b"\r" not in COMPOUND.read_bytes()
