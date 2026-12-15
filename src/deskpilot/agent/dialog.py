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
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Final, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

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

_SECRET = re.compile(
    r"парол|пин-?код|\bпин\b|код\w*\s+(?:из|по|от)\s+(?:смс|sms|сообщени|письм|приложени)"
    r"|(?:смс|sms)[- ]?код|код\w*\s+(?:подтвержден|безопасност|доступ)|одноразов\w*\s+(?:код|парол)"
    r"|номер\w*\s+(?:\w+\s+)?карт|(?:срок|данные)\s+карт|cvv|cvc|секретн\w*\s+(?:ключ|слов|код)"
    r"|сид-?фраз|кодов\w*\s+слов|api[- ]?ключ|токен\w*\s+доступ"
    r"|password|passphrase|passcode|\bpin\b|\botp\b|one[- ]time\s+(?:code|pass)"
    r"|(?:verification|security|2fa|sms|login)\s+code|card\s+number|(?:credit|debit)\s+card"
    r"|secret\s+(?:key|word|code)|api[- ]?key|private\s+key|seed\s+phrase|access\s+token"
)


def _norm(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").split())


def asks_for_secret(question: str, options: tuple[str, ...] | list[str] = ()) -> bool:
    """True if a question (or an option) asks for a password, a code or card data."""
    return _SECRET.search(_norm(" ".join([question, *options]))) is not None


def same_question(a: str, b: str) -> bool:
    return bool(b) and _norm(a) == _norm(b)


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
