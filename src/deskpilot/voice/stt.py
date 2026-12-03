"""Speech-to-text engines behind two small interfaces. Heavy imports are lazy (voice extra)."""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel, ConfigDict

from deskpilot.voice.models import model_path

if TYPE_CHECKING:
    import numpy as np

SAMPLE_RATE = 16000
_TAIL_S = 0.66  # silence appended before finishing a streaming decode

DIGIT_WORDS: dict[str, str] = {
    "ноль": "0", "нуль": "0", "один": "1", "два": "2", "три": "3", "четыре": "4",
    "пять": "5", "шесть": "6", "семь": "7", "восемь": "8", "девять": "9",
    "zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
}  # fmt: skip
_RU_DIGIT_WORDS = tuple(w for w in DIGIT_WORDS if w.isascii() is False)
_EN_DIGIT_WORDS = tuple(w for w in DIGIT_WORDS if w.isascii())


class VoiceError(Exception):
    """An engine could not start (missing extra or model)."""


class Transcript(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    confidence: float | None = None
    duration_ms: int


class Transcriber(Protocol):
    def transcribe(self, samples: np.ndarray) -> Transcript:
        """`samples`: float32 mono 16 kHz in [-1, 1]."""
        ...


class StreamingRecognizer(Protocol):
    def accept(self, chunk: np.ndarray) -> None: ...

    def partial(self) -> str: ...

    def final(self) -> Transcript: ...


def _duration_ms(samples: np.ndarray) -> int:
    return round(len(samples) * 1000 / SAMPLE_RATE)


def confidence_from_log_probs(text: str, log_probs: Sequence[float] | None) -> float | None:
    """Utterance confidence from the model's own per-token scores, in [0, 1].

    exp(mean token log-prob): the geometric-mean probability of the emitted tokens. Measured on
    SAPI fixtures with GigaAM v3 (sherpa-onnx 2.0.3 `ys_log_probs`): clear phrases 0.91-0.98,
    the same phrase in heavy noise 0.65. Silence, noise and foreign speech decode to empty text,
    which is 0.0 here (their few blank-ish tokens score high, so the text check is what rejects
    them). No scores, or any NaN, means no trustworthy value: None.
    """
    if not text.strip():
        return 0.0
    if not log_probs or any(math.isnan(v) for v in log_probs):
        return None
    mean = min(0.0, sum(log_probs) / len(log_probs))
    return max(0.0, min(1.0, math.exp(mean)))


def _sherpa() -> Any:
    try:
        import sherpa_onnx
    except ImportError as exc:
        raise VoiceError(
            "sherpa-onnx is missing: run `uv sync --extra voice`, then `deskpilot voice download`"
        ) from exc
    return sherpa_onnx


def _model_file(directory: Path, name: str) -> str:
    path = directory / name
    if not path.is_file():
        raise VoiceError(f"model file missing: {path} (run `deskpilot voice download`)")
    return str(path)


class FakeTranscriber:
    """Returns scripted text; also acts as a streaming recognizer for tests."""

    def __init__(self, text: str = "", confidence: float | None = None) -> None:
        self.text = text
        self.confidence = confidence
        self.seen = 0

    def transcribe(self, samples: np.ndarray) -> Transcript:
        return Transcript(
            text=self.text, confidence=self.confidence, duration_ms=_duration_ms(samples)
        )

    def accept(self, chunk: np.ndarray) -> None:
        self.seen += len(chunk)

    def partial(self) -> str:
        return self.text

    def final(self) -> Transcript:
        return Transcript(
            text=self.text,
            confidence=self.confidence,
            duration_ms=round(self.seen * 1000 / SAMPLE_RATE),
        )


class SherpaStreaming:
    """Streaming Russian zipformer: live partial text and a final transcript for one utterance."""

    def __init__(self, directory: Path | None = None, num_threads: int = 2) -> None:
        import numpy

        sherpa = _sherpa()
        root = directory or model_path("streaming")
        self._np = numpy
        self._recognizer = sherpa.OnlineRecognizer.from_transducer(
            tokens=_model_file(root, "tokens.txt"),
            encoder=_model_file(root, "encoder.int8.onnx"),
            decoder=_model_file(root, "decoder.onnx"),
            joiner=_model_file(root, "joiner.int8.onnx"),
            num_threads=num_threads,
            sample_rate=SAMPLE_RATE,
            decoding_method="greedy_search",
        )
        self._stream = self._recognizer.create_stream()
        self._samples = 0

    def _decode(self) -> None:
        while self._recognizer.is_ready(self._stream):
            self._recognizer.decode_stream(self._stream)

    def accept(self, chunk: np.ndarray) -> None:
        self._stream.accept_waveform(SAMPLE_RATE, chunk)
        self._samples += len(chunk)
        self._decode()

    def partial(self) -> str:
        return str(self._recognizer.get_result(self._stream)).strip()

    def final(self) -> Transcript:
        tail = self._np.zeros(int(_TAIL_S * SAMPLE_RATE), dtype=self._np.float32)
        self._stream.accept_waveform(SAMPLE_RATE, tail)
        self._stream.input_finished()
        self._decode()
        text = self.partial()
        duration = round(self._samples * 1000 / SAMPLE_RATE)
        self._stream = self._recognizer.create_stream()
        self._samples = 0
        return Transcript(text=text, confidence=None, duration_ms=duration)

    def transcribe(self, samples: np.ndarray) -> Transcript:
        """Whole-utterance convenience: feed in 100 ms pieces, then finish."""
        step = SAMPLE_RATE // 10
        for start in range(0, len(samples), step):
            self.accept(samples[start : start + step])
        return self.final()


class SherpaOffline:
    """GigaAM v3 transducer: the final transcript for a whole utterance."""

    def __init__(self, directory: Path | None = None, num_threads: int = 4) -> None:
        sherpa = _sherpa()
        root = directory or model_path("final")
        self._recognizer = sherpa.OfflineRecognizer.from_transducer(
            encoder=_model_file(root, "encoder.int8.onnx"),
            decoder=_model_file(root, "decoder.onnx"),
            joiner=_model_file(root, "joiner.onnx"),
            tokens=_model_file(root, "tokens.txt"),
            num_threads=num_threads,
            sample_rate=SAMPLE_RATE,
            feature_dim=64,
            decoding_method="greedy_search",
            model_type="nemo_transducer",
        )

    def transcribe(self, samples: np.ndarray) -> Transcript:
        stream = self._recognizer.create_stream()
        stream.accept_waveform(SAMPLE_RATE, samples)
        self._recognizer.decode_stream(stream)
        result = stream.result
        text = str(result.text).strip()
        scores = getattr(result, "ys_log_probs", None)
        return Transcript(
            text=text,
            confidence=confidence_from_log_probs(text, scores),
            duration_ms=_duration_ms(samples),
        )


def digits_from_words(words: list[str]) -> str:
    """Digit characters for known digit words; anything else is dropped."""
    return "".join(DIGIT_WORDS[w] for w in words if w in DIGIT_WORDS)


class VoskDigits:
    """Vosk small model restricted to a digit-word grammar. Text is the digit string."""

    def __init__(self, directory: Path | None = None, language: str = "ru") -> None:
        try:
            import vosk
        except ImportError as exc:
            raise VoiceError(
                "vosk is missing: run `uv sync --extra voice`, then `deskpilot voice download`"
            ) from exc
        import numpy

        root = directory or model_path("digits")
        if not root.is_dir():
            raise VoiceError(f"model missing: {root} (run `deskpilot voice download`)")
        vosk.SetLogLevel(-1)
        self._np = numpy
        self._vosk = vosk
        self._model = vosk.Model(str(root))
        words = _RU_DIGIT_WORDS if language == "ru" else _EN_DIGIT_WORDS
        self._grammar = json.dumps([*words, "[unk]"], ensure_ascii=False)

    def transcribe(self, samples: np.ndarray) -> Transcript:
        recognizer = self._vosk.KaldiRecognizer(self._model, SAMPLE_RATE, self._grammar)
        recognizer.SetWords(True)
        pcm = (self._np.clip(samples, -1.0, 1.0) * 32767).astype(self._np.int16).tobytes()
        recognizer.AcceptWaveform(pcm)
        words = json.loads(recognizer.FinalResult()).get("result", [])
        known = [w for w in words if w["word"] in DIGIT_WORDS]
        confidence = min((float(w["conf"]) for w in known), default=None)
        return Transcript(
            text=digits_from_words([w["word"] for w in known]),
            confidence=confidence,
            duration_ms=_duration_ms(samples),
        )
