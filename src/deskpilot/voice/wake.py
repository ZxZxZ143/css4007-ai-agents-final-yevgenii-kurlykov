"""Wake phrase detection on top of a streaming recognizer. Audio stays in memory.

A cheap energy gate runs first: the recognizer only sees audio from a little before speech starts
until a short silence after it, and an utterance that has not produced the phrase within its first
few words is dropped without further decoding. The recognizer's text is compared with the phrase
by a tolerant, phonetic match (Russian final devoicing, doubled letters, Latin letters read as
Russian). The text heard while waiting is never logged, stored or returned except as the words
after a matched phrase.

The phrase only ever starts listening. Nothing here grants permission to anything.
"""

from __future__ import annotations

import re
import time
from collections import deque
from collections.abc import Callable
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict

from deskpilot.voice.audio import CHUNK_S, SAMPLE_RATE
from deskpilot.voice.stt import StreamingRecognizer

if TYPE_CHECKING:
    import numpy as np

DEFAULT_PHRASE = "Джарвис"
MAX_PHRASE_WORDS = 3
MIN_PHRASE_LETTERS = 5
MUTE_TAIL_S = 0.4  # after DeskPilot stops speaking, its own echo is still in the audio
PREROLL_S = 0.4
END_SILENCE_S = 0.7
MAX_WAIT_UTTERANCE_S = 10.0  # also the size of the controller's ring buffer
GATE_MIN = 0.008
GATE_RATIO = 2.5
_FLOOR_ALPHA = 0.05

_WORD = re.compile(r"[a-zа-яё]+", re.IGNORECASE)
_LETTERS = re.compile(r"^[a-zа-яё\s\-]+$", re.IGNORECASE)
_LATIN = re.compile(r"[a-z]")
_TRIM = " \t\r\n,.;:!?-—–…"

_TRANSLIT = (
    ("sch", "щ"), ("sh", "ш"), ("ch", "ч"), ("zh", "ж"), ("kh", "х"), ("ts", "ц"),
    ("ph", "ф"), ("ck", "к"), ("oo", "у"), ("ee", "и"), ("ya", "я"), ("yu", "ю"),
    ("yo", "е"), ("j", "дж"), ("x", "кс"), ("w", "в"), ("q", "к"), ("y", "и"),
    ("c", "к"), ("h", "х"), ("a", "а"), ("b", "б"), ("d", "д"), ("e", "е"), ("f", "ф"),
    ("g", "г"), ("i", "и"), ("k", "к"), ("l", "л"), ("m", "м"), ("n", "н"), ("o", "о"),
    ("p", "п"), ("r", "р"), ("s", "с"), ("t", "т"), ("u", "у"), ("v", "в"), ("z", "з"),
)  # fmt: skip
_DEVOICE = str.maketrans("здбвгж", "стпфкш")  # applied to the last letter of a word

# Words that would fire by accident or collide with commands: not allowed as a wake phrase.
_COMMON = frozenset(
    {
        "да", "нет", "стоп", "stop", "отмена", "отменить", "подтверждаю", "подтвердить",
        "разрешаю", "yes", "confirm", "approve", "ок", "окей", "okay", "привет", "hello",
        "пожалуйста", "спасибо", "cancel",
    }
)  # fmt: skip
# Words that may come before the phrase ("эй, Джарвис"); any 1-2 letter fragment does too, because
# recognizers often put noise there. Anything longer ("открой Джарвис") is not a call.
_FILLERS = frozenset(
    {"эй", "ну", "а", "так", "слушай", "привет", "окей", "ок", "ok", "okay", "hey", "hi"}
)
STOP_WORDS = frozenset({"стоп", "отмена"})  # after translit: "stop" -> "стоп"

_REASONS = {
    "ru": {
        "empty": "Фраза пуста.",
        "chars": "Только русские или английские буквы, пробелы и дефис.",
        "words": f"Не больше {MAX_PHRASE_WORDS} слов.",
        "short": f"Слишком короткая: нужно хотя бы {MIN_PHRASE_LETTERS} букв.",
        "common": "Слишком обычное слово, сработает случайно.",
    },
    "en": {
        "empty": "The phrase is empty.",
        "chars": "Only Russian or English letters, spaces and hyphens.",
        "words": f"At most {MAX_PHRASE_WORDS} words.",
        "short": f"Too short: at least {MIN_PHRASE_LETTERS} letters.",
        "common": "Too common a word: it would fire by accident.",
    },
}


class PhraseCheck(BaseModel):
    model_config = ConfigDict(frozen=True)

    ok: bool
    phrase: str = ""  # trimmed, lower case, single spaces
    reason: str = ""


def _words(text: str) -> list[str]:
    return [m.group(0).lower().replace("ё", "е") for m in _WORD.finditer(text)]


def _cyrillic(word: str) -> str:
    if not _LATIN.search(word):
        return word
    for latin, cyrillic in _TRANSLIT:
        word = word.replace(latin, cyrillic)
    return word


def sound_key(word: str) -> str:
    """Spelling-tolerant form of one word: Russian reading, no ь/ъ, no doubles, final devoicing."""
    word = _cyrillic(word.lower().replace("ё", "е")).replace("ь", "").replace("ъ", "")
    word = re.sub(r"(.)\1+", r"\1", word)
    return word[:-1] + word[-1].translate(_DEVOICE) if word else word


def _distance(a: str, b: str, limit: int) -> int:
    """Levenshtein distance; any value above `limit` just means "too far"."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    row = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, cb in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (ca != cb))
    return row[-1]


def allowed_errors(length: int) -> int:
    """Recognition errors tolerated in a key of `length` letters: none up to 5, then 1 per 5."""
    return 0 if length < 6 else 1 + (length - 6) // 5


def validate_phrase(text: str, language: Literal["ru", "en"] = "ru") -> PhraseCheck:
    """Whether `text` can be a wake phrase; `reason` says why not, in `language`."""
    why = _REASONS[language]
    stripped = text.strip()
    if not stripped:
        return PhraseCheck(ok=False, reason=why["empty"])
    if not _LETTERS.match(stripped):
        return PhraseCheck(ok=False, reason=why["chars"])
    words = _words(stripped)
    phrase = " ".join(words)
    if not words or len(words) > MAX_PHRASE_WORDS:
        return PhraseCheck(ok=False, phrase=phrase, reason=why["words"])
    if all(w in _COMMON for w in words):
        return PhraseCheck(ok=False, phrase=phrase, reason=why["common"])
    if sum(len(w) for w in words) < MIN_PHRASE_LETTERS or any(len(w) < 2 for w in words):
        return PhraseCheck(ok=False, phrase=phrase, reason=why["short"])
    return PhraseCheck(ok=True, phrase=phrase)


class PhraseHit(BaseModel):
    model_config = ConfigDict(frozen=True)

    errors: int
    rest: str  # the words after the phrase, as the recognizer wrote them


class PhraseMatcher:
    """Finds the phrase at the start of a recognized text (after at most one filler word)."""

    def __init__(self, phrase: str) -> None:
        check = validate_phrase(phrase)
        if not check.ok:
            raise ValueError(check.reason)
        self.words = len(check.phrase.split())
        self._key = "".join(sound_key(w) for w in check.phrase.split())
        self._allowed = allowed_errors(len(self._key))
        self._filler_keys = frozenset(sound_key(w) for w in _FILLERS)

    def find(self, text: str) -> PhraseHit | None:
        spans = [(m.group(0), m.end()) for m in _WORD.finditer(text)]
        keys = [sound_key(w) for w, _ in spans]
        best: tuple[int, int] | None = None  # (errors, words consumed)
        for first in (0, 1):
            if first and len(keys) and not self._is_filler(keys[0]):
                break
            for count in range(max(1, self.words - 1), self.words + 2):
                if first + count > len(keys):
                    break
                joined = "".join(keys[first : first + count])
                errors = _distance(joined, self._key, self._allowed)
                if errors <= self._allowed and (best is None or errors < best[0]):
                    best = (errors, first + count)
        if best is None:
            return None
        return PhraseHit(errors=best[0], rest=text[spans[best[1] - 1][1] :].strip(_TRIM))

    def _is_filler(self, key: str) -> bool:
        return len(key) <= 2 or key in self._filler_keys

    def too_late(self, text: str) -> bool:
        """The text has more words than the phrase could still start in."""
        return len(_WORD.findall(text)) > self.words + 2


def is_stop(text: str) -> bool:
    """Exactly "стоп" / "stop" / "отмена" and nothing else."""
    words = _words(text)
    return len(words) == 1 and sound_key(words[0]) in {sound_key(w) for w in STOP_WORDS}


class WakeMatch(BaseModel):
    model_config = ConfigDict(frozen=True)

    start_sample: int  # where the utterance begins (with a little lead-in), in fed audio
    at_sample: int  # how much audio had been fed when the phrase was recognized
    rest: str  # words after the phrase heard so far (untrusted, may be incomplete)


class WakeDetector:
    """Feed 16 kHz chunks; a `WakeMatch` comes back when an utterance starts with the phrase.

    After a match the recognizer's stream belongs to the caller (it can keep feeding it the rest
    of the utterance); call `reset()` before feeding the detector again.
    """

    def __init__(
        self,
        phrase: str,
        recognizer: StreamingRecognizer,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.matcher = PhraseMatcher(phrase)
        self._recognizer = recognizer
        self._clock = clock
        self._mute_depth = 0
        self._mute_until = 0.0
        self._floor = 0.0
        self._preroll: deque[tuple[int, np.ndarray]] = deque(maxlen=round(PREROLL_S / CHUNK_S))
        self._fed = 0
        self._clear()

    def _clear(self) -> None:
        self._active = False
        self._skip = False  # the phrase can no longer start here: stop decoding
        self._utt_start = 0
        self._quiet_s = 0.0
        self._elapsed_s = 0.0
        self._loud_sum = 0.0
        self._loud_n = 0
        self._last_text = ""

    # -- mute -----------------------------------------------------------------

    def mute(self) -> None:
        """DeskPilot starts speaking: ignore everything until `unmute` plus the echo tail.

        A counter, so overlapping speech from two sources needs two unmutes.
        """
        self._mute_depth += 1

    def unmute(self) -> None:
        """One mute ends; the echo tail starts when the last one does. Never below zero."""
        if self._mute_depth == 0:
            return
        self._mute_depth -= 1
        if self._mute_depth == 0:
            self._mute_until = self._clock() + MUTE_TAIL_S

    @property
    def muted(self) -> bool:
        return self._mute_depth > 0 or self._clock() < self._mute_until

    # -- audio ----------------------------------------------------------------

    def reset(self) -> None:
        """Forget the utterance, reset the recognizer stream and restart the sample count."""
        self._recognizer.final()
        self._preroll.clear()
        self._clear()
        self._fed = 0

    def feed(self, chunk: np.ndarray) -> WakeMatch | None:
        import numpy

        start = self._fed
        self._fed += len(chunk)
        if self.muted:
            if self._active:
                self._recognizer.final()
                self._clear()
            self._preroll.clear()
            return None
        seconds = len(chunk) / SAMPLE_RATE
        rms = (
            float(numpy.sqrt(numpy.mean(numpy.square(chunk, dtype="float64")))) if len(chunk) else 0
        )
        loud = rms >= max(GATE_MIN, GATE_RATIO * self._floor)
        if not self._active:
            if not loud:
                self._floor += _FLOOR_ALPHA * (rms - self._floor)
                self._preroll.append((start, chunk))
                return None
            self._begin(start)
        self._elapsed_s += seconds
        self._quiet_s = 0.0 if loud else self._quiet_s + seconds
        if loud:
            self._loud_sum += rms
            self._loud_n += 1
        if not self._skip:
            self._recognizer.accept(chunk)
            text = self._recognizer.partial()
            if text != self._last_text:
                self._last_text = text
                hit = self.matcher.find(text)
                if hit is not None:
                    self._active = False
                    return WakeMatch(
                        start_sample=self._utt_start, at_sample=self._fed, rest=hit.rest
                    )
                self._skip = self.matcher.too_late(text)
        if self._quiet_s >= END_SILENCE_S or self._elapsed_s >= MAX_WAIT_UTTERANCE_S:
            return self._end()
        return None

    def _begin(self, start: int) -> None:
        self._utt_start = self._preroll[0][0] if self._preroll else start
        for _, past in self._preroll:
            self._recognizer.accept(past)
        self._preroll.clear()
        self._active = True

    def _end(self) -> WakeMatch | None:
        """The utterance is over: one last look at the final text, then reset the stream."""
        final = self._recognizer.final().text
        hit = None if self._skip else self.matcher.find(final)
        if self._elapsed_s >= MAX_WAIT_UTTERANCE_S and self._loud_n:
            self._floor = self._loud_sum / self._loud_n  # steady noise: raise the gate
        start = self._utt_start
        self._clear()
        if hit is None:
            return None
        return WakeMatch(start_sample=start, at_sample=self._fed, rest=hit.rest)
