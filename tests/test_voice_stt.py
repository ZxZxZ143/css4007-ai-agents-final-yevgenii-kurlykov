"""STT interfaces, fixtures and (opt-in) real-model tests."""

import io
import math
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
    confidence_from_log_probs,
    digits_from_words,
)


def test_confidence_is_geometric_mean_probability() -> None:
    assert confidence_from_log_probs("да", [math.log(0.9)] * 3) == pytest.approx(0.9)
    assert confidence_from_log_probs("да", [math.log(0.5), math.log(0.8)]) == pytest.approx(
        math.sqrt(0.4)
    )


def test_confidence_bounds_and_missing_scores() -> None:
    assert confidence_from_log_probs("да", [0.5, 0.3]) == 1.0  # positive log-probs are clamped
    assert confidence_from_log_probs("да", [-math.inf]) == 0.0
    assert confidence_from_log_probs("да", [-1e9]) == 0.0
    assert confidence_from_log_probs("да", None) is None
    assert confidence_from_log_probs("да", []) is None
    assert confidence_from_log_probs("да", [-0.1, math.nan]) is None
    assert confidence_from_log_probs("", [-0.1]) == 0.0
    assert confidence_from_log_probs("  ", None) == 0.0


def test_offline_engine_reads_scores_from_result_object() -> None:
    from types import SimpleNamespace

    from deskpilot.voice.stt import SherpaOffline

    class Stream:
        def __init__(self, result: object) -> None:
            self.result = result

        def accept_waveform(self, rate: int, samples: np.ndarray) -> None: ...

    class Recognizer:
        def __init__(self, result: object) -> None:
            self.result = result

        def create_stream(self) -> Stream:
            return Stream(self.result)

        def decode_stream(self, stream: Stream) -> None: ...

    engine = object.__new__(SherpaOffline)
    samples = np.zeros(16000, dtype=np.float32)
    engine._recognizer = Recognizer(  # type: ignore[attr-defined]
        SimpleNamespace(text=" ok ", ys_log_probs=[math.log(0.8)])
    )
    got = engine.transcribe(samples)
    assert got.text == "ok" and got.confidence == pytest.approx(0.8)
    engine._recognizer = Recognizer(SimpleNamespace(text="ok"))  # type: ignore[attr-defined]
    assert engine.transcribe(samples).confidence is None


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


@real
@pytest.mark.voice_models
@pytest.mark.parametrize("name", ["ru_confirm_42", "ru_confirm_73", "ru_confirm_yes"])
def test_real_final_confirm_phrases_pass_voice_threshold(name: str) -> None:
    from deskpilot.voice.stt import SherpaOffline

    result = SherpaOffline().transcribe(_sample(name))
    assert "подтвержда" in result.text
    assert result.confidence is not None and result.confidence >= 0.8


@real
@pytest.mark.voice_models
def test_real_final_noise_silence_and_foreign_speech_fail_threshold() -> None:
    from deskpilot.voice.stt import SherpaOffline

    engine = SherpaOffline()
    rng = np.random.default_rng(0)
    clear = _sample("ru_confirm_42")
    cases = {
        "silence": np.zeros(32000, dtype=np.float32),
        "noise": (rng.standard_normal(32000) * 0.05).astype(np.float32),
        "english": _sample("en_phrase_1"),
        "reversed": clear[::-1].copy(),
        "buried": (clear + rng.standard_normal(len(clear)) * 0.15).clip(-1, 1).astype(np.float32),
    }
    for name, samples in cases.items():
        confidence = engine.transcribe(samples).confidence
        assert confidence is None or confidence < 0.8, name
