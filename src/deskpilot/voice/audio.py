"""Microphone capture and a simple energy endpointer. Audio stays in memory.

`MicSource` opens a `sounddevice` input stream (16 kHz mono float32) and hands out chunks from a
bounded queue, so a slow consumer drops the oldest audio instead of growing memory. `sounddevice`
is imported only when a stream opens (voice extra). Nothing is written to disk unless the caller
asks for it with `save_wav` (the debug flag).
"""

from __future__ import annotations

import threading
import wave
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    import numpy as np

SAMPLE_RATE = 16000
CHUNK_S = 0.1
CHUNK_SAMPLES = int(SAMPLE_RATE * CHUNK_S)
MAX_UTTERANCE_S = 30.0
_QUEUE_CHUNKS = 100  # 10 s of audio waiting for the consumer, at most


class AudioError(Exception):
    """The microphone could not be used (extra missing, no device, stream failure)."""


class AudioSource(Protocol):
    def start(self) -> None: ...

    def read(self, timeout_s: float) -> np.ndarray | None:
        """The next chunk of float32 mono samples, or None if none arrived in time."""
        ...

    def close(self) -> None:
        """Release the device. Idempotent."""
        ...


class MicSource:
    def __init__(self, device: int | str | None = None) -> None:
        self._device = device
        self._chunks: deque[np.ndarray] = deque(maxlen=_QUEUE_CHUNKS)
        self._ready = threading.Condition()
        self._stream: object | None = None

    def start(self) -> None:
        try:
            import sounddevice
        except (ImportError, OSError) as exc:  # OSError: PortAudio library missing
            raise AudioError("sounddevice is missing: run `uv sync --extra voice`") from exc
        try:
            stream = sounddevice.InputStream(
                samplerate=SAMPLE_RATE,
                channels=1,
                dtype="float32",
                blocksize=CHUNK_SAMPLES,
                device=self._device,
                callback=self._on_audio,
            )
            stream.start()
        except Exception as exc:
            raise AudioError(
                "microphone unavailable: check the device and Windows privacy"
            ) from exc
        self._stream = stream

    def _on_audio(self, indata: np.ndarray, frames: int, time: object, status: object) -> None:
        with self._ready:
            self._chunks.append(indata[:, 0].copy())
            self._ready.notify()

    def read(self, timeout_s: float) -> np.ndarray | None:
        with self._ready:
            if not self._chunks:
                self._ready.wait(timeout_s)
            return self._chunks.popleft() if self._chunks else None

    def close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is None:
            return
        try:
            stream.abort()  # type: ignore[attr-defined]
        finally:
            stream.close()  # type: ignore[attr-defined]


class ArraySource:
    """Plays a recording chunk by chunk, then silence, like a quiet microphone (tests, demos)."""

    def __init__(self, samples: np.ndarray) -> None:
        self._samples = samples
        self._at = 0
        self.started = False
        self.closed = False

    def start(self) -> None:
        self.started = True

    def read(self, timeout_s: float) -> np.ndarray | None:
        chunk = self._samples[self._at : self._at + CHUNK_SAMPLES]
        self._at += CHUNK_SAMPLES
        if len(chunk) < CHUNK_SAMPLES:
            import numpy

            chunk = numpy.concatenate([chunk, numpy.zeros(CHUNK_SAMPLES - len(chunk), "float32")])
        return chunk

    def close(self) -> None:
        self.closed = True


class Endpointer:
    """Energy VAD: ends an utterance after `end_silence_s` of quiet that follows speech.

    `feed` returns True when listening should stop: speech ended, or no speech started within
    `start_timeout_s`. `speech_seen` tells the two apart.
    """

    def __init__(
        self,
        threshold: float = 0.01,
        end_silence_s: float = 1.0,
        start_timeout_s: float = 8.0,
        min_speech_s: float = 0.2,
    ) -> None:
        self._threshold = threshold
        self._end = end_silence_s
        self._start_timeout = start_timeout_s
        self._min_speech = min_speech_s
        self._elapsed = 0.0
        self._speech = 0.0
        self._quiet = 0.0
        self.speech_seen = False

    def feed(self, chunk: np.ndarray) -> bool:
        import numpy

        seconds = len(chunk) / SAMPLE_RATE
        self._elapsed += seconds
        rms = (
            float(numpy.sqrt(numpy.mean(numpy.square(chunk, dtype="float64"))))
            if len(chunk)
            else 0.0
        )
        if rms >= self._threshold:
            self._speech += seconds
            self._quiet = 0.0
            self.speech_seen = self.speech_seen or self._speech >= self._min_speech
            return False
        self._quiet += seconds
        if self.speech_seen:
            return self._quiet >= self._end
        return self._elapsed >= self._start_timeout


def save_wav(samples: np.ndarray, directory: Path, name: str) -> Path:
    """Debug only: write 16-bit mono WAV into `directory` (created if needed)."""
    import numpy

    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.wav"
    pcm = (numpy.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(pcm)
    return path
