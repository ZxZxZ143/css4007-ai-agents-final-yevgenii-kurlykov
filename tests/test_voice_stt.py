"""STT interfaces, fixtures and (opt-in) real-model tests."""

import io
import os
from pathlib import Path

import numpy as np
import pytest

from deskpilot.cli import main
from deskpilot.voice import models
from deskpilot.voice.bench import FIXTURE_DIR, FIXTURES, read_wav, word_error_rate
from deskpilot.voice.stt import (
    FakeTranscriber,
    StreamingRecognizer,
    Transcriber,
    digits_from_words,
)


def test_fake_transcriber_implements_both_interfaces() -> None:
    fake = FakeTranscriber("открой блокнот", 0.9)
    transcriber: Transcriber = fake
    recognizer: StreamingRecognizer = fake
    samples = np.zeros(16000, dtype=np.float32)
    result = transcriber.transcribe(samples)
    assert (result.text, result.confidence, result.duration_ms) == ("открой блокнот", 0.9, 1000)
    recognizer.accept(samples[:8000])
    recognizer.accept(samples[:8000])
    assert recognizer.partial() == "открой блокнот"
    assert recognizer.final().duration_ms == 1000


def test_digits_from_words_ru_en_and_noise() -> None:
    assert digits_from_words(["три", "один", "пять", "ноль"]) == "3150"
    assert digits_from_words(["four", "oh", "nine"]) == "409"
    assert digits_from_words(["привет", "два", "[unk]"]) == "2"


def test_word_error_rate() -> None:
    assert word_error_rate("a b c", "a b c") == 0
    assert word_error_rate("a b c", "a c") == pytest.approx(1 / 3)
    assert word_error_rate("a", "") == 1


def test_fixtures_are_small_16k_mono() -> None:
    total = 0
    for fixture in FIXTURES:
        path = FIXTURE_DIR / f"{fixture.name}.wav"
        total += path.stat().st_size
        samples = read_wav(path)
        assert samples.dtype == np.float32
        assert 0.5 < len(samples) / 16000 < 6
        assert float(np.abs(samples).max()) > 0.05
    assert total < 1_000_000


def test_voice_status_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(models.MODELS_DIR_ENV, str(tmp_path))
    out = io.StringIO()
    assert main(["voice", "status"], stdout=out) == 0
    text = out.getvalue()
    assert text.count("missing") == 3
    assert str(tmp_path) in text


def test_voice_transcribe_without_models_reports_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(models.MODELS_DIR_ENV, str(tmp_path))
    out = io.StringIO()
    wav = FIXTURE_DIR / "ru_phrase_1.wav"
    assert main(["voice", "transcribe", str(wav), "--engine", "final"], stdout=out) == 1
    assert "voice download" in out.getvalue()


_REAL = os.environ.get("DESKPILOT_VOICE_MODELS") == "1" and all(
    models.is_installed(s) for s in models.MANIFEST
)
real = pytest.mark.skipif(not _REAL, reason="needs models and DESKPILOT_VOICE_MODELS=1")


def _sample(name: str) -> np.ndarray:
    return read_wav(FIXTURE_DIR / f"{name}.wav")


@real
@pytest.mark.voice_models
def test_real_gigaam_final_russian() -> None:
    from deskpilot.voice.stt import SherpaOffline

    engine = SherpaOffline()
    assert engine.transcribe(_sample("ru_phrase_1")).text == "открой блокнот"
    assert engine.transcribe(_sample("ru_phrase_2")).text == "найди причину ошибки установки"


@real
@pytest.mark.voice_models
def test_real_streaming_partials_and_final() -> None:
    from deskpilot.voice.stt import SherpaStreaming

    engine = SherpaStreaming()
    samples = _sample("ru_phrase_1")
    seen: list[str] = []
    for start in range(0, len(samples), 1600):
        engine.accept(samples[start : start + 1600])
        seen.append(engine.partial())
    assert any(seen)  # text appears before the stream is finished
    assert engine.final().text == "открой блокнот"


@real
@pytest.mark.voice_models
def test_real_vosk_digits() -> None:
    from deskpilot.voice.stt import VoskDigits

    engine = VoskDigits()
    first = engine.transcribe(_sample("ru_digits_1"))
    assert first.text == "315082"
    assert first.confidence is not None and first.confidence > 0.5
    assert engine.transcribe(_sample("ru_digits_2")).text == "9914"
    # The grammar forces digits out of ordinary speech, often with high confidence: callers must
    # compare against the expected challenge code, never trust confidence alone.
    assert len(engine.transcribe(_sample("ru_phrase_1")).text) < 6
