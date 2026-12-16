"""Hands-free mode of the voice controller: fake room audio, fake engines, no real microphone."""

import logging
import os
import sys
import threading
import time
from collections import deque
from typing import Any

import numpy as np
import pytest
from test_voice_wake import FakeStream, say, words_in

from deskpilot.ui import protocol
from deskpilot.voice import controller as controller_module
from deskpilot.voice import models
from deskpilot.voice.audio import CHUNK_SAMPLES, SAMPLE_RATE, AudioError, Endpointer
from deskpilot.voice.controller import VoiceController, VoiceOptions
from deskpilot.voice.stt import Transcript
from deskpilot.voice.wake_bench import RATES, VOICES, Job, synthesize, with_margins

SILENCE = np.zeros(CHUNK_SAMPLES, np.float32)


class Room:
    """What the microphone hears: tests push audio, sources read it chunk by chunk."""

    def __init__(self) -> None:
        self._audio: deque[np.ndarray] = deque()
        self._lock = threading.Lock()
        self.open_now = 0
        self.max_open = 0
        self.opened = 0
        self.fail_starts = 0  # the next N opens raise AudioError
        self.dead = False  # opened sources deliver nothing
        self.hold = False  # once the pushed audio is used up, deliver nothing instead of silence

    def play(self, samples: np.ndarray) -> None:
        with self._lock:
            for at in range(0, len(samples), CHUNK_SAMPLES):
                chunk = samples[at : at + CHUNK_SAMPLES]
                pad = np.zeros(CHUNK_SAMPLES - len(chunk), np.float32)
                self._audio.append(np.concatenate([chunk, pad]))

    def pending(self) -> int:
        with self._lock:
            return len(self._audio)

    def source(self) -> "RoomSource":
        return RoomSource(self)


class RoomSource:
    def __init__(self, room: Room) -> None:
        self._room = room
        self._open = False

    def start(self) -> None:
        if self._room.fail_starts > 0:
            self._room.fail_starts -= 1
            raise AudioError("no device")
        self._open = True
        self._room.opened += 1
        self._room.open_now += 1
        self._room.max_open = max(self._room.max_open, self._room.open_now)

    def read(self, timeout_s: float) -> np.ndarray | None:
        time.sleep(0.001)
        if self._room.dead:
            return None
        with self._room._lock:
            if self._room._audio:
                return self._room._audio.popleft()
            return None if self._room.hold else SILENCE

    def close(self) -> None:
        if self._open:
            self._open = False
            self._room.open_now -= 1


class RoomFinal:
    """The final engine fake: the words in the whole utterance."""

    def __init__(self) -> None:
        self.heard: list[np.ndarray] = []

    def transcribe(self, samples: np.ndarray) -> Transcript:
        self.heard.append(samples)
        chunks = [samples[i : i + CHUNK_SAMPLES] for i in range(0, len(samples), CHUNK_SAMPLES)]
        return Transcript(text=words_in(chunks), confidence=0.9, duration_ms=0)


class Host:
    def __init__(self) -> None:
        self.busy = False
        self.commands: list[protocol.UiCommand] = []
        self.answers: list[tuple[str, str, float | None]] = []

    def handle(self, command: protocol.UiCommand) -> None:
        self.commands.append(command)

    def answer_voice(self, approval_id: str, transcript: str, confidence: float | None) -> None:
        self.answers.append((approval_id, transcript, confidence))


class QuestionHost(Host):
    def __init__(self) -> None:
        super().__init__()
        self.awaiting_answer = True
        self.question_answers: list[str] = []

    def answer_question(self, text: str) -> None:
        self.question_answers.append(text)


class Rig:
    def __init__(self, host: Host | None = None, phrase: str = "Джарвис", **kw: Any) -> None:
        self.host = host or Host()
        self.room = Room()
        self.events: list[Any] = []
        self.final = RoomFinal()
        kw.setdefault("make_endpointer", Endpointer)
        kw.setdefault("make_streaming", FakeStream)
        self.controller = VoiceController(
            self.host,
            self.events.append,
            VoiceOptions(wake_enabled=True, wake_phrase=phrase),
            make_final=lambda: self.final,
            make_source=self.room.source,
            **kw,
        )

    def wait_for(self, condition: Any, timeout_s: float = 10.0) -> None:
        end = time.monotonic() + timeout_s
        while not condition():
            assert time.monotonic() < end, "timed out"
            time.sleep(0.005)

    def goals(self) -> list[str]:
        return [c.text for c in self.host.commands if isinstance(c, protocol.SubmitGoal)]

    def stops(self) -> int:
        return sum(isinstance(c, protocol.Stop) for c in self.host.commands)

    def messages(self) -> list[str]:
        return [e.message for e in self.events if isinstance(e, protocol.VoiceState) and e.message]

    def errors(self) -> list[str]:
        return [e.message for e in self.events if isinstance(e, protocol.UiError)]

    def ready(self) -> None:
        self.controller.start_wake()
        self.wait_for(lambda: self.room.open_now == 1 and any("Жду" in m for m in self.messages()))

    def settle(self) -> None:
        """All audio pushed so far has been read and the loop is waiting again."""
        self.wait_for(lambda: self.room.pending() == 0)
        n = len(self.messages())
        self.wait_for(lambda: len(self.messages()) > n or self.messages()[-1].startswith("Жду"))
        time.sleep(0.05)

    def close(self) -> None:
        self.controller.close()


@pytest.fixture
def rig() -> Any:
    made: list[Rig] = []

    def make(**kw: Any) -> Rig:
        made.append(Rig(**kw))
        return made[-1]

    yield make
    for each in made:
        each.close()


def test_off_by_default_nothing_listens() -> None:
    events: list[Any] = []
    room = Room()
    controller = VoiceController(Host(), events.append, make_source=room.source)
    controller.start_wake()
    time.sleep(0.05)
    assert room.opened == 0 and not any(t.name == "deskpilot-wake" for t in threading.enumerate())


def test_unusable_phrase_is_reported_and_nothing_starts(rig: Any) -> None:
    r = rig(phrase="да")
    r.controller.start_wake()
    assert r.errors() and "обычное" in r.errors()[0]
    assert r.room.opened == 0


def test_phrase_and_goal_in_one_utterance_are_submitted_at_once(rig: Any) -> None:
    r = rig()
    r.ready()
    r.room.play(say("джарвис", "открой", "блокнот"))
    r.wait_for(lambda: r.goals())
    assert r.goals() == ["открой блокнот"]
    finals = [e for e in r.events if isinstance(e, protocol.VoiceFinal)]
    assert finals and finals[0].submitted and finals[0].purpose == "goal"
    # the lead-in and the first word were not lost: the final engine heard the whole utterance
    assert len(r.final.heard[0]) >= int(0.9 * SAMPLE_RATE)
    assert r.host.answers == []


def test_phrase_alone_then_the_goal_in_the_next_utterance(rig: Any) -> None:
    r = rig()
    r.ready()
    r.room.play(np.concatenate([say("джарвис", tail_s=1.2), say("открой", "блокнот")]))
    r.wait_for(lambda: r.goals())
    assert r.goals() == ["открой блокнот"]


def test_phrase_alone_times_out_back_to_waiting(rig: Any) -> None:
    r = rig(make_endpointer=lambda: Endpointer(start_timeout_s=0.5))
    r.ready()
    r.room.play(say("джарвис", tail_s=3.0))
    r.wait_for(lambda: any("снова жду" in m for m in r.messages()))
    r.room.play(say("джарвис", "открой"))  # waiting again: the phrase works a second time
    r.wait_for(lambda: r.goals())
    assert r.goals() == ["открой"]


def test_speech_without_the_phrase_is_ignored_and_never_shown(
    rig: Any, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    r = rig()
    r.ready()
    r.room.play(say("открой", "блокнот", "сервис", "да"))
    r.settle()
    assert r.goals() == [] and r.host.commands == []
    assert not [e for e in r.events if isinstance(e, protocol.VoicePartial | protocol.VoiceFinal)]
    assert "блокнот" not in caplog.text and "сервис" not in caplog.text
    assert all("блокнот" not in m for m in r.messages())


def test_the_phrase_never_approves_anything(rig: Any) -> None:
    r = rig()
    r.ready()
    r.room.play(say("джарвис", "да", "да"))
    r.wait_for(lambda: r.goals())
    assert r.host.answers == []  # it went out as a goal, never as an approval answer
    r.host.busy = True  # an approval waits while the run is busy
    r.room.play(say("джарвис", "да"))
    r.settle()
    assert r.host.answers == [] and r.goals() == ["да"]


def test_busy_run_only_stop_acts(rig: Any) -> None:
    r = rig()
    r.host.busy = True
    r.ready()
    r.room.play(say("джарвис", "открой", "блокнот"))
    r.wait_for(lambda: any("Остановить" in m for m in r.messages()))
    assert r.host.commands == []
    r.room.play(say("джарвис", "стоп"))
    r.wait_for(lambda: r.stops() == 1)
    r.room.play(say("джарвис", "да"))
    r.settle()
    assert r.stops() == 1 and r.goals() == [] and r.host.answers == []


def test_stop_word_is_never_submitted_as_a_goal(rig: Any) -> None:
    r = rig()
    r.ready()
    r.room.play(say("джарвис", "стоп"))
    r.wait_for(lambda: r.stops() == 1)
    assert r.goals() == []


def test_answer_hook_receives_a_spoken_answer_to_a_question(rig: Any) -> None:
    host = QuestionHost()
    host.busy = True
    r = rig(host=host)
    r.ready()
    r.room.play(say("джарвис", "открой", "блокнот"))
    r.wait_for(lambda: host.question_answers)
    assert host.question_answers == ["открой блокнот"]
    assert host.commands == [] and host.answers == []


def test_a_host_without_the_hook_is_fine(rig: Any) -> None:
    host = Host()
    host.awaiting_answer = True  # type: ignore[attr-defined]  # flag without answer_question
    r = rig(host=host)
    r.ready()
    r.room.play(say("джарвис", "открой"))
    r.wait_for(lambda: r.goals())


def test_mute_keeps_it_from_waking_itself(rig: Any) -> None:
    r = rig()
    r.ready()
    r.controller.mute()
    r.room.play(say("джарвис", "открой"))
    r.wait_for(lambda: r.room.pending() == 0)
    time.sleep(0.2)
    assert r.goals() == []
    r.controller.unmute()
    time.sleep(0.5)  # past the 0.4 s echo tail
    r.room.play(say("джарвис", "открой"))
    r.wait_for(lambda: r.goals())


def test_push_to_talk_borrows_the_microphone_and_returns_it(rig: Any) -> None:
    r = rig()
    r.controller.set_auto_submit(False)  # the default sends at once; this test shows then waits
    r.ready()
    r.controller.handle(protocol.VoiceStart())
    r.room.play(say("открой", "блокнот"))
    final = next_event(r, protocol.VoiceFinal)
    assert final.text == "открой блокнот" and not final.submitted
    r.wait_for(lambda: r.room.open_now == 1 and r.room.opened >= 3)
    assert r.room.max_open == 1  # never two microphones
    r.room.play(say("джарвис", "открой"))
    r.wait_for(lambda: r.goals())


def next_event(r: Rig, kind: type) -> Any:
    end = time.monotonic() + 10
    while time.monotonic() < end:
        for event in r.events:
            if isinstance(event, kind):
                return event
        time.sleep(0.005)
    raise AssertionError(f"no {kind.__name__}")


def test_push_to_talk_during_a_hands_free_capture_is_refused(rig: Any) -> None:
    r = rig()
    r.ready()
    r.room.play(say("джарвис", "открой", tail_s=0.0))  # the utterance does not end yet
    r.wait_for(lambda: r.controller.active)
    r.controller.handle(protocol.VoiceStart())
    assert any("занят" in e for e in r.errors())
    r.controller.cancel()
    r.wait_for(lambda: not r.controller.active)


def test_a_lost_microphone_is_one_message_then_retried_with_back_off(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(controller_module, "RETRY_DELAYS_S", (0.01, 0.02))
    r = rig()
    r.room.fail_starts = 4
    r.controller.start_wake()
    r.wait_for(lambda: r.room.open_now == 1)
    assert len([e for e in r.errors() if "Микрофон недоступен" in e]) == 1
    r.room.play(say("джарвис", "открой"))
    r.wait_for(lambda: r.goals())


def test_a_microphone_that_goes_silent_is_released_and_retried(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(controller_module, "NO_AUDIO_S", 0.05)
    monkeypatch.setattr(controller_module, "RETRY_DELAYS_S", (0.01,))
    r = rig()
    r.ready()
    r.room.dead = True
    r.wait_for(lambda: r.errors())
    assert r.room.open_now == 0 and len(r.errors()) == 1
    r.room.dead = False
    r.wait_for(lambda: r.room.open_now == 1)
    r.room.play(say("джарвис", "открой"))
    r.wait_for(lambda: r.goals())
    assert len(r.errors()) == 1


def test_missing_models_are_reported_once_and_listening_stays_off(rig: Any) -> None:
    from deskpilot.voice.stt import VoiceError

    def broken() -> FakeStream:
        raise VoiceError("model missing: run `deskpilot voice download`")

    r = rig(make_streaming=broken)
    r.controller.start_wake()
    r.wait_for(lambda: r.errors())
    time.sleep(0.1)
    assert len(r.errors()) == 1 and r.room.opened == 0


def test_close_releases_the_microphone_and_the_threads(rig: Any) -> None:
    r = rig()
    r.ready()
    r.controller.close()
    assert r.room.open_now == 0
    assert not [t for t in threading.enumerate() if t.name in {"deskpilot-wake", "deskpilot-voice"}]
    r.controller.start_wake()  # closed: stays off
    assert r.room.open_now == 0


def test_close_in_the_middle_of_a_hands_free_capture(rig: Any) -> None:
    r = rig()
    r.ready()
    r.room.play(say("джарвис", "открой", tail_s=0.0))
    r.wait_for(lambda: r.controller.active)
    r.controller.close()
    assert r.room.open_now == 0 and r.goals() == []


def test_stop_wake_releases_the_microphone_and_can_restart(rig: Any) -> None:
    r = rig()
    r.ready()
    r.controller.stop_wake()
    assert r.room.open_now == 0
    r.ready()
    assert r.room.open_now == 1


def test_a_failing_host_does_not_kill_the_loop(rig: Any) -> None:
    class Broken(Host):
        def handle(self, command: protocol.UiCommand) -> None:
            raise RuntimeError("boom")

    r = rig(host=Broken())
    r.ready()
    r.room.play(say("джарвис", "открой"))
    r.wait_for(lambda: any("распознавания" in e for e in r.errors()))
    r.wait_for(lambda: r.room.open_now == 1)


_REAL = (
    os.environ.get("DESKPILOT_VOICE_MODELS") == "1"
    and sys.platform == "win32"
    and all(models.is_installed(s) for s in models.MANIFEST)
)


@pytest.mark.voice_models
@pytest.mark.skipif(not _REAL, reason="needs models, Windows voices and DESKPILOT_VOICE_MODELS=1")
@pytest.mark.parametrize(
    ("text", "goal"),
    [("Джарвис, открой блокнот", "открой блокнот"), ("Сервис не отвечает уже час", None)],
)
def test_real_engines_wake_on_synthetic_speech(text: str, goal: str | None, tmp_path: Any) -> None:
    voice = VOICES[0]
    speech = synthesize([Job(voice=voice, rate=RATES[voice.engine][1], text=text)], tmp_path)[0]
    room, host, events = Room(), Host(), []
    room.play(with_margins(speech))
    controller = VoiceController(
        host,
        events.append,
        VoiceOptions(wake_enabled=True),
        make_source=room.source,
    )
    try:
        controller.start_wake()
        end = time.monotonic() + 90
        while time.monotonic() < end and not host.commands:
            if goal is None and room.opened and not room.pending():
                time.sleep(1.5)  # the utterance has ended and been decoded: nothing was submitted
                break
            time.sleep(0.05)
        got = [c.text for c in host.commands if isinstance(c, protocol.SubmitGoal)]
        assert got == ([goal] if goal else [])
    finally:
        controller.close()


def last_state(r: Rig) -> protocol.VoiceState:
    return [e for e in r.events if isinstance(e, protocol.VoiceState)][-1]


def test_push_to_talk_works_during_the_back_off_after_a_lost_device(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(controller_module, "RETRY_DELAYS_S", (30.0,))
    r = rig()
    r.room.fail_starts = 1
    r.controller.start_wake()
    r.wait_for(lambda: r.errors())
    r.wait_for(lambda: not r.controller._mic.locked())  # released while backing off
    r.controller.handle(protocol.VoiceStart())
    r.room.play(say("открой", "блокнот"))
    assert next_event(r, protocol.VoiceFinal).text == "открой блокнот"
    r.wait_for(lambda: r.room.open_now == 1)  # the loop retried at once, not after 30 s
    assert "Микрофон уже занят." not in r.errors()


def test_every_exit_leaves_the_ui_idle_with_a_message(rig: Any) -> None:
    from deskpilot.voice.stt import VoiceError

    def broken() -> FakeStream:
        raise VoiceError("model missing")

    r = rig(make_streaming=broken)
    r.controller.start_wake()
    r.wait_for(lambda: r.errors())
    r.wait_for(lambda: not r.controller._wake_thread)
    assert last_state(r).state == "idle"
    ok = rig()
    ok.ready()
    ok.controller.stop_wake()
    assert last_state(ok).state == "idle"


def test_a_device_error_in_a_capture_ends_in_idle(rig: Any) -> None:
    r = rig()
    r.ready()
    r.room.play(say("джарвис", "открой", tail_s=0.0))
    r.wait_for(lambda: r.controller.active)
    r.room.dead = True
    r.wait_for(lambda: r.errors(), timeout_s=15)
    assert last_state(r).state == "idle"


def test_speech_captured_before_a_mute_is_still_used(rig: Any) -> None:
    r = rig()
    r.ready()
    r.room.hold = True
    r.room.play(say("джарвис", "стоп", tail_s=0.0))
    r.wait_for(lambda: r.room.pending() == 0 and r.controller.active)
    r.controller.mute()  # DeskPilot starts talking: whatever it says is dropped
    r.room.hold = False
    r.room.play(say("открой", "блокнот", tail_s=0.5))
    r.wait_for(lambda: r.room.pending() == 0)
    r.controller.unmute()  # the room is quiet from here on: the echo tail passes, then silence
    r.wait_for(lambda: r.stops() == 1)
    assert r.goals() == []


def test_a_long_mute_ends_the_capture_without_an_error(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(controller_module, "MAX_MUTED_CAPTURE_S", 0.3)
    r = rig()
    r.ready()
    r.room.play(say("джарвис", "открой", tail_s=0.0))
    r.wait_for(lambda: r.controller.active)
    r.controller.mute()
    r.wait_for(lambda: not r.controller.active)
    assert r.errors() == []
    r.controller.unmute()


def test_mute_does_not_touch_push_to_talk(rig: Any) -> None:
    r = rig()
    r.ready()
    r.controller.mute()
    r.controller.handle(protocol.VoiceStart())
    r.room.play(say("открой", "блокнот"))
    assert next_event(r, protocol.VoiceFinal).text == "открой блокнот"
    r.controller.unmute()


def test_start_wake_after_a_timed_out_stop_starts_a_new_loop(rig: Any) -> None:
    r = rig()
    r.ready()
    r.controller.stop_wake(timeout_s=0)
    r.controller.start_wake()
    r.wait_for(lambda: r.room.open_now == 1)
    time.sleep(0.2)
    assert r.controller._wake_thread is not None and r.controller._wake_thread.is_alive()
    r.room.play(say("джарвис", "открой"))
    r.wait_for(lambda: r.goals())
