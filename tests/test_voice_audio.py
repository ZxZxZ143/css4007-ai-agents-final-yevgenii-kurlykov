"""Audio capture helpers: endpointing, bounded buffer, device lifecycle, debug WAV."""

import sys
import types
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from deskpilot.voice import audio
from deskpilot.voice.audio import ArraySource, AudioError, Endpointer, MicSource, save_wav
from deskpilot.voice.bench import FIXTURE_DIR, read_wav

CHUNK = audio.CHUNK_SAMPLES


def loud(n: int = CHUNK) -> np.ndarray:
    return np.full(n, 0.2, dtype=np.float32)


def quiet(n: int = CHUNK) -> np.ndarray:
    return np.zeros(n, dtype=np.float32)


def test_endpointer_ends_after_silence_that_follows_speech() -> None:
    ep = Endpointer(end_silence_s=0.5)
    assert not any(ep.feed(loud()) for _ in range(5))
    assert ep.speech_seen
    ends = [ep.feed(quiet()) for _ in range(6)]
    assert ends == [False, False, False, False, True, True]


def test_endpointer_gives_up_when_nobody_speaks() -> None:
    ep = Endpointer(start_timeout_s=1.0)
    ends = [ep.feed(quiet()) for _ in range(12)]
    assert ends.index(True) in (9, 10) and not ep.speech_seen  # float sums


def test_endpointer_ignores_a_click() -> None:
    ep = Endpointer(min_speech_s=0.2, start_timeout_s=1.0)
    ep.feed(loud(CHUNK // 4))
    assert not ep.speech_seen


def test_endpointer_on_a_real_fixture_recording() -> None:
    samples = read_wav(FIXTURE_DIR / "ru_phrase_1.wav")
    source, ep = ArraySource(samples), Endpointer()
    chunks = 0
    while True:
        chunks += 1
        chunk = source.read(0.1)
        assert chunk is not None and chunks < 200
        if ep.feed(chunk):
            break
    assert ep.speech_seen
    assert chunks * CHUNK >= len(samples)  # it waited for the end of the phrase


def test_array_source_pads_then_plays_silence() -> None:
    source = ArraySource(loud(CHUNK + 10))
    source.start()
    chunks = [source.read(0.1) for _ in range(3)]
    assert all(c is not None and len(c) == CHUNK for c in chunks)
    assert chunks[1] is not None and chunks[1][9] == np.float32(0.2) and chunks[1][10] == 0
    assert chunks[2] is not None and not chunks[2].any()
    source.close()
    assert source.started and source.closed


def test_save_wav_round_trip(tmp_path: Path) -> None:
    samples = read_wav(FIXTURE_DIR / "ru_digits_1.wav")
    path = save_wav(samples, tmp_path / "dbg", "one")
    with wave.open(str(path), "rb") as wav:
        frames = (wav.getframerate(), wav.getnchannels(), wav.getnframes())
    assert frames == (16000, 1, len(samples))
    assert float(np.abs(read_wav(path) - samples).max()) < 1e-3


class FakeStream:
    instances: list["FakeStream"] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.log: list[str] = []
        FakeStream.instances.append(self)

    def start(self) -> None:
        self.log.append("start")

    def abort(self) -> None:
        self.log.append("abort")

    def close(self) -> None:
        self.log.append("close")


@pytest.fixture
def fake_sounddevice(monkeypatch: pytest.MonkeyPatch) -> type[FakeStream]:
    FakeStream.instances = []
    module = types.ModuleType("sounddevice")
    module.InputStream = FakeStream  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sounddevice", module)
    return FakeStream


def test_mic_source_opens_16k_mono_float32_and_closes_once(
    fake_sounddevice: type[FakeStream],
) -> None:
    mic = MicSource()
    mic.start()
    stream = fake_sounddevice.instances[0]
    assert stream.kwargs["samplerate"] == 16000 and stream.kwargs["channels"] == 1
    assert stream.kwargs["dtype"] == "float32"
    stream.kwargs["callback"](np.full((CHUNK, 1), 0.5, dtype=np.float32), CHUNK, None, None)
    chunk = mic.read(0.01)
    assert chunk is not None and chunk.shape == (CHUNK,) and mic.read(0.01) is None
    mic.close()
    mic.close()
    assert stream.log == ["start", "abort", "close"]


def test_mic_buffer_is_bounded_and_drops_the_oldest(fake_sounddevice: type[FakeStream]) -> None:
    mic = MicSource()
    mic.start()
    callback = fake_sounddevice.instances[0].kwargs["callback"]
    for i in range(500):
        callback(np.full((CHUNK, 1), i, dtype=np.float32), CHUNK, None, None)
    drained = []
    while (c := mic.read(0.0)) is not None:
        drained.append(c)
    assert len(drained) == 100 and drained[-1][0] == 499 and drained[0][0] == 400
    mic.close()


def test_mic_source_reports_a_missing_package(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "sounddevice", None)
    with pytest.raises(AudioError, match="uv sync --extra voice"):
        MicSource().start()


def test_mic_source_reports_a_missing_device(monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken:
        def __init__(self, **_: Any) -> None:
            raise OSError("no device, secret detail")

    module = types.ModuleType("sounddevice")
    module.InputStream = Broken  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sounddevice", module)
    with pytest.raises(AudioError, match="microphone unavailable") as info:
        MicSource().start()
    assert "secret" not in str(info.value)
