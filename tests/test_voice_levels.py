"""FX-11.1: adaptive levels, zero-only microphone, native-rate fallback, auto-submit. Offline."""

import os
import sys
import time
import types
from typing import Any

import numpy as np
import pytest
from test_voice_controller import SPEECH, Host, Rig
from test_voice_wake import FakeStream

from deskpilot.ui import app, protocol
from deskpilot.voice import audio, models
from deskpilot.voice import controller as controller_module
from deskpilot.voice.audio import (
    CHUNK_SAMPLES,
    SAMPLE_RATE,
    AudioError,
    Endpointer,
    LevelTracker,
    MicSilent,
    MicSource,
    ZeroWatch,
    resample,
)
from deskpilot.voice.controller import VoiceOptions
from deskpilot.voice.stt import Transcript
from deskpilot.voice.wake import WakeDetector
from deskpilot.voice.wake_bench import RATES, VOICES, Job, synthesize

RNG = np.random.default_rng(7)


def noise(seconds: float, rms: float) -> np.ndarray:
    return (RNG.standard_normal(int(seconds * SAMPLE_RATE)) * rms).astype("float32")


def voice(seconds: float, peak_rms: float) -> np.ndarray:
    """Speech-like: two harmonics under a 3 Hz envelope; the loudest 100 ms chunk has `peak_rms`."""
    t = np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE
    wave = (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t)) * (
        np.sin(2 * np.pi * 150 * t) + 0.5 * np.sin(2 * np.pi * 450 * t)
    )
    chunks = wave[: len(wave) // CHUNK_SAMPLES * CHUNK_SAMPLES].reshape(-1, CHUNK_SAMPLES)
    loudest = float(np.sqrt((chunks.astype("float64") ** 2).mean(axis=1)).max())
    return (wave / loudest * peak_rms).astype("float32")


def mix(*parts: np.ndarray, room: float = 0.0) -> np.ndarray:
    audio_ = np.concatenate(parts)
    return (audio_ + noise(len(audio_) / SAMPLE_RATE, room)) if room else audio_


def chunks_of(samples: np.ndarray) -> list[np.ndarray]:
    pad = -len(samples) % CHUNK_SAMPLES
    samples = np.concatenate([samples, np.zeros(pad, "float32")])
    return list(samples.reshape(-1, CHUNK_SAMPLES))


def end_of(endpointer: Endpointer, samples: np.ndarray) -> float | None:
    """Seconds into `samples` at which listening stops, or None."""
    for index, chunk in enumerate(chunks_of(samples)):
        if endpointer.feed(chunk):
            return (index + 1) * audio.CHUNK_S
    return None


# ---- endpointer ---------------------------------------------------------------------------


def test_quiet_speech_in_a_quiet_room_is_heard_and_ends_about_one_second_after() -> None:
    samples = mix(
        np.zeros(8000, "float32"), voice(2.0, 0.004), np.zeros(5 * SAMPLE_RATE, "float32")
    )
    ep = Endpointer()
    end = end_of(ep, mix(samples, room=0.0003))
    assert ep.speech_seen
    assert end is not None and 3.3 <= end <= 3.8  # speech ends at 2.5 s


def test_steady_room_noise_with_speech_still_ends_about_one_second_after() -> None:
    samples = mix(
        np.zeros(2 * SAMPLE_RATE, "float32"),
        voice(2.0, 0.06),
        np.zeros(5 * SAMPLE_RATE, "float32"),
        room=0.015,
    )
    ep = Endpointer()
    end = end_of(ep, samples)
    assert ep.speech_seen
    assert end is not None and 4.9 <= end <= 5.6  # speech ends at 4.0 s


def test_noise_alone_is_not_speech_and_times_out() -> None:
    ep = Endpointer(start_timeout_s=4.0)
    end = end_of(ep, noise(8, 0.015))
    assert not ep.speech_seen and end is not None and 3.9 <= end <= 4.1


def test_speech_as_the_very_first_chunk_is_not_taken_for_the_room() -> None:
    samples = mix(voice(2.0, 0.02), np.zeros(4 * SAMPLE_RATE, "float32"), room=0.0005)
    ep = Endpointer()
    end = end_of(ep, samples)
    assert ep.speech_seen and end is not None and 2.9 <= end <= 3.6
    assert ep.level.floor is not None and ep.level.floor < 0.002  # learned after the speech


def test_a_pause_of_0_6_seconds_inside_a_goal_does_not_end_it() -> None:
    pause = np.zeros(int(0.6 * SAMPLE_RATE), "float32")
    samples = mix(
        voice(1.5, 0.01), pause, voice(1.5, 0.01), np.zeros(4 * SAMPLE_RATE, "float32"), room=0.002
    )
    ep = Endpointer()
    end = end_of(ep, samples)
    assert end is not None and end > 3.6 + 0.9  # only after the second part (ends at 3.6 s)


def test_near_silence_is_never_speech() -> None:
    ep = Endpointer(start_timeout_s=5.0)
    end_of(ep, noise(5, 0.0006))
    assert not ep.speech_seen and not LevelTracker(0.0).observe(0.0015)


def test_a_seeded_floor_is_used_at_once_and_only_while_unknown() -> None:
    ep = Endpointer(floor=0.015)
    assert not any(ep.feed(c) for c in chunks_of(noise(1, 0.015)))
    assert not ep.speech_seen  # no calibration time needed
    ep = Endpointer()
    ep.seed(0.015)
    ep.seed(0.001)
    assert ep.level.floor == 0.015


def test_the_room_level_follows_a_louder_room() -> None:
    tracker = LevelTracker(0.001)
    loud = [tracker.observe(0.02) for _ in range(40)]
    assert loud[0] and not loud[-1] and tracker.floor is not None and tracker.floor > 0.015


# ---- wake gate ------------------------------------------------------------------------------


class Hears:
    """Recognizer fake: the phrase is "heard" after six decoded chunks clearly above `floor`."""

    def __init__(self, floor: float = 0.0) -> None:
        self.floor = floor
        self.accepted = 0

    def accept(self, chunk: np.ndarray) -> None:
        self.accepted += float(np.sqrt(np.mean(chunk**2))) > self.floor

    def partial(self) -> str:
        return "джарвис" if self.accepted >= 6 else ""

    def final(self) -> Transcript:
        text, self.accepted = self.partial(), 0
        return Transcript(text=text, duration_ms=0)


def feed(detector: WakeDetector, samples: np.ndarray) -> Any:
    for chunk in chunks_of(samples):
        match = detector.feed(chunk)
        if match is not None:
            return match
    return None


@pytest.mark.parametrize(("peak", "room"), [(0.004, 0.0003), (0.01, 0.0035), (0.06, 0.015)])
def test_the_gate_opens_for_quiet_speech_and_for_speech_in_noise(peak: float, room: float) -> None:
    detector = WakeDetector("Джарвис", Hears(1.5 * room))
    lead = mix(np.zeros(3 * SAMPLE_RATE, "float32"), room=room)
    assert feed(detector, lead) is None
    speech = mix(voice(2.0, peak), room=room)
    assert feed(detector, speech) is not None


@pytest.mark.parametrize("room", [0.0, 0.0006])
def test_digital_silence_and_near_silence_are_never_decoded(room: float) -> None:
    stream = FakeStream()
    detector = WakeDetector("Джарвис", stream)
    for chunk in chunks_of(mix(np.zeros(60 * SAMPLE_RATE, "float32"), room=room)):
        detector.feed(chunk)
    assert stream.accepted == 0


def test_decoding_count_in_steady_noise_stops_after_calibration() -> None:
    stream = FakeStream()
    detector = WakeDetector("Джарвис", stream)
    for chunk in chunks_of(noise(30, 0.015)):
        detector.feed(chunk)
    assert stream.accepted < 40  # about 1.5 s of calibration, then the gate stays shut
    assert detector.floor is not None and 0.012 < detector.floor < 0.018


def test_speech_first_after_opening_does_not_set_the_floor() -> None:
    detector = WakeDetector("Джарвис", Hears())
    feed(detector, voice(1.0, 0.05))
    assert detector.floor is None or detector.floor < 0.002
    feed(detector, np.zeros(2 * SAMPLE_RATE, "float32"))
    assert detector.floor is not None and detector.floor < 0.002


# ---- zero-only microphone -----------------------------------------------------------------


def test_zero_watch_fires_only_after_the_limit_and_resets_on_any_sound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]
    monkeypatch.setattr(audio.time, "monotonic", lambda: now[0])
    watch = ZeroWatch(5.0)
    zeros = np.zeros(CHUNK_SAMPLES, "float32")
    assert [watch.dead(zeros), (now.__setitem__(0, 104.9), watch.dead(zeros))[1]] == [False, False]
    now[0] = 105.1
    assert watch.dead(zeros)
    assert not watch.dead(np.full(CHUNK_SAMPLES, 1e-4, "float32"))
    assert not watch.dead(zeros)


def test_push_to_talk_on_a_zero_microphone_says_muted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(audio, "ZERO_LIMIT_S", 0.3)

    class Slow(audio.ArraySource):
        def read(self, timeout_s: float) -> np.ndarray | None:
            time.sleep(0.01)  # a real device delivers in real time
            return super().read(timeout_s)

    rig = Rig(make_endpointer=lambda: Endpointer(start_timeout_s=100))
    rig.controller._make_source = lambda: rig.sources.append(Slow(SPEECH * 0)) or rig.sources[-1]  # type: ignore[assignment]
    rig.start()
    message = rig.events.wait(protocol.UiError).message
    assert message == controller_module._TEXT["ru"]["muted"]
    rig.idle()
    assert rig.sources[0].closed and rig.events.of(protocol.VoiceFinal) == []


def test_mic_silent_is_an_audio_error() -> None:
    assert issubclass(MicSilent, AudioError)


# ---- device: native-rate fallback ---------------------------------------------------------


class RateStream:
    opened: list[dict[str, Any]] = []

    def __init__(self, **kwargs: Any) -> None:
        if kwargs["samplerate"] == SAMPLE_RATE:
            raise OSError("invalid sample rate")
        self.kwargs = kwargs
        RateStream.opened.append(kwargs)

    def start(self) -> None: ...

    def abort(self) -> None: ...

    def close(self) -> None: ...


def test_a_device_that_refuses_16k_is_opened_at_its_own_rate_and_resampled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    RateStream.opened = []
    module = types.ModuleType("sounddevice")
    module.InputStream = RateStream  # type: ignore[attr-defined]
    module.query_devices = lambda device, kind: {  # type: ignore[attr-defined]
        "default_samplerate": 48000.0,
        "name": "Fake array",
    }
    monkeypatch.setitem(sys.modules, "sounddevice", module)
    mic = MicSource()
    mic.start()
    opened = RateStream.opened[0]
    assert opened["samplerate"] == 48000 and opened["blocksize"] == 4800
    assert mic.device_name == "Fake array"
    t = np.arange(4800) / 48000
    tone = (0.1 * np.sin(2 * np.pi * 400 * t)).astype("float32")[:, None]
    opened["callback"](tone, 4800, None, None)
    chunk = mic.read(0.01)
    assert chunk is not None and len(chunk) == CHUNK_SAMPLES and chunk.dtype == np.float32
    assert 0.06 < float(np.sqrt(np.mean(chunk**2))) < 0.075  # 0.1 / sqrt(2), level kept
    mic.close()


def test_resample_keeps_length_and_level_for_44100() -> None:
    t = np.arange(4410) / 44100
    out = resample((0.2 * np.sin(2 * np.pi * 300 * t)).astype("float32"), 44100)
    assert len(out) == CHUNK_SAMPLES and 0.13 < float(np.sqrt(np.mean(out**2))) < 0.15


# ---- auto-submit --------------------------------------------------------------------------


class QuestionHost(Host):
    def __init__(self, busy: bool = True) -> None:
        super().__init__(busy)
        self.awaiting_answer = True
        self.question_answers: list[str] = []

    def answer_question(self, text: str) -> bool:
        self.question_answers.append(text)
        return True


def test_a_spoken_goal_is_sent_once_at_the_end_of_speech_by_default() -> None:
    rig = Rig()
    assert rig.controller._options.auto_submit is True
    rig.start()
    final = rig.events.wait(protocol.VoiceFinal)
    rig.idle()
    assert final.submitted
    assert rig.host.commands == [protocol.SubmitGoal(text="открой блокнот")]  # exactly one


def test_with_auto_submit_off_the_text_waits_for_enter_and_switching_applies_at_once() -> None:
    rig = Rig(options=VoiceOptions(auto_submit=False))
    rig.start()
    assert not rig.events.wait(protocol.VoiceFinal).submitted
    rig.idle()
    assert rig.host.commands == []
    rig.controller.set_auto_submit(True)
    rig.start()
    assert rig.events.wait(protocol.VoiceFinal).submitted
    rig.idle()
    assert rig.host.commands == [protocol.SubmitGoal(text="открой блокнот")]


def test_a_spoken_answer_to_a_question_is_sent_at_once_and_only_as_an_answer() -> None:
    host = QuestionHost()
    rig = Rig(host=host)
    rig.start()  # busy, but the run waits for an answer: the microphone opens
    final = rig.events.wait(protocol.VoiceFinal)
    rig.idle()
    assert final.submitted
    assert host.question_answers == ["открой блокнот"] and host.commands == []
    assert host.answers == []


def test_a_question_answer_waits_for_enter_when_auto_submit_is_off() -> None:
    host = QuestionHost()
    rig = Rig(host=host, options=VoiceOptions(auto_submit=False))
    rig.start()
    assert not rig.events.wait(protocol.VoiceFinal).submitted
    rig.idle()
    assert host.question_answers == [] and host.commands == []


def test_auto_submit_never_answers_an_approval() -> None:
    host = QuestionHost(busy=True)
    rig = Rig(host=host)
    rig.start("approval", "a1")
    rig.events.wait(protocol.VoiceFinal)
    rig.idle()
    assert host.question_answers == [] and host.commands == []
    assert len(host.answers) == 1 and host.answers[0][0] == "a1"  # the approval store decides


def test_a_busy_run_without_a_question_still_refuses_a_spoken_goal() -> None:
    rig = Rig(host=Host(busy=True))
    rig.start()
    assert rig.events.wait(protocol.UiError).message
    assert rig.sources == []


# ---- real engines on quiet synthetic speech (manual: DESKPILOT_VOICE_MODELS=1) -------------

_REAL = (
    os.environ.get("DESKPILOT_VOICE_MODELS") == "1"
    and sys.platform == "win32"
    and all(models.is_installed(s) for s in models.MANIFEST)
)


@pytest.mark.voice_models
@pytest.mark.skipif(not _REAL, reason="needs models, Windows voices and DESKPILOT_VOICE_MODELS=1")
@pytest.mark.parametrize(("level", "text", "goal"), [
    (0.006, "Джарвис, открой блокнот", "открой блокнот"),
    (0.02, "Джарвис, открой блокнот", "открой блокнот"),
    (0.02, "Сервис не отвечает уже час", None),
])  # fmt: skip
def test_real_engines_hear_quiet_speech_in_room_noise(
    level: float, text: str, goal: str | None, tmp_path: Any
) -> None:
    from test_voice_wake_controller import Room

    voice_ = VOICES[0]
    speech = synthesize([Job(voice=voice_, rate=RATES[voice_.engine][1], text=text)], tmp_path)[0]
    frames = [speech[i : i + CHUNK_SAMPLES] for i in range(0, len(speech) - CHUNK_SAMPLES, 1600)]
    rms = np.array([np.sqrt(np.mean(f**2)) for f in frames])
    active = float(np.sqrt(np.mean(rms[rms > 0.2 * rms.max()] ** 2)))
    room_noise = 0.0035
    signal = np.concatenate([np.zeros(2 * SAMPLE_RATE, "float32"), speech / active * level])
    signal = np.concatenate([signal, np.zeros(int(2.5 * SAMPLE_RATE), "float32")])
    signal = (signal + noise(len(signal) / SAMPLE_RATE, room_noise)[: len(signal)]).astype(
        "float32"
    )
    room, host = Room(), Host()
    room.play(signal)
    ctl = controller_module.VoiceController(
        host, lambda event: None, VoiceOptions(wake_enabled=True), make_source=room.source
    )
    try:
        ctl.start_wake()
        end = time.monotonic() + 90
        while time.monotonic() < end and not host.commands:
            if goal is None and room.opened and not room.pending():
                time.sleep(2.0)  # the utterance has ended and been decoded
                break
            time.sleep(0.05)
        got = [c.text for c in host.commands if isinstance(c, protocol.SubmitGoal)]
        assert got == ([goal] if goal else [])  # one goal, or none for speech without the phrase
    finally:
        ctl.close()


# ---- review round 1: end of speech with an unknown or stale room level --------------------


def speech_in_room(lead: float, room: float, peak: float = 0.05) -> tuple[np.ndarray, float]:
    """Noise lead, 1.5 s of speech, 4 s of noise; also when the last speech chunk ends."""
    lead_ = np.zeros(int(lead * SAMPLE_RATE), "float32")
    parts = [lead_, voice(1.5, peak), np.zeros(4 * SAMPLE_RATE, "float32")]
    return mix(*parts, room=room), lead + 1.5


@pytest.mark.parametrize("seed", [None, 0.0003, 0.02])  # unknown, stale quiet, stale loud room
@pytest.mark.parametrize("lead", [0.0, 0.3, 0.5, 0.8, 1.2])
def test_a_fresh_endpointer_ends_within_1_3_s_after_the_last_word(
    lead: float, seed: float | None
) -> None:
    samples, last = speech_in_room(lead, 0.004)
    ep = Endpointer(floor=seed)
    end = end_of(ep, samples)
    assert ep.speech_seen and end is not None and last + 0.8 <= end <= last + 1.3


@pytest.mark.parametrize("seed", [None, 0.0004, 0.02])
def test_a_stale_floor_recovers_in_a_quiet_room(seed: float | None) -> None:
    samples, last = speech_in_room(0.5, 0.0004, peak=0.01)
    ep = Endpointer(floor=seed)
    end = end_of(ep, samples)
    assert ep.speech_seen and end is not None and end <= last + 1.4


@pytest.mark.parametrize("pause", [0.6, 0.9])
def test_a_short_pause_in_a_noisy_room_does_not_split_the_goal(pause: float) -> None:
    gap = np.zeros(int(pause * SAMPLE_RATE), "float32")
    samples = mix(
        voice(1.5, 0.05), gap, voice(1.5, 0.05), np.zeros(4 * SAMPLE_RATE, "float32"), room=0.004
    )
    end = end_of(Endpointer(), samples)
    assert end is not None and end > 3.0 + pause


def test_every_capture_starts_from_the_last_measured_room_level() -> None:
    made: list[Endpointer] = []

    def make() -> Endpointer:
        made.append(Endpointer())
        return made[-1]

    rig = Rig(make_endpointer=make)
    rig.start()
    rig.events.wait(protocol.VoiceFinal)
    rig.idle()
    floor = made[0].level.floor
    assert floor is not None and rig.controller._known_floor() == floor
    rig.start()
    rig.events.wait(protocol.VoiceFinal)
    rig.idle()
    assert len(made) == 2 and made[1].level.floor is not None


def test_zeros_after_real_sound_never_raise_on_a_noise_gated_device(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    monkeypatch.setattr(audio.time, "monotonic", lambda: now[0])
    watch = ZeroWatch(5.0)
    zeros = np.zeros(CHUNK_SAMPLES, "float32")
    assert not watch.dead(np.full(CHUNK_SAMPLES, 0.01, "float32"))
    for now[0] in (1.0, 10.0, 60.0):
        assert not watch.dead(zeros)


def test_the_wake_switch_reports_the_real_state_when_saving_fails() -> None:
    shown: list[Any] = []

    class Broken:
        def set_wake_enabled(self, enabled: bool) -> None:
            raise OSError("disk full")

    class Listening:
        wake_enabled = True

    switch = app.WakeSwitch(Broken(), Listening(), shown.append, lambda: "")  # type: ignore[arg-type]
    switch.set(False)
    assert shown[0].state == "error" and shown[0].enabled is True
