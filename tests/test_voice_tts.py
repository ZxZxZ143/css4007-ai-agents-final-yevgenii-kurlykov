"""Speech output tests: fake backends only; the optional local test synthesizes to memory."""

from __future__ import annotations

import os
import sys
import threading
import time

import pytest

from deskpilot.voice.tts import (
    MAX_ITEM_CHARS,
    MAX_QUEUE,
    FakeSpeech,
    NullSpeech,
    PowerShellBackend,
    SpeechError,
    VoiceInfo,
    WindowsSpeech,
    clean_for_speech,
    pick_voice,
)

PAVEL = VoiceInfo(name="Microsoft Pavel", language="ru-RU")
IRINA = VoiceInfo(name="Microsoft Irina", language="ru-RU")
ZIRA = VoiceInfo(name="Microsoft Zira Desktop", language="en-US", engine="sapi")


def wait_for(condition: object, timeout: float = 3.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():  # type: ignore[operator]
            return
        time.sleep(0.005)
    raise AssertionError("condition not reached")


class FakeBackend:
    def __init__(self, voices: list[VoiceInfo] | None = None) -> None:
        self._voices = [IRINA, PAVEL, ZIRA] if voices is None else voices
        self.played: list[tuple[str, str, float]] = []
        self.block = threading.Event()
        self.block.set()
        self.entered = threading.Event()
        self.cancelled = threading.Event()
        self.fail: Exception | None = None
        self.closed = False

    def voices(self) -> list[VoiceInfo]:
        return self._voices

    def play(self, text: str, voice: VoiceInfo, rate: float, on_start: object) -> None:
        self.entered.set()
        if self.fail is not None:
            raise self.fail
        on_start()  # type: ignore[operator]
        self.block.wait(5)
        if self.cancelled.is_set():
            self.cancelled.clear()
            raise SpeechError("speech backend stopped")
        self.played.append((text, voice.name, rate))

    def cancel(self) -> None:
        self.cancelled.set()
        self.block.set()

    def close(self) -> None:
        self.closed = True


def test_clean_removes_markdown_urls_paths_and_controls() -> None:
    raw = (
        "## Готово\n- **Файл** `a.txt` в C:\\Users\\me\\Docs\\a.txt, "
        "см. [сайт](https://x.io/a?b=1)\x07 http://y.org <b>ok</b> & done."
    )
    out = clean_for_speech(raw)
    assert out == "Готово Файл a.txt в , см. сайт ok done."
    assert "\x07" not in out and "http" not in out and "<" not in out


def test_clean_keeps_normal_punctuation_and_short_paths() -> None:
    assert clean_for_speech("Да, конечно! Что дальше? Файл a/b.txt: готов; (ok)") == (
        "Да, конечно! Что дальше? Файл a/b.txt: готов; (ok)"
    )


def test_pick_voice_prefers_configured_then_irina_then_any() -> None:
    voices = [IRINA, PAVEL, ZIRA]
    assert pick_voice(voices, "ru") == IRINA
    assert pick_voice(voices, "ru-RU", "pavel") == PAVEL
    assert pick_voice(voices, "en") == ZIRA
    assert pick_voice([IRINA], "ru") == IRINA
    with pytest.raises(SpeechError, match="no voice for this language"):
        pick_voice([IRINA], "en")


def test_speaks_in_order_and_reports_change_once_per_burst() -> None:
    backend = FakeBackend()
    events: list[bool] = []
    speech = WindowsSpeech(backend, rate=1.2)
    speech.on_change = events.append
    speech.speak("один", "ru")
    speech.speak("two", "en")
    wait_for(lambda: len(backend.played) == 2 and events == [True, False])
    assert backend.played == [
        ("один", "Microsoft Irina", 1.2),
        ("two", "Microsoft Zira Desktop", 1.2),
    ]
    assert not speech.speaking
    speech.close()
    assert backend.closed


def test_queue_is_bounded_and_text_is_shortened() -> None:
    backend = FakeBackend()
    backend.block.clear()
    speech = WindowsSpeech(backend)
    speech.speak("first", "en")
    assert backend.entered.wait(3)
    for i in range(MAX_QUEUE + 3):
        speech.speak(f"item {i}", "en")
    speech.speak("слово " * 100, "ru")
    backend.block.set()
    wait_for(lambda: not speech.speaking)
    texts = [t for t, _, _ in backend.played]
    assert texts[0] == "first" and len(texts) == 1 + MAX_QUEUE
    assert texts[1:-1] == [f"item {i}" for i in range(4, 8)]
    assert len(texts[-1]) <= MAX_ITEM_CHARS
    speech.close()


def test_stop_silences_and_clears_queue() -> None:
    backend = FakeBackend()
    backend.block.clear()
    events: list[bool] = []
    errors: list[str] = []
    speech = WindowsSpeech(backend, on_error=errors.append)
    speech.on_change = events.append
    speech.speak("long", "en")
    assert backend.entered.wait(3)
    speech.speak("queued", "en")
    speech.stop()
    wait_for(lambda: events == [True, False])
    assert backend.played == [] and errors == []
    speech.close()


def test_backend_crash_is_reported_once_and_never_raises() -> None:
    backend = FakeBackend()
    backend.fail = RuntimeError("boom")
    errors: list[str] = []
    speech = WindowsSpeech(backend, on_error=errors.append)
    for _ in range(3):
        speech.speak("hello", "en")
    wait_for(lambda: not speech.speaking and backend.entered.is_set())
    time.sleep(0.05)
    assert errors == ["speech backend crashed"]
    backend.fail = None
    speech.speak("again", "en")
    wait_for(lambda: backend.played)
    speech.close()


def test_missing_voice_is_a_typed_error_report() -> None:
    errors: list[str] = []
    speech = WindowsSpeech(FakeBackend([IRINA]), on_error=errors.append)
    speech.speak("hello", "en")
    wait_for(lambda: errors)
    assert errors == ["no voice for this language"]
    speech.close()


def test_empty_after_cleaning_is_ignored_and_close_is_idempotent() -> None:
    backend = FakeBackend()
    speech = WindowsSpeech(backend)
    speech.speak("https://example.com/x", "en")
    speech.close()
    speech.close()
    speech.speak("late", "en")
    assert backend.played == []


def test_fake_and_null_speech() -> None:
    fake = FakeSpeech()
    seen: list[bool] = []
    fake.on_change = seen.append
    fake.speak("**hi** http://x.y", "en")
    fake.set_speaking(True)
    fake.stop()
    assert fake.spoken == [("hi", "en")] and fake.stops == 1 and seen == [True, False]
    null = NullSpeech()
    null.speak("x", "ru")
    null.stop()
    null.close()
    assert not null.speaking


@pytest.mark.skipif(
    sys.platform != "win32" or "GITHUB_ACTIONS" in os.environ, reason="local Windows voices only"
)
def test_local_synthesis_to_memory_plays_nothing() -> None:
    backend = PowerShellBackend(play=False)
    try:
        try:
            voices = backend.voices()
        except SpeechError:
            pytest.skip("no speech backend")
        if not voices:
            pytest.skip("no voice installed")
        voice = voices[0]
        started: list[bool] = []
        backend.play("Проверка <speak>&</speak>", voice, 1.0, lambda: started.append(True))
        assert started == [True]
    finally:
        backend.close()


def test_stop_while_the_worker_starts_says_nothing() -> None:
    starting, go_on, played = threading.Event(), threading.Event(), []

    class SlowStart:
        def voices(self) -> list[VoiceInfo]:
            starting.set()
            go_on.wait(5)
            return [VoiceInfo(name="Pavel", language="ru-RU")]

        def play(self, text, voice, rate, on_start) -> None:  # type: ignore[no-untyped-def]
            played.append(text)

        def cancel(self) -> None: ...

        def close(self) -> None: ...

    speech = WindowsSpeech(SlowStart())
    speech.speak("Привет", "ru")
    assert starting.wait(5)
    speech.stop()
    go_on.set()
    speech.close()
    assert played == []
