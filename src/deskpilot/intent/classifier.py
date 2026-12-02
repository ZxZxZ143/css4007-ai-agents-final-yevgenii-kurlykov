"""Pure-Python inference for the app-intent classifier (TF-IDF + logistic regression).

The model JSON is exported by ``ml/intent/train_classifier.py``; features and validation helpers
are shared with the pre-filter classifier. The classifier only proposes an intent; the router
still resolves the app itself and the action gate decides.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from pathlib import Path
from typing import Any, Final

from rapidfuzz import fuzz, process

from deskpilot.prefilter.classifier import (
    ClassifierModelError,
    _number,
    _reject_constant,
    _require,
    _Vectorizer,
    preprocess,
)

FORMAT_VERSION: Final = 1
MAX_MODEL_BYTES: Final = 500 * 1024
MAX_INPUT_CHARS: Final = 200
CLASSES: Final = ("close_app", "focus_app", "open_app", "other")
MIN_PROBABILITY: Final = 0.90
MIN_MARGIN: Final = 0.30
TYPO_MIN_LEN: Final = 4
TYPO_CUTOFF: Final = 80
_WORD: Final = re.compile(r"(?u)\b\w\w+\b")

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class IntentResult:
    label: str
    probs: Mapping[str, float]
    unknown: tuple[str, ...] = ()

    def accepted(self) -> bool:
        """A non-"other" label that is confident, clearly ahead and made of known words only."""
        ranked = sorted(self.probs.values(), reverse=True)
        top = self.probs[self.label]
        return (
            self.label != "other"
            and not self.unknown
            and top >= MIN_PROBABILITY
            and top - ranked[1] >= MIN_MARGIN
        )


class IntentClassifier:
    def __init__(
        self, vectorizers: list[_Vectorizer], coef: list[list[float]], intercept: list[float]
    ) -> None:
        self._vectorizers = vectorizers
        self._coef = coef
        self._intercept = intercept
        self._known = {
            term
            for vec in vectorizers
            if vec.analyzer == "word"
            for term in vec.index
            if " " not in term
        }
        self._vocabulary = [term for term in self._known if len(term) >= TYPO_MIN_LEN]

    @classmethod
    def load(cls, path: Path | None = None) -> IntentClassifier:
        """Load and validate a model file; fail closed on anything malformed."""
        try:
            if path is None:
                raw = (resources.files("deskpilot.intent") / "model" / "intent.json").read_bytes()
            else:
                if path.stat().st_size > MAX_MODEL_BYTES:
                    raise ClassifierModelError("model file is too large")
                raw = path.read_bytes()
            if len(raw) > MAX_MODEL_BYTES:
                raise ClassifierModelError("model file is too large")
            data = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
            return cls._from_dict(data)
        except ClassifierModelError:
            raise
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            MemoryError,
            RecursionError,
        ) as exc:
            raise ClassifierModelError(f"cannot load intent model: {exc!r}") from exc

    @classmethod
    def _from_dict(cls, data: Any) -> IntentClassifier:
        _require(isinstance(data, dict), "model root must be an object")
        _require(
            type(data.get("format_version")) is int and data["format_version"] == FORMAT_VERSION,
            "unsupported format_version",
        )
        _require(tuple(data["classes"]) == CLASSES, "unexpected classes")
        vectorizers: list[_Vectorizer] = []
        offset = 0
        for spec in data["vectorizers"]:
            terms = spec["terms"]
            idf = [_number(v) for v in spec["idf"]]
            _require(len(terms) == len(idf) > 0, "terms and idf lengths differ")
            _require(all(isinstance(t, str) for t in terms), "terms must be strings")
            _require(all(v > 0.0 for v in idf), "idf must be positive")
            _require(spec["analyzer"] in ("word", "char_wb"), "unknown analyzer")
            low, high = spec["ngram_range"]
            _require(type(low) is int and type(high) is int, "ngram bounds must be integers")
            _require(1 <= low <= high <= 8, "bad ngram_range")
            index = {t: i for i, t in enumerate(terms)}
            _require(len(index) == len(terms), "duplicate terms")
            vectorizers.append(
                _Vectorizer(spec["analyzer"], (low, high), index, tuple(idf), offset)
            )
            offset += len(terms)
        coef = [[_number(w) for w in row] for row in data["coef"]]
        intercept = [_number(b) for b in data["intercept"]]
        _require(len(coef) == len(CLASSES) == len(intercept), "coef shape mismatch")
        _require(all(len(row) == offset for row in coef), "coef width != feature count")
        return cls(vectorizers, coef, intercept)

    def classify(self, masked_text: str) -> IntentResult:
        """Classify a goal whose app mention is already replaced by the placeholder."""
        clean = preprocess(masked_text[:MAX_INPUT_CHARS])
        features: dict[int, float] = {}
        for vec in self._vectorizers:
            features.update(vec.features(clean))
        scores = [
            b + sum(w * row[i] for i, w in features.items())
            for row, b in zip(self._coef, self._intercept, strict=True)
        ]
        peak = max(scores)
        exps = [math.exp(s - peak) for s in scores]
        total = sum(exps)
        probs = {c: e / total for c, e in zip(CLASSES, exps, strict=True)}
        label = max(probs, key=probs.__getitem__)
        return IntentResult(label=label, probs=probs, unknown=self._unknown_words(clean))

    def _unknown_words(self, clean: str) -> tuple[str, ...]:
        """Words the model never saw and that are no close typo of a known word.

        A request with extra, unseen context ("... in the downloads folder") must not be acted
        on from a verb-only guess.
        """
        unknown = []
        for word in _WORD.findall(clean):
            if word in self._known:
                continue
            near = (
                len(word) >= TYPO_MIN_LEN
                and process.extractOne(
                    word, self._vocabulary, scorer=fuzz.ratio, score_cutoff=TYPO_CUTOFF
                )
                is not None
            )
            if not near:
                unknown.append(word)
        return tuple(unknown)


@lru_cache(maxsize=1)
def load_default() -> IntentClassifier | None:
    """The packaged model, loaded once. None disables the fallback (requests go to the model)."""
    try:
        return IntentClassifier.load()
    except ClassifierModelError as exc:
        _log.warning("intent fallback disabled: %s", exc)
        return None
