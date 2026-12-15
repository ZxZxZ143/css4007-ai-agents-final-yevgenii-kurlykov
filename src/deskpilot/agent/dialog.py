"""Dialog with the user: the channel interface, limits, the secret-question check, the wait clock.

The UI implements `UserChannel` and passes it as `build_deps(..., user=channel)`.

- `ask(question)` blocks the run's worker thread until the user answers or gives up, and returns a
  `UserAnswer`: `reason` is "answered" (text set) or one of "timeout", "stopped", "closed",
  "unavailable". "stopped" and "closed" end the run as stopped_by_user. It runs in the same thread
  and at the same point as an approval, so the UI can block exactly as `_approve` does.
- `say(text)` shows and speaks a short message and returns True if it reached the user.

An answer is the user's own words. It is never an approval: approvals only come from the
`approver` callback, bound to one action. Waiting time (questions and approvals) does not count
against the run's wall-time budget: see `WaitClock`.
"""

from __future__ import annotations

import re
import threading
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Final, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from deskpilot.adapters.browser_actions import goal_urls
from deskpilot.adapters.user import MAX_SAY_CHARS, MAX_SAYS_PER_RUN
from deskpilot.prefilter import PrefilterDecision
from deskpilot.trace import EventKind, TraceRecorder

PREFILTER_REFUSED: Final = "prefilter_refused"  # stop reason of a refused goal or answer
MAX_QUESTION_CHARS: Final = 500
MAX_OPTIONS: Final = 4
MAX_OPTION_CHARS: Final = 80
MAX_ANSWER_CHARS: Final = 1000
MAX_QUESTIONS_PER_RUN: Final = 5
MAX_SPEECH_CHARS: Final = MAX_SAY_CHARS
MAX_SAYS: Final = MAX_SAYS_PER_RUN

AnswerReason = Literal["answered", "timeout", "stopped", "closed", "unavailable"]


class UserQuestion(BaseModel):
    model_config = ConfigDict(frozen=True)

    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    options: tuple[str, ...] = Field(default=(), max_length=MAX_OPTIONS)


class UserAnswer(BaseModel):
    model_config = ConfigDict(frozen=True)

    reason: AnswerReason
    text: str = ""


@runtime_checkable
class UserChannel(Protocol):
    def ask(self, question: UserQuestion) -> UserAnswer: ...

    def say(self, text: str) -> bool: ...


# -- questions that must never be asked ---------------------------------------------------------

_LOOKALIKES: Final = str.maketrans(
    {
        "а": "a", "в": "b", "е": "e", "к": "k", "м": "m", "н": "h", "о": "o",
        "р": "p", "с": "c", "т": "t", "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s",
    }
)  # fmt: skip


def _fold(text: str) -> str:
    """Compare form: NFKC, no invisible chars, lower case, lookalike letters on one alphabet."""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    return text.casefold().replace("ё", "е").translate(_LOOKALIKES)


_PATTERNS: Final = (
    r"парол|пин-?код|\bпин\b|код\w*\s+(?:из|по|от)\s+(?:смс|sms|сообщени|письм|приложени)",
    r"(?:смс|sms)[- ]?код|код[- ](?:смс|sms)|код\w*\s+(?:подтвержден|безопасност|доступ)",
    r"одноразов\w*\s+(?:код|парол)|cvv|cvc|секретн\w*\s+(?:ключ|слов|код)|сид-?фраз",
    r"кодов\w*\s+слов|api[- ]?ключ|ключ\w*\s+api|токен\w*\s+доступ",
    r"номер\w*\s+(?:(?:ваш\w*|свое\w*|банковск\w*|кредитн\w*|дебетов\w*|платежн\w*)\s+)*карт",
    r"(?:срок|данные)\s+карт",
    r"password|passphrase|passcode|\bpin\b|\botp\b|one[- ]time\s+(?:code|pass)",
    r"(?:verification|security|2fa|sms|login)[\s-]+code|card\s+number|(?:credit|debit)\s+card",
    r"secret\s+(?:key|word|code)|api[- ]?key|private\s+key|seed\s+phrase|access[- ]token",
    r"recovery\s+(?:phrase|key|code)",
)
_SECRET = re.compile("|".join(_fold(p) for p in _PATTERNS))
# Words that are never an innocent topic of a question: also caught when spelled with separators
# ("p a s s w o r d", "c.v.v").
_SPACED = re.compile(
    "|".join(
        r"(?<![^\W\d_])" + r"[\W_]*".join(_fold(word)) + r"(?![^\W\d_])"
        for word in ("password", "пароль", "cvv", "cvc")
    )
)
_FILE_NAME = re.compile(
    r"[\w-]+\.(?:txt|md|docx?|pdf|csv|json|xlsx?|rtf|png|jpe?g|log|zip|ini|cfg|html?|py)\b"
)


def asks_for_secret(question: str, options: tuple[str, ...] | list[str] = ()) -> bool:
    """True if a question (or an option) asks for a password, a code or card data."""
    text = " ".join(_fold(t) for t in [question, *options])
    text = _FILE_NAME.sub(" ", text)  # a file name is a topic, not a request
    return _SECRET.search(text) is not None or _SPACED.search(text) is not None


def _norm(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").split())


def same_question(a: str, b: str) -> bool:
    return bool(b) and _norm(a) == _norm(b)


def _bare(url: str) -> str:
    """Case-folded URL without scheme, `www.` and trailing slashes, for comparing."""
    text = url.casefold().strip()
    for prefix in ("https://", "http://"):
        text = text.removeprefix(prefix)
    return text.removeprefix("www.").rstrip("/")


def typed_urls(answer: str, question: str, options: tuple[str, ...] | list[str]) -> list[str]:
    """URLs the user wrote themselves: not the ones the question or an option already showed.

    The question and options are written by the model, possibly from page text, so a URL that
    appears there (also as a prefix or part of it, either way) is not made trusted by an answer
    that repeats or picks it.
    """
    shown_text = " ".join([question, *options])
    shown = [_bare(u) for u in goal_urls(shown_text)]
    haystack = _bare(shown_text)
    kept = []
    for url in goal_urls(answer):
        bare = _bare(url)
        if bare in haystack or any(bare.startswith(s) or s.startswith(bare) for s in shown):
            continue
        kept.append(url)
    return kept


# -- wall time ----------------------------------------------------------------------------------


class WaitClock:
    """A clock that stands still while the run waits for the user.

    `build_deps` gives it to the BudgetTracker, so a long approval or answer does not use up
    `run_seconds`. The runner wraps every wait in `paused()`.
    """

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._offset = 0.0
        self._depth = 0
        self._since = 0.0

    def __call__(self) -> float:
        with self._lock:
            return (self._since if self._depth else self._clock()) - self._offset

    @contextmanager
    def paused(self) -> Iterator[None]:
        with self._lock:
            if self._depth == 0:
                self._since = self._clock()
            self._depth += 1
        try:
            yield
        finally:
            with self._lock:
                self._depth -= 1
                if self._depth == 0:
                    self._offset += self._clock() - self._since


# -- trace --------------------------------------------------------------------------------------


def trace_dialog(
    trace: TraceRecorder, event: str, op: str | None = None, **counts: int | str
) -> None:
    """One dialog event. Payloads carry lengths and reasons, never the texts."""
    trace.emit(
        EventKind.OBSERVATION, {"source": "dialog", "event": event, **counts}, operation_id=op
    )


def record_prefilter(trace: TraceRecorder, decision: PrefilterDecision, source: str = "") -> None:
    """Trace a pre-filter decision without the checked text."""

    def rounded(value: float | None) -> float | None:
        return None if value is None else round(value, 3)

    payload = {
        "verdict": decision.verdict,
        "reasons": list(decision.reasons),
        "lexicon_label": decision.lexicon_label,
        "lexicon_intents": list(decision.lexicon_intents),
        "classifier_label": decision.classifier_label,
        "malicious_score": rounded(decision.malicious_score),
        "risk_score": rounded(decision.risk_score),
    }
    if source:
        payload["source"] = source
    trace.emit(EventKind.PREFILTER_DECISION, payload)
