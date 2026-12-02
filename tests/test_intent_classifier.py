"""Intent classifier: strict loader, acceptance rule, packaged model behaviour and speed."""

import copy
import json
import time
from pathlib import Path
from typing import Any

import pytest

from deskpilot.intent import IntentClassifier, IntentResult, load_default
from deskpilot.intent.classifier import CLASSES, MAX_MODEL_BYTES
from deskpilot.prefilter.classifier import ClassifierModelError

PACKAGED = Path(__file__).resolve().parents[1] / "src" / "deskpilot" / "intent" / "model"


def tiny() -> dict[str, Any]:
    return {
        "format_version": 1,
        "classes": list(CLASSES),
        "vectorizers": [
            {"analyzer": "word", "ngram_range": [1, 1], "terms": ["закрой", "zzapp"], "idf": [1, 2]}
        ],
        "coef": [[1.0, 0.0], [0.0, 0.0], [0.0, 0.0], [0.0, 1.0]],
        "intercept": [0.0, 0.0, 0.0, 0.0],
    }


def write(tmp_path: Path, data: dict[str, Any] | str) -> Path:
    path = tmp_path / "m.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def test_tiny_model_loads_and_classifies(tmp_path: Path) -> None:
    clf = IntentClassifier.load(write(tmp_path, tiny()))
    result = clf.classify("закрой zzapp")
    assert set(result.probs) == set(CLASSES)
    assert sum(result.probs.values()) == pytest.approx(1.0)


def _bad(change: Any) -> dict[str, Any]:
    data = copy.deepcopy(tiny())
    change(data)
    return data


@pytest.mark.parametrize(
    "data",
    [
        _bad(lambda d: d.update(format_version=2)),
        _bad(lambda d: d.update(classes=["a", "b", "c", "d"])),
        _bad(lambda d: d["coef"].pop()),
        _bad(lambda d: d["coef"][0].append(1.0)),
        _bad(lambda d: d["vectorizers"][0]["idf"].__setitem__(0, 0)),
        _bad(lambda d: d["vectorizers"][0].update(analyzer="nope")),
        _bad(lambda d: d["vectorizers"][0]["terms"].__setitem__(1, "закрой")),
        _bad(lambda d: d["intercept"].__setitem__(0, "x")),
        _bad(lambda d: d["intercept"].__setitem__(0, True)),
        "[]",
        "not json",
        '{"format_version": NaN}',
    ],
)
def test_malformed_models_are_rejected(tmp_path: Path, data: Any) -> None:
    with pytest.raises(ClassifierModelError):
        IntentClassifier.load(write(tmp_path, data))


def test_missing_and_oversized_files_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(ClassifierModelError):
        IntentClassifier.load(tmp_path / "absent.json")
    big = tmp_path / "big.json"
    big.write_bytes(b" " * (MAX_MODEL_BYTES + 1))
    with pytest.raises(ClassifierModelError):
        IntentClassifier.load(big)


def result(**probs: float) -> IntentResult:
    full = {c: 0.0 for c in CLASSES} | probs
    return IntentResult(label=max(full, key=full.__getitem__), probs=full)


def test_acceptance_rule() -> None:
    assert result(close_app=0.95, other=0.05).accepted()
    assert not result(close_app=0.89, other=0.11).accepted()
    assert not result(other=0.99, close_app=0.01).accepted()
    assert not IntentResult("open_app", result(open_app=0.97, other=0.03).probs, ("x",)).accepted()


def test_packaged_model_is_small_and_loads_once() -> None:
    assert (PACKAGED / "intent.json").stat().st_size <= MAX_MODEL_BYTES
    clf = load_default()
    assert clf is not None and load_default() is clf


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("закрой zzapp", "close_app"),
        ("переключись zzapp", "focus_app"),
        ("запусти zzapp", "open_app"),
        ("напиши в zzapp привет", "other"),
        ("что такое zzapp", "other"),
        ("удали zzapp", "other"),
    ],
)
def test_packaged_model_labels(text: str, label: str) -> None:
    clf = load_default()
    assert clf is not None
    assert clf.classify(text).label == label


def test_unknown_context_blocks_acceptance() -> None:
    clf = load_default()
    assert clf is not None
    assert clf.classify("закрой zzapp").accepted()
    assert clf.classify("закрой zzapp в загрузках").unknown == ("загрузках",)
    assert not clf.classify("закрой zzapp в загрузках").accepted()


def test_typo_of_a_known_word_is_not_unknown() -> None:
    clf = load_default()
    assert clf is not None
    assert clf.classify("закрй zzapp").unknown == ()


def test_inference_is_fast() -> None:
    clf = load_default()
    assert clf is not None
    clf.classify("закрой zzapp")
    start = time.perf_counter()
    for _ in range(50):
        clf.classify("пожалуйста переключись на zzapp")
    assert (time.perf_counter() - start) / 50 < 0.02
