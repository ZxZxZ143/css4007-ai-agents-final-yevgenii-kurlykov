"""Wake phrase matching and detection with a fake recognizer (no microphone, no models)."""

import numpy as np
import pytest

from deskpilot.voice.audio import CHUNK_SAMPLES, SAMPLE_RATE
from deskpilot.voice.stt import Transcript
from deskpilot.voice.wake import (
    MAX_WAIT_UTTERANCE_S,
    MUTE_TAIL_S,
    PhraseMatcher,
    WakeDetector,
    allowed_errors,
    is_stop,
    sound_key,
    validate_phrase,
)

# A fake room: the "word" in a chunk is encoded by its amplitude, so the fake recognizer's text
# follows the real audio that reaches it (and nothing else).
WORDS = {0.1: "джарвис", 0.2: "открой", 0.3: "блокнот", 0.4: "стоп", 0.5: "сервис", 0.6: "да"}
LEVEL = {w: level for level, w in WORDS.items()}


def say(*words: str, lead_s: float = 0.3, tail_s: float = 1.5, word_s: float = 0.3) -> np.ndarray:
    parts = [np.zeros(int(lead_s * SAMPLE_RATE), np.float32)]
    parts += [np.full(int(word_s * SAMPLE_RATE), LEVEL[w], np.float32) for w in words]
    parts.append(np.zeros(int(tail_s * SAMPLE_RATE), np.float32))
    return np.concatenate(parts)


def words_in(chunks: list[np.ndarray]) -> str:
    words, previous = [], 0.0
    for chunk in chunks:
        level = round(float(np.abs(chunk).max()), 1)
        if level > 0 and level != previous:
            words.append(WORDS.get(level, "?"))
        previous = level
    return " ".join(words)


class FakeStream:
    """Streaming recognizer fake: reads the words encoded in the audio it was given."""

    def __init__(self) -> None:
        self.chunks: list[np.ndarray] = []
        self.accepted = 0  # chunks decoded: the cost of the detector

    def accept(self, chunk: np.ndarray) -> None:
        self.chunks.append(chunk)
        self.accepted += 1

    def partial(self) -> str:
        return words_in(self.chunks)

    def final(self) -> Transcript:
        text = self.partial()
        self.chunks = []
        return Transcript(text=text, duration_ms=0)


def feed_all(detector: WakeDetector, audio: np.ndarray):
    for start in range(0, len(audio), CHUNK_SAMPLES):
        match = detector.feed(audio[start : start + CHUNK_SAMPLES])
        if match is not None:
            return match
    return None


# ---- phrase checks ----------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["Джарвис", "  джарвис ", "Jarvis", "Окей Дипилот", "Эй ёжик-бот"])
def test_good_phrases_are_accepted_and_normalized(text: str) -> None:
    check = validate_phrase(text)
    assert check.ok and check.phrase == check.phrase.lower() and "ё" not in check.phrase


@pytest.mark.parametrize(
    ("text", "word"),
    [
        ("", "пуста"),
        ("эй", "букв"),
        ("ab", "букв"),
        ("да", "обычное"),
        ("один два три четыре", "слов"),
        ("джарвис 2", "букв"),
        ("jar$vis", "букв"),
        ("стоп", "обычное"),
        ("да да да", "обычное"),
        ("стоп стоп", "обычное"),
        ("привет", "обычное"),
    ],
)
def test_bad_phrases_give_a_clear_reason(text: str, word: str) -> None:
    check = validate_phrase(text)
    assert not check.ok and word in check.reason


def test_reasons_come_in_english_too() -> None:
    assert "short" in validate_phrase("эй", "en").reason


def test_detector_refuses_an_unusable_phrase() -> None:
    with pytest.raises(ValueError, match="букв"):
        WakeDetector("эй", FakeStream())


def test_error_budget_grows_with_length() -> None:
    assert [allowed_errors(n) for n in (5, 6, 10, 11, 16)] == [0, 1, 1, 2, 3]


# ---- matching ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("heard", "rest"),
    [
        ("джарвис", ""),
        ("джарвиз", ""),  # final devoicing
        ("жарвис", ""),  # one lost sound
        ("Джарвис, открой блокнот", "открой блокнот"),
        ("привет джарвис открой блокнот", "открой блокнот"),  # one filler word
        ("джар вис открой", "открой"),  # split by the recognizer
    ],
)
def test_phrase_is_found_with_small_recognition_errors(heard: str, rest: str) -> None:
    hit = PhraseMatcher("Джарвис").find(heard)
    assert hit is not None and hit.rest == rest


@pytest.mark.parametrize(
    "heard",
    [
        "сервис", "дарвин", "джаз", "борис", "нарцис", "жар птица", "жарко", "джаз сервис",
        "открой блокнот джарвис",  # not at the start
        "вчера я видел как джарвис", "", "джа",
    ],
)  # fmt: skip
def test_similar_and_common_words_do_not_match(heard: str) -> None:
    assert PhraseMatcher("Джарвис").find(heard) is None


@pytest.mark.parametrize("heard", ["эй джарвис", "ну, Джарвис", "а джарвис открой", "и джарвис"])
def test_a_short_filler_or_fragment_before_the_phrase_is_allowed(heard: str) -> None:
    assert PhraseMatcher("Джарвис").find(heard) is not None


@pytest.mark.parametrize("heard", ["открой джарвис", "вчера джарвис", "сервис джарвис"])
def test_a_real_word_before_the_phrase_is_not_a_call(heard: str) -> None:
    assert PhraseMatcher("Джарвис").find(heard) is None


def test_english_phrase_is_read_as_russian() -> None:
    assert PhraseMatcher("Jarvis").find("джарвис открой") is not None
    assert sound_key("Jarvis") == sound_key("джарвис")


def test_two_word_phrase() -> None:
    matcher = PhraseMatcher("окей компьютер")
    assert matcher.find("окей компьютер открой блокнот").rest == "открой блокнот"  # type: ignore[union-attr]
    assert matcher.find("окей") is None and matcher.find("компьютер") is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [("стоп", True), ("Стоп!", True), ("stop", True), ("отмена", True), ("стоп машина", False),
     ("открой блокнот", False), ("", False)],
)  # fmt: skip
def test_stop_words(text: str, expected: bool) -> None:
    assert is_stop(text) is expected


# ---- detector ---------------------------------------------------------------------------------


def test_detector_reports_the_match_with_its_position_and_the_words_after() -> None:
    stream = FakeStream()
    detector = WakeDetector("Джарвис", stream)
    audio = say("джарвис", "открой", "блокнот", lead_s=1.0)
    match = feed_all(detector, audio)
    assert match is not None
    assert match.start_sample <= int(1.0 * SAMPLE_RATE) - CHUNK_SAMPLES  # lead-in is kept
    assert match.start_sample % CHUNK_SAMPLES == 0
    assert int(1.0 * SAMPLE_RATE) < match.at_sample <= len(audio)


def test_silence_costs_nothing_the_recognizer_is_not_run() -> None:
    stream = FakeStream()
    detector = WakeDetector("Джарвис", stream)
    quiet = (np.random.default_rng(0).normal(0, 0.001, 60 * SAMPLE_RATE)).astype(np.float32)
    assert feed_all(detector, quiet) is None
    assert stream.accepted == 0


def test_speech_that_cannot_start_with_the_phrase_stops_being_decoded() -> None:
    stream = FakeStream()
    detector = WakeDetector("Джарвис", stream)
    words = ["открой", "блокнот", "сервис", "да", "стоп", "открой", "блокнот", "сервис", "да"]
    assert feed_all(detector, say(*words, word_s=0.5)) is None
    assert 0 < stream.accepted < 30  # ~4.5 s of speech is 45 chunks


def test_phrase_in_the_middle_of_speech_does_not_wake() -> None:
    detector = WakeDetector("Джарвис", FakeStream())
    assert feed_all(detector, say("открой", "блокнот", "джарвис", "да")) is None


def test_recognizer_stream_is_reset_after_every_utterance() -> None:
    stream = FakeStream()
    detector = WakeDetector("Джарвис", stream)
    assert feed_all(detector, say("открой", "блокнот")) is None
    assert stream.chunks == []  # nothing carried over into the next utterance
    assert feed_all(detector, say("джарвис")) is not None


def test_muted_detector_ignores_audio_until_the_echo_tail_has_passed() -> None:
    now = [100.0]
    detector = WakeDetector("Джарвис", FakeStream(), clock=lambda: now[0])
    detector.mute()
    assert feed_all(detector, say("джарвис")) is None
    detector.unmute()
    now[0] += MUTE_TAIL_S - 0.1
    assert detector.muted and feed_all(detector, say("джарвис")) is None
    now[0] += 0.2
    assert not detector.muted
    assert feed_all(detector, say("джарвис")) is not None


def test_mute_in_the_middle_of_an_utterance_drops_it() -> None:
    stream = FakeStream()
    detector = WakeDetector("Джарвис", stream)
    audio = say("открой", "блокнот")
    detector.feed(audio[: CHUNK_SAMPLES * 5])
    detector.mute()
    detector.feed(audio[CHUNK_SAMPLES * 5 : CHUNK_SAMPLES * 6])
    assert stream.chunks == []


def test_steady_noise_does_not_keep_the_recognizer_running_forever() -> None:
    stream = FakeStream()
    detector = WakeDetector("Джарвис", stream)
    hum = np.full(int((MAX_WAIT_UTTERANCE_S * 4) * SAMPLE_RATE), 0.02, np.float32)
    feed_all(detector, hum)
    assert stream.accepted < 5 * MAX_WAIT_UTTERANCE_S * 10  # the gate rose after the first cap


def test_waiting_audio_window_is_at_most_ten_seconds() -> None:
    assert MAX_WAIT_UTTERANCE_S <= 10.0


def test_mute_is_a_counter_that_never_goes_below_zero() -> None:
    now = [100.0]
    detector = WakeDetector("Джарвис", FakeStream(), clock=lambda: now[0])
    detector.unmute()  # nothing to undo
    assert not detector.muted
    detector.mute()
    detector.mute()
    detector.unmute()
    now[0] += 5
    assert detector.muted  # one speaker is still talking
    detector.unmute()
    assert detector.muted  # the echo tail starts only now
    now[0] += MUTE_TAIL_S + 0.1
    assert not detector.muted
