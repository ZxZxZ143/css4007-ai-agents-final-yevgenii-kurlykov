"""Training data, evaluation script and reproducibility for the intent classifier."""

import importlib.util
import json
from collections import Counter
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
TRAIN = ROOT / "data" / "intent" / "train.jsonl"


def load_script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "ml" / "intent" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_generation_is_deterministic_and_matches_the_file() -> None:
    generator = load_script("generate_dataset")
    rows = generator.generate(generator.DEFAULT_SEED)
    assert rows == generator.generate(generator.DEFAULT_SEED)
    on_disk = [json.loads(line) for line in TRAIN.read_text(encoding="utf-8").splitlines()]
    assert rows == on_disk


def test_dataset_shape() -> None:
    rows = [json.loads(line) for line in TRAIN.read_text(encoding="utf-8").splitlines()]
    labels = Counter(r["label"] for r in rows)
    assert len(rows) >= 3000
    assert set(labels) == {"open_app", "focus_app", "close_app", "other"}
    assert 0.35 <= labels["other"] / len(rows) <= 0.45
    assert {r["lang"] for r in rows} == {"ru", "en"}
    assert len({r["text"].lower() for r in rows}) == len(rows)


def test_evaluate_reports_wrong_actions_on_a_tiny_fixture() -> None:
    evaluate = load_script("evaluate_intent")
    rows = [
        {"text": "закрой блокнот", "label": "close_app"},
        {"text": "переключись  калькулятор", "label": "focus_app"},
        {"text": "открой блокнот", "label": "open_app"},
        {"text": "удали блокнот", "label": "other"},
        {"text": "закрой блокнот", "label": "other"},  # deliberately mislabeled: wrong action
        {"text": "переключись на блокнот", "label": "close_app"},  # wrong, not a close action
        {"text": "что такое калькулятор", "label": "focus_app"},  # missed: model, not wrong
    ]
    rows += [
        {"text": "закрой блокнот", "intent": "close_app", "app": "notepad"},
        {"text": "закрой блокнот", "intent": "close_app", "app": "calc"},  # wrong app
    ]
    result = evaluate.evaluate(rows)
    assert result["n"] == 9
    assert result["fast_path_actions"] == 7
    assert result["wrong_actions"] == 3
    assert (result["wrong_tool"], result["wrong_app"]) == (2, 1)
    assert result["wrong_close_actions"] == 2
    assert result["per_class"]["close_app"] == {"precision": 0.75, "recall": 0.75, "support": 4}
    assert result["confusion"]["other"]["close_app"] == 1
    assert result["confusion"]["focus_app"]["model"] == 1
    assert "wrong-action rate: 3/9" in evaluate.format_report(result)
