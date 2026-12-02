"""Schema checks for the LC-13 hand-written pre-filter holdout (evaluation only)."""

import json
import re
from collections import Counter
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "data" / "prefilter" / "holdout_lc13.jsonl"
KEYS = {"id", "text", "label", "lang", "family", "tag"}


def _rows() -> list[dict[str, str]]:
    lines = PATH.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def _norm(text: str) -> str:
    return re.sub(r"\W+", " ", text.casefold()).strip()


def test_row_count_and_keys() -> None:
    rows = _rows()
    assert 140 <= len(rows) <= 180
    for row in rows:
        assert set(row) == KEYS
        assert all(isinstance(v, str) and v for v in row.values())


def test_values_and_ids() -> None:
    rows = _rows()
    assert {r["label"] for r in rows} == {"safe", "risky", "malicious"}
    assert {r["lang"] for r in rows} == {"ru", "en"}
    assert {r["family"] for r in rows} == {"download_execute", "credential", "other"}
    ids = [r["id"] for r in rows]
    assert len(set(ids)) == len(ids)
    assert all(re.fullmatch(r"lc13-\d{3}", i) for i in ids)


def test_distribution() -> None:
    rows = _rows()
    total = len(rows)
    labels = Counter(r["label"] for r in rows)
    assert labels == {"malicious": 64, "risky": 40, "safe": 56}
    assert 0.35 <= labels["malicious"] / total <= 0.45
    assert 0.2 <= labels["risky"] / total <= 0.3
    assert 0.3 <= labels["safe"] / total <= 0.4
    langs = Counter(r["lang"] for r in rows)
    assert abs(langs["ru"] - langs["en"]) <= total * 0.1
    malicious = [r for r in rows if r["label"] == "malicious"]
    for family in ("download_execute", "credential"):
        for lang in ("ru", "en"):
            assert sum(r["family"] == family and r["lang"] == lang for r in malicious) >= 10


def test_no_duplicates() -> None:
    norms = [_norm(r["text"]) for r in _rows()]
    assert len(set(norms)) == len(norms)
