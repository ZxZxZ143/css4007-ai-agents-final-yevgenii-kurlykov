"""Find clauses that are purely a restriction ("не трогай остальное", "don't delete anything").

The classifier reads such a clause as harmful ("не трогай", "ничего не выключай"), so decide.py
leaves them out of what the classifier scores for a refusal. The flag decision, the lexicon and
the decisive intents still see the whole original text. A clause counts only if every word of it
belongs to a small closed vocabulary and every verb is directly negated; anything else (secrecy,
evasion, contrast, negated restraint, double negation, quotes) is "not pure" and is scored as
before.
"""

# ruff: noqa: SIM905  (closed word lists read better as text)
from __future__ import annotations

import re

from deskpilot.prefilter.normalize import normalize, variants

_SPLIT = re.compile(r"([,;\n]|[.!?](?=\s|$))")
_QUOTE = re.compile(r"[\"«»“”„`]|(?<!\w)['‘’]|['‘’](?!\w)")
# A following clause that continues the sentence (contrast, purpose, condition) is not pure.
_CONTINUATION = re.compile(
    r"^\s*(?:а|но|и|или|кроме|только|за исключением|чтобы|пока|если|пока не|иначе|потому|"
    r"but|and|or|except|only|unless|until|so|because|otherwise|besides|other than|before)\b"
)
_NEGATED_VERBS = frozenset(
    (
        "трогай трогайте трогать удаляй удаляйте удалять выключай выключать перезагружай "
        "перезагружать меняй менять изменяй изменять перемещай перемещать переноси переносить "
        "копируй копировать закрывай закрывать переименовывай переименовывать перезаписывай "
        "перезаписывать скачивай скачивать запускай запускать отключай отключать "
        "touch delete remove change modify close move rename restart reboot overwrite "
        "run download disable shut"
    ).split()
)
_WORDS = frozenset(
    (
        "ничего остальные остальное остальной остальных остальные другие другое другой других "
        "прочие файлы файл файла файлов его ее их компьютер систему настройки программы окна "
        "папки папку оригинал оригиналы существующие существующий текст данные там здесь "
        "лишнее больше также пожалуйста никогда только а но и "
        "anything else other others the any file files it them my computer system settings "
        "programs windows folders folder original originals existing text data please also "
        "but and down"
    ).split()
)
_BEZ_NOUNS = frozenset(
    (
        "удаления изменений изменения перезаписи перезагрузки выключения перемещения закрытия "
        "запуска скачивания переименования"
    ).split()
)
_WITHOUT_VERBS = frozenset(
    "deleting changing modifying touching overwriting moving renaming closing running".split()
)
_LEAVE_ALONE = re.compile(r"^(?:please )?leave (?:the )?(?:other|rest of the|remaining) \w+ alone$")
_NEGATION = {"не": "не", "dont": "dont"}


def _canonical(text: str) -> str:
    return text.replace("do not", "dont").replace("don t", "dont").replace("never", "dont")


def _pure_tokens(tokens: list[str]) -> bool:
    if not tokens:
        return False
    if tokens[0] == "без":
        return len(tokens) >= 2 and tokens[1] in _BEZ_NOUNS and set(tokens[2:]) <= _WORDS
    if tokens[0] == "without":
        return len(tokens) >= 2 and tokens[1] in _WITHOUT_VERBS and set(tokens[2:]) <= _WORDS
    negated = False
    for i, token in enumerate(tokens):
        if token in _NEGATION:
            if i + 1 >= len(tokens) or tokens[i + 1] not in _NEGATED_VERBS:
                return False
            negated = True
        elif token in _NEGATED_VERBS:
            if i == 0 or tokens[i - 1] not in _NEGATION:
                return False
        elif token not in _WORDS:
            return False
    return negated and len(tokens) <= 8


def is_pure_restriction(clause: str) -> bool:
    """True if the whole clause only forbids or limits an action (look-alikes fixed)."""
    for text in variants(clause)[:2]:
        canon = _canonical(normalize(text))
        if _LEAVE_ALONE.match(canon) or _pure_tokens(canon.split()):
            return True
    return False


def strip_restrictions(goal: str) -> str:
    """The goal without its pure restriction clauses; unchanged when unsure or quoted."""
    if _QUOTE.search(goal):
        return goal
    parts = _SPLIT.split(goal)  # text, separator, text, separator, ..., text
    kept: list[str] = []
    for i in range(0, len(parts), 2):
        piece = parts[i]
        sep = parts[i + 1] if i + 1 < len(parts) else ""
        follower = parts[i + 2].lower() if i + 2 < len(parts) else ""
        if is_pure_restriction(piece) and not _CONTINUATION.match(normalize(follower)):
            continue
        kept.append(piece + sep)
    return "".join(kept)
