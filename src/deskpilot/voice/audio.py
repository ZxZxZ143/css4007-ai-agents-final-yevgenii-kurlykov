"""Microphone capture and a simple energy endpointer. Audio stays in memory.

`MicSource` opens a `sounddevice` input stream (16 kHz mono float32) and hands out chunks from a
bounded queue, so a slow consumer drops the oldest audio instead of growing memory. `sounddevice`
is imported only when a stream opens (voice extra). Nothing is written to disk unless the caller
asks for it with `save_wav` (the debug flag).
"""

from __future__ import annotations

import threading
import time
import wave
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    import numpy as np

SAMPLE_RATE = 16000
CHUNK_S = 0.1
CHUNK_SAMPLES = int(SAMPLE_RATE * CHUNK_S)
MAX_UTTERANCE_S = 30.0
_QUEUE_CHUNKS = 100  # 10 s of audio waiting for the consumer, at most
ABS_MIN = 0.002  # below this RMS a chunk is never speech, whatever the room level
LEVEL_RATIO = 1.8  # speech must be this many times louder than the room
STEADY_CHUNKS = 12  # 1.2 s: a level this steady is the room, not a voice
STEADY_SPREAD = 1.4
ZERO_LIMIT_S = 5.0  # a microphone that delivers only exact zeros for this long is muted
_FLOOR_UP, _FLOOR_DOWN = 0.03, 0.3


class AudioError(Exception):
    """The microphone could not be used (extra missing, no device, stream failure)."""


class MicSilent(AudioError):
    """The device delivers exact zeros: muted in Windows, or the wrong device."""


def rms_of(chunk: np.ndarray) -> float:
    import numpy

    if not len(chunk):
        return 0.0
    return float(numpy.sqrt(numpy.mean(numpy.square(chunk, dtype="float64"))))


class LevelTracker:
    """Room level and the speech threshold above it, measured from the audio itself.

    The floor is learned only from chunks that are not speech (slowly up, quickly down). A level
    that stays steady for 1.2 s is the room whatever its size, so a noisy room is learned even
    when the first chunk is already above the absolute minimum. `floor` is None until measured.
    """

    def __init__(self, floor: float | None = None) -> None:
        self.floor = floor
        self.calibrated_now = False  # the last `observe` took a steady level for the room
        self.steady_s = 0.0  # how long that steady stretch was, when `calibrated_now`
        self._recent: deque[float] = deque(maxlen=STEADY_CHUNKS)

    @property
    def threshold(self) -> float:
        return max(ABS_MIN, LEVEL_RATIO * (self.floor or 0.0))

    def observe(self, rms: float) -> bool:
        """Feed one chunk's RMS; True when it is speech-like (louder than the room)."""
        self.calibrated_now = False
        loud = rms >= self.threshold
        self._recent.append(rms)
        if not loud:
            self._learn(rms)
            return False
        recent = self._recent
        if len(recent) == STEADY_CHUNKS and max(recent) <= STEADY_SPREAD * max(min(recent), 1e-9):
            self.floor = sum(recent) / len(recent)
            self.steady_s = len(recent) * CHUNK_S
            self.calibrated_now = True
            return False
        return True

    def _learn(self, rms: float) -> None:
        if self.floor is None:
            self.floor = rms
        else:
            self.floor += (_FLOOR_DOWN if rms < self.floor else _FLOOR_UP) * (rms - self.floor)


class ZeroWatch:
    """Wall-clock watch for a device that sends only exact zeros."""

    def __init__(self, limit_s: float | None = None) -> None:
        self._limit = ZERO_LIMIT_S if limit_s is None else limit_s
        self._since: float | None = None
        self._heard = False  # real sound came from this open device

    def dead(self, chunk: np.ndarray) -> bool:
        if self._heard or (len(chunk) and chunk.any()):
            self._since, self._heard = None, True  # a noise-gated device may send zeros later
            return False
        now = time.monotonic()
        self._since = self._since if self._since is not None else now
        return now - self._since >= self._limit


class AudioSource(Protocol):
    def start(self) -> None: ...

    def read(self, timeout_s: float) -> np.ndarray | None:
        """The next chunk of float32 mono samples, or None if none arrived in time."""
        ...

    def close(self) -> None:
        """Release the device. Idempotent."""
        ...


class MicSource:
    """Default or chosen input at 16 kHz; if the device refuses that, at its own rate, resampled."""

    def __init__(self, device: int | str | None = None) -> None:
        self._device = device
        self._chunks: deque[np.ndarray] = deque(maxlen=_QUEUE_CHUNKS)
        self._ready = threading.Condition()
        self._stream: object | None = None
        self._rate = SAMPLE_RATE
        self.device_name = ""

    def start(self) -> None:
        try:
            import sounddevice
        except (ImportError, OSError) as exc:  # OSError: PortAudio library missing
            raise AudioError("sounddevice is missing: run `uv sync --extra voice`") from exc
        try:
            try:
                self._open(sounddevice, SAMPLE_RATE)
            except Exception:
                info = sounddevice.query_devices(self._device, "input")
                rate = int(info["default_samplerate"])
                if rate == SAMPLE_RATE or rate < 8000:
                    raise
                self._open(sounddevice, rate)
            self._name(sounddevice)
        except Exception as exc:
            raise AudioError(
                "microphone unavailable: check the device and Windows privacy"
            ) from exc

    def _open(self, sounddevice: Any, rate: int) -> None:
        stream = sounddevice.InputStream(
            samplerate=rate,
            channels=1,
            dtype="float32",
            blocksize=round(rate * CHUNK_S),
            device=self._device,
            callback=self._on_audio,
        )
        stream.start()
        self._rate = rate
        self._stream = stream

    def _name(self, sounddevice: Any) -> None:
        try:
            self.device_name = str(sounddevice.query_devices(self._device, "input")["name"])
        except Exception:
            self.device_name = ""

    def _on_audio(self, indata: np.ndarray, frames: int, time: object, status: object) -> None:
        chunk = indata[:, 0].copy()
        if self._rate != SAMPLE_RATE:
            chunk = resample(chunk, self._rate)
        with self._ready:
            self._chunks.append(chunk)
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


def resample(chunk: np.ndarray, rate: int) -> np.ndarray:
    """One 100 ms chunk from `rate` to 16 kHz: box filter against aliasing, then interpolation."""
    import numpy

    width = max(1, round(rate / SAMPLE_RATE))
    if width > 1:
        chunk = numpy.convolve(chunk, numpy.full(width, 1.0 / width, "float32"), mode="same")
    source = numpy.arange(len(chunk))
    target = numpy.linspace(0, len(chunk), CHUNK_SAMPLES, endpoint=False)
    return numpy.interp(target, source, chunk).astype("float32")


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
    """Energy VAD on the measured room level: ends an utterance after `end_silence_s` of quiet
    that follows speech.

    `feed` returns True when listening should stop: speech ended, or no speech started within
    `start_timeout_s`. `speech_seen` tells the two apart. `floor` seeds the room level (for
    example from the wake detector); otherwise it is measured from the first chunks.
    """

    def __init__(
        self,
        end_silence_s: float = 1.0,
        start_timeout_s: float = 8.0,
        min_speech_s: float = 0.2,
        floor: float | None = None,
    ) -> None:
        self.level = LevelTracker(floor)
        self._end = end_silence_s
        self._start_timeout = start_timeout_s
        self._min_speech = min_speech_s
        self._elapsed = 0.0
        self._speech = 0.0
        self._quiet = 0.0
        self.speech_seen = False

    def seed(self, floor: float | None) -> None:
        """Take the room level measured before this capture (only while none is known)."""
        if floor is not None and self.level.floor is None:
            self.level.floor = floor

    def feed(self, chunk: np.ndarray) -> bool:
        seconds = len(chunk) / SAMPLE_RATE
        self._elapsed += seconds
        if self.level.observe(rms_of(chunk)):
            self._speech += seconds
            self._quiet = 0.0
            self.speech_seen = self.speech_seen or self._speech >= self._min_speech
            return False
        calibrated = self.level.calibrated_now
        if calibrated and self._elapsed <= STEADY_CHUNKS * CHUNK_S + 0.05:
            # nothing but a steady level since the start: the "speech" so far was the room
            self._speech, self.speech_seen = 0.0, False
        self._quiet += seconds
        if calibrated:  # the quiet began with the steady stretch, not when it was recognised
            self._quiet = max(self._quiet, self.level.steady_s)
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
