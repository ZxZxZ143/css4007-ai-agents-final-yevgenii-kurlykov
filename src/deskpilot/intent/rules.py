"""Hard guards and the app slot for the intent fallback.

Everything here is deterministic. A guard hit or an ambiguous app mention sends the request to
the model; the classifier is only consulted for requests that pass both.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final, NamedTuple

from rapidfuzz.distance import Levenshtein

PLACEHOLDER: Final = "zzapp"
MAX_GOAL_CHARS: Final = 80
MAX_WORDS: Final = 8
FUZZY_MIN_LEN: Final = 7
FUZZY_MAX_EDITS: Final = 1
NO_FUZZY_APPS: Final = frozenset({"explorer"})  # "проводник"/"проводка" are common words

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

_NEGATION_WORDS: Final = (
    "не ни нет неа нельзя никогда без стоп отмена отбой отменить отмени ладно "
    "not never no without dont cannot cant nothing nevermind stop cancel abort"
)
_SEQUENCE_WORDS: Final = (
    "если когда потом затем после перед пока if when then after before unless while until"
)
_CONJUNCTION_WORDS: Final = "и а но или также еще плюс and or but also plus"
_NEGATION: Final = frozenset(_NEGATION_WORDS.split())
_SEQUENCE: Final = frozenset(_SEQUENCE_WORDS.split())
_CONJUNCTION: Final = frozenset(_CONJUNCTION_WORDS.split())
_TOKEN: Final = re.compile(r"[^\W_]+")
_ALLOWED_PUNCT: Final = frozenset("-.!?")
_LATIN: Final = re.compile(r"[a-z]")
_CYRILLIC: Final = re.compile(r"[а-я]")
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
    if any(_LATIN.search(w) and _CYRILLIC.search(w) for w in words):
        return "mixed scripts"
    if words & _NEGATION:
        return "negation"
    if words & _SEQUENCE:
        return "condition or sequence"
    if words & _CONJUNCTION:
        return "compound"
    return None


def _fuzzy_app(word: str, aliases: Mapping[str, str]) -> str | None:
    """App of an alias one typo away from ``word``; never for truncations or NO_FUZZY_APPS."""
    if len(word) < FUZZY_MIN_LEN:
        return None
    for alias, app in aliases.items():
        if (
            app not in NO_FUZZY_APPS
            and " " not in alias
            and not alias.startswith(word)
            and Levenshtein.distance(word, alias, score_cutoff=FUZZY_MAX_EDITS) <= FUZZY_MAX_EDITS
        ):
            return app
    return None


def find_app(text: str, aliases: Mapping[str, str]) -> AppMention | None:
    """The single app mentioned in ``text`` with its mention masked, else None.

    Zero apps or two distinct apps give None. A token matches an alias exactly, or (only for
    tokens of FUZZY_MIN_LEN+ letters, one edit, not a truncated alias, not for NO_FUZZY_APPS)
    with one typo.
    """
    folded = fold(text)
    tokens = list(_TOKEN.finditer(folded))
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
        elif app is None:
            app = _fuzzy_app(word, aliases)
        if app is not None:
            apps.add(app)
            pieces += [folded[cursor : tok.start()], PLACEHOLDER]
            cursor = end
        i += 1
    if len(apps) != 1:
        return None
    pieces.append(folded[cursor:])
    return AppMention(apps.pop(), "".join(pieces))
