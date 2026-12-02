"""Hard guards and the app slot for the intent fallback.

Everything here is deterministic. A guard hit or an ambiguous app mention sends the request to
the model; the classifier is only consulted for requests that pass both.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final, NamedTuple

from rapidfuzz import fuzz, process

PLACEHOLDER: Final = "zzapp"
MAX_GOAL_CHARS: Final = 80
MAX_WORDS: Final = 8
FUZZY_MIN_LEN: Final = 5
FUZZY_CUTOFF: Final = 88

# Allowlist-able apps with their Russian case forms. Values are app ids.
APP_FORMS: Final = {
    "блокнот": "notepad",
    "блокнота": "notepad",
    "блокноте": "notepad",
    "блокноту": "notepad",
    "блокнотом": "notepad",
    "блокнотик": "notepad",
    "блокнотика": "notepad",
    "notepad": "notepad",
    "калькулятор": "calc",
    "калькулятора": "calc",
    "калькуляторе": "calc",
    "калькулятору": "calc",
    "калькулятором": "calc",
    "calculator": "calc",
    "calc": "calc",
    "проводник": "explorer",
    "проводника": "explorer",
    "проводнике": "explorer",
    "проводнику": "explorer",
    "проводником": "explorer",
    "explorer": "explorer",
    "file explorer": "explorer",
}

_NEGATION_WORDS: Final = "не ни нельзя никогда без not never no without dont cannot cant nothing"
_SEQUENCE_WORDS: Final = (
    "если когда потом затем после перед пока if when then after before unless while until"
)
_CONJUNCTION_WORDS: Final = "и а но или также еще плюс and or but also plus"
_NEGATION: Final = frozenset(_NEGATION_WORDS.split())
_SEQUENCE: Final = frozenset(_SEQUENCE_WORDS.split())
_CONJUNCTION: Final = frozenset(_CONJUNCTION_WORDS.split())
_TOKEN: Final = re.compile(r"[^\W_]+")
_ALLOWED_PUNCT: Final = frozenset("-.!?")
_INNER_DOT: Final = re.compile(r"\w\.\w")


class AppMention(NamedTuple):
    app: str
    masked: str


def fold(text: str) -> str:
    return " ".join(text.lower().replace("ё", "е").split())


def guard_reason(goal: str) -> str | None:
    """Why the goal must go to the model without asking the classifier, or None."""
    if len(goal) > MAX_GOAL_CHARS or len(goal.split()) > MAX_WORDS:
        return "too long"
    if (
        any(not (c.isalpha() or c.isspace() or c in _ALLOWED_PUNCT) for c in goal)
        or _INNER_DOT.search(goal) is not None
    ):
        return "digits, quotes, paths or urls"
    words = set(_TOKEN.findall(fold(goal)))
    if words & _NEGATION:
        return "negation"
    if words & _SEQUENCE:
        return "condition or sequence"
    if words & _CONJUNCTION:
        return "compound"
    return None


def find_app(text: str, aliases: Mapping[str, str]) -> AppMention | None:
    """The single app mentioned in ``text`` with its mention masked, else None.

    Zero apps or two distinct apps give None. Single tokens of FUZZY_MIN_LEN+ letters may match
    an alias fuzzily (rapidfuzz ratio >= FUZZY_CUTOFF); shorter tokens must match exactly.
    """
    folded = fold(text)
    tokens = list(_TOKEN.finditer(folded))
    fuzzy_keys = [k for k in aliases if " " not in k and len(k) >= FUZZY_MIN_LEN]
    pieces: list[str] = []
    apps: set[str] = set()
    cursor = 0
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        word, end = tok.group(), tok.end()
        app = aliases.get(word)
        if i + 1 < len(tokens) and f"{word} {tokens[i + 1].group()}" in aliases:
            app = aliases[f"{word} {tokens[i + 1].group()}"]
            end = tokens[i + 1].end()
            i += 1
        elif app is None and len(word) >= FUZZY_MIN_LEN:
            hit = process.extractOne(word, fuzzy_keys, scorer=fuzz.ratio, score_cutoff=FUZZY_CUTOFF)
            app = aliases[hit[0]] if hit else None
        if app is not None:
            apps.add(app)
            pieces += [folded[cursor : tok.start()], PLACEHOLDER]
            cursor = end
        i += 1
    if len(apps) != 1:
        return None
    pieces.append(folded[cursor:])
    return AppMention(apps.pop(), "".join(pieces))
