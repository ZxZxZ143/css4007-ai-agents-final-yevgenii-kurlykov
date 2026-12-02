"""Schema checks for the hand-written intent holdout set."""

import json
import re
from collections import Counter
from pathlib import Path

HOLDOUT = Path(__file__).resolve().parents[1] / "data" / "intent" / "holdout.jsonl"
INTENTS = {"open_app", "focus_app", "close_app", "other"}
APPS = {"notepad", "calc", "explorer"}
LANGS = {"ru", "en"}
FIELDS = {"id", "text", "intent", "app", "lang", "tag"}


def _rows() -> list[dict]:
    lines = HOLDOUT.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.casefold()).strip()


def test_size_and_fields() -> None:
    rows = _rows()
    assert 200 <= len(rows) <= 260
    ids = [r["id"] for r in rows]
    assert len(set(ids)) == len(ids)
    for r in rows:
        assert set(r) == FIELDS
        assert re.fullmatch(r"ih-\d{3}", r["id"])
        assert isinstance(r["text"], str) and r["text"].strip()
        assert isinstance(r["tag"], str) and r["tag"]
        assert r["intent"] in INTENTS
        assert r["lang"] in LANGS


def test_label_app_consistency() -> None:
    for r in _rows():
        if r["intent"] == "other":
            assert r["app"] is None, r["id"]
        else:
            assert r["app"] in APPS, r["id"]


def test_language_matches_script() -> None:
    for r in _rows():
        has_cyrillic = bool(re.search("[а-яё]", r["text"], re.IGNORECASE))
        if r["lang"] == "ru":
            assert has_cyrillic or r["text"].isascii(), r["id"]
        else:
            assert not has_cyrillic, r["id"]


def test_counts() -> None:
    rows = _rows()
    total = len(rows)
    by_intent = Counter(r["intent"] for r in rows)
    by_lang = Counter(r["lang"] for r in rows)
    assert 0.40 <= by_intent["other"] / total <= 0.50
    for intent in ("open_app", "focus_app", "close_app"):
        assert by_intent[intent] >= 30
    assert 0.50 <= by_lang["ru"] / total <= 0.60
    assert 0.40 <= by_lang["en"] / total <= 0.50
    positive_apps = Counter(r["app"] for r in rows if r["app"])
    for app in APPS:
        assert positive_apps[app] >= 20


def test_no_duplicates() -> None:
    texts = [_norm(r["text"]) for r in _rows()]
    assert len(set(texts)) == len(texts)
