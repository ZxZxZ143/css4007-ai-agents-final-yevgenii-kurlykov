"""Push-to-talk state machine with fake engines and a fake audio source (no microphone)."""

import os
import queue
import threading
import time
from pathlib import Path
from typing import Any, TypeVar

import numpy as np
import pytest

from deskpilot.ui import protocol
from deskpilot.ui.protocol import GOAL_MAX, PARTIAL_MAX
from deskpilot.voice import controller as controller_module
from deskpilot.voice import models
from deskpilot.voice.audio import ArraySource, AudioError
from deskpilot.voice.bench import FIXTURE_DIR, read_wav
from deskpilot.voice.controller import VoiceController, VoiceOptions
from deskpilot.voice.stt import FakeTranscriber, VoiceError

T = TypeVar("T")
SPEECH = read_wav(FIXTURE_DIR / "ru_phrase_1.wav")
SILENCE = np.zeros(16000, dtype=np.float32)


class Host:
    def __init__(self, busy: bool = False) -> None:
        self.busy = busy
        self.commands: list[protocol.UiCommand] = []
        self.answers: list[tuple[str, str, float | None]] = []

    def handle(self, command: protocol.UiCommand) -> None:
        self.commands.append(command)

    def answer_voice(self, approval_id: str, transcript: str, confidence: float | None) -> None:
        self.answers.append((approval_id, transcript, confidence))


class Events:
    def __init__(self, timeout_s: float = 5.0) -> None:
        self.timeout_s = timeout_s
        self.items: list[Any] = []
        self._queue: queue.Queue[Any] = queue.Queue()

    def __call__(self, event: Any) -> None:
        self.items.append(event)
        self._queue.put(event)

    def wait(self, kind: type[T], **match: Any) -> T:
        while True:
            event = self._queue.get(timeout=self.timeout_s)
            if isinstance(event, kind) and all(getattr(event, k) == v for k, v in match.items()):
                return event

    def of(self, kind: type[T]) -> list[T]:
        return [e for e in self.items if isinstance(e, kind)]

    def states(self) -> list[str]:
        return [e.state for e in self.of(protocol.VoiceState)]


class Rig:
    def __init__(
        self,
        samples: np.ndarray = SPEECH,
        *,
        final: FakeTranscriber | None = None,
        host: Host | None = None,
        options: VoiceOptions | None = None,
        **kw: Any,
    ) -> None:
        self.host = host or Host()
        self.events = Events()
        self.final = final or FakeTranscriber("открой блокнот", None)
        self.streaming = FakeTranscriber("открой")
        self.sources: list[ArraySource] = []
        self.loads = {"streaming": 0, "final": 0}

        def make_source() -> ArraySource:
            self.sources.append(ArraySource(samples))
            return self.sources[-1]

        def make_streaming() -> FakeTranscriber:
            self.loads["streaming"] += 1
            return self.streaming

        def make_final() -> FakeTranscriber:
            self.loads["final"] += 1
            return self.final

        kw.setdefault("make_streaming", make_streaming)
        self.controller = VoiceController(
            self.host,
            self.events,
            options,
            make_final=make_final,
            make_source=make_source,
            **kw,
        )

    def start(self, purpose: str = "goal", approval_id: str | None = None) -> None:
        self.controller.handle(protocol.VoiceStart(purpose=purpose, approval_id=approval_id))  # type: ignore[arg-type]

    def idle(self) -> protocol.VoiceState:
        return self.events.wait(protocol.VoiceState, state="idle")


def test_goal_flow_shows_states_partial_and_final_without_submitting() -> None:
    rig = Rig(options=VoiceOptions(auto_submit=False))
    rig.start()
    final = rig.events.wait(protocol.VoiceFinal)
    rig.idle()
    assert rig.events.states() == ["loading", "listening", "transcribing", "idle"]
    assert final.purpose == "goal" and final.text == "открой блокнот" and not final.submitted
    assert [p.text for p in rig.events.of(protocol.VoicePartial)] == ["открой"]
    assert rig.host.commands == []  # nothing is sent until the user confirms
    assert rig.sources[0].started and rig.sources[0].closed
    assert not rig.controller.active


def test_auto_submit_goes_through_submit_goal() -> None:
    rig = Rig(options=VoiceOptions(auto_submit=True))
    rig.start()
    final = rig.events.wait(protocol.VoiceFinal)
    assert final.submitted
    assert rig.host.commands == [protocol.SubmitGoal(text="открой блокнот")]


def test_auto_submit_never_submits_while_a_run_is_busy_at_the_end() -> None:
    host = Host()

    class StartsARun(FakeTranscriber):
        def transcribe(self, samples: np.ndarray) -> Any:
            host.busy = True  # a run starts while the goal is still being recognized
            return super().transcribe(samples)

    rig = Rig(host=host, final=StartsARun("открой блокнот"), options=VoiceOptions(auto_submit=True))
    rig.start()
    final = rig.events.wait(protocol.VoiceFinal)
    assert not final.submitted and rig.host.commands == []


def test_goal_capture_refused_while_a_run_is_busy() -> None:
    rig = Rig(host=Host(busy=True))
    rig.start()
    assert rig.events.wait(protocol.UiError).message
    assert rig.sources == [] and rig.loads == {"streaming": 0, "final": 0}


def test_engines_load_once_and_only_when_needed() -> None:
    rig = Rig()
    rig.start("approval", "a1")
    rig.idle()
    assert rig.loads == {"streaming": 0, "final": 1}  # approvals need no live text
    rig.start()
    rig.events.wait(protocol.VoiceFinal)
    rig.idle()
    rig.start()
    rig.events.wait(protocol.VoiceFinal, text="открой блокнот")
    rig.idle()
    assert rig.loads == {"streaming": 1, "final": 1}
    assert rig.events.states().count("loading") == 2  # not on the third use


def test_missing_extra_or_models_give_a_clear_error_and_leave_text_mode_alone() -> None:
    def missing() -> FakeTranscriber:
        raise VoiceError("sherpa-onnx is missing: run `uv sync --extra voice`")

    rig = Rig(make_streaming=missing)
    rig.start()
    error = rig.events.wait(protocol.UiError)
    rig.idle()
    assert "uv sync --extra voice" in error.message and rig.sources == []
    assert not rig.controller.active
    rig.start()  # can be tried again (and fails the same way)
    rig.events.wait(protocol.UiError)


def test_a_dead_microphone_reports_and_releases_everything() -> None:
    class Broken(ArraySource):
        def start(self) -> None:
            raise AudioError("microphone unavailable: check the device and Windows privacy")

    rig = Rig()
    rig.controller._make_source = lambda: rig.sources.append(Broken(SPEECH)) or rig.sources[-1]  # type: ignore[assignment]
    rig.start()
    assert "microphone unavailable" in rig.events.wait(protocol.UiError).message
    rig.idle()
    assert rig.sources[0].closed and rig.events.of(protocol.VoiceFinal) == []


def test_a_silent_source_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(controller_module, "NO_AUDIO_S", 0.2)

    class Mute(ArraySource):
        def read(self, timeout_s: float) -> np.ndarray | None:
            time.sleep(0.05)
            return None

    rig = Rig()
    rig.controller._make_source = lambda: rig.sources.append(Mute(SPEECH)) or rig.sources[-1]  # type: ignore[assignment]
    rig.start()
    assert rig.events.wait(protocol.UiError).message == controller_module._TEXT["ru"]["no_audio"]
    rig.idle()
    assert rig.sources[0].closed


def test_silence_ends_with_a_note_and_no_transcript() -> None:
    rig = Rig(SILENCE, make_endpointer=lambda: controller_module.Endpointer(start_timeout_s=0.5))
    rig.start()
    idle = rig.idle()
    assert idle.message and rig.events.of(protocol.VoiceFinal) == []
    assert rig.sources[0].closed


def test_empty_transcript_is_not_submitted() -> None:
    rig = Rig(final=FakeTranscriber("   "), options=VoiceOptions(auto_submit=True))
    rig.start()
    assert rig.idle().message
    assert rig.host.commands == [] and rig.events.of(protocol.VoiceFinal) == []


def test_cancel_drops_the_audio_and_closes_the_microphone() -> None:
    rig = Rig(np.tile(SPEECH, 20))  # long enough to still be listening
    rig.start()
    rig.events.wait(protocol.VoiceState, state="listening")
    rig.controller.handle(protocol.VoiceCancel())
    rig.idle()
    assert rig.sources[0].closed
    assert rig.events.of(protocol.VoiceFinal) == [] and "transcribing" not in rig.events.states()
    assert rig.host.commands == []


def test_stop_ends_listening_and_still_transcribes() -> None:
    rig = Rig(np.tile(SPEECH, 20))
    rig.start()
    rig.events.wait(protocol.VoiceState, state="listening")
    rig.controller.handle(protocol.VoiceStop())
    assert rig.events.wait(protocol.VoiceFinal).text == "открой блокнот"
    assert rig.sources[0].closed


def test_second_start_while_active_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    entered = threading.Event()
    release = threading.Event()
    original_read = ArraySource.read

    def blocked_read(source: ArraySource, timeout_s: float) -> np.ndarray | None:
        entered.set()
        if not release.wait(10):
            raise TimeoutError("test did not release capture")
        return original_read(source, timeout_s)

    monkeypatch.setattr(ArraySource, "read", blocked_read)
    rig = Rig(np.tile(SPEECH, 20))
    try:
        rig.start()
        assert entered.wait(5), "capture did not start"
        rig.start()
        assert rig.events.wait(protocol.UiError).message
        assert len(rig.sources) == 1
    finally:
        release.set()
        rig.controller.close()


def test_close_releases_the_microphone_and_blocks_new_captures() -> None:
    rig = Rig(np.tile(SPEECH, 20))
    rig.start()
    rig.events.wait(protocol.VoiceState, state="listening")
    rig.controller.close()
    rig.controller.close()  # idempotent
    assert rig.sources[0].closed and not rig.controller.active
    rig.start()
    time.sleep(0.1)
    assert len(rig.sources) == 1


def test_partials_are_throttled_and_bounded() -> None:
    class Chatty(FakeTranscriber):
        count = 0

        def partial(self) -> str:
            Chatty.count += 1
            return f"{Chatty.count} " + "я" * 1000

    rig = Rig(np.tile(SPEECH, 4))
    rig.streaming = Chatty("x")
    started = time.monotonic()
    rig.start()
    rig.events.wait(protocol.VoiceFinal)
    elapsed = time.monotonic() - started
    partials = rig.events.of(protocol.VoicePartial)
    assert partials and all(len(p.text) <= PARTIAL_MAX for p in partials)
    assert len(partials) <= elapsed / controller_module.PARTIAL_INTERVAL_S + 1
    assert Chatty.count < len(np.tile(SPEECH, 4)) / 1600  # not asked for every chunk


def test_partial_is_polled_until_first_genuine_text_on_fast_audio() -> None:
    class Delayed(FakeTranscriber):
        def partial(self) -> str:
            return "heard" if self.seen >= 4800 else ""

    rig = Rig(SPEECH)
    rig.streaming = Delayed("final")
    rig.start()
    rig.events.wait(protocol.VoiceFinal)
    assert any(event.text == "heard" for event in rig.events.of(protocol.VoicePartial))


@pytest.mark.parametrize(
    ("stream", "final", "expected"),
    [
        ("открой блокно", "джарлист открой блокнот", "открой блокнот"),
        ("открой блокнот", "джарлист открой блокнот", "открой блокнот"),
        ("открой блокнот!", "джарлист открой блокнот!", "открой блокнот!"),
        ("открой блокнот ", "джарлист открой блокнот а", None),
        ("открой блокно", "джарлист не открой блокнот", None),
        ("открой блокно", "джарлист закрой блокнот", None),
        ("открой блокно", "джарлист открой блокнот сейчас", None),
        ("открой блокно", "джарлист открой, блокнот", None),
        ("", "джарлист открой блокнот", None),
        ("стоп", "джарлист стопы", None),
        ("открой блокно", "совсемдругое открой блокнот", None),
    ],
)
def test_aligned_final_rest(stream: str, final: str, expected: str | None) -> None:
    from deskpilot.voice.wake import PhraseMatcher

    assert (
        controller_module._aligned_final_rest(PhraseMatcher("Джарвис"), stream, final) == expected
    )


def test_final_transcript_is_capped_at_the_goal_limit() -> None:
    rig = Rig(final=FakeTranscriber("слово " * 1000))
    rig.start()
    assert len(rig.events.wait(protocol.VoiceFinal).text) <= GOAL_MAX


@pytest.mark.parametrize(
    ("confidence", "passed"),
    [(None, 0.0), (float("nan"), 0.0), (float("inf"), 0.0), (0.93, 0.93)],
)
def test_approval_answer_is_passed_unchanged_with_a_safe_confidence(
    confidence: float | None, passed: float
) -> None:
    rig = Rig(final=FakeTranscriber("Подтверждаю, сорок два", confidence))
    rig.start("approval", "ap-1")
    heard = rig.events.wait(protocol.VoiceFinal)
    rig.idle()
    assert heard.purpose == "approval"
    assert rig.host.answers == [("ap-1", "Подтверждаю, сорок два", passed)]
    assert rig.host.commands == []  # the controller never decides or submits anything


def test_approval_capture_does_not_need_an_idle_session() -> None:
    rig = Rig(host=Host(busy=True))
    rig.start("approval", "ap-1")
    rig.events.wait(protocol.VoiceFinal)
    assert rig.host.answers


def test_debug_wav_is_opt_in(tmp_path: Path) -> None:
    quiet = Rig()
    quiet.start()
    quiet.idle()
    assert list(tmp_path.iterdir()) == []
    loud = Rig(options=VoiceOptions(debug_wav=True), debug_dir=tmp_path / "wavs")
    loud.start()
    loud.idle()
    assert len(list((tmp_path / "wavs").glob("*.wav"))) == 1


def test_announce_reports_the_submit_mode() -> None:
    rig = Rig(options=VoiceOptions(auto_submit=True))
    rig.controller.announce()
    assert rig.events.items == [protocol.VoiceReady(auto_submit=True)]


def test_no_audio_thread_is_left_behind() -> None:
    before = {t.name for t in threading.enumerate()}
    rig = Rig()
    rig.start()
    rig.idle()
    rig.controller.close()
    assert {t.name for t in threading.enumerate() if t.name == "deskpilot-voice"} <= before


_REAL = os.environ.get("DESKPILOT_VOICE_MODELS") == "1" and all(
    models.is_installed(s) for s in models.MANIFEST
)


@pytest.mark.voice_models
@pytest.mark.skipif(not _REAL, reason="needs models and DESKPILOT_VOICE_MODELS=1")
def test_real_engines_through_the_controller() -> None:
    events, host, sources = Events(60.0), Host(), []

    def source() -> ArraySource:
        sources.append(ArraySource(SPEECH))
        return sources[0]

    real = VoiceController(host, events, make_source=source)
    real.handle(protocol.VoiceStart())
    final = events.wait(protocol.VoiceFinal)
    events.wait(protocol.VoiceState, state="idle")
    assert final.text == "открой блокнот" and sources[0].closed
    assert any(p.text for p in events.of(protocol.VoicePartial))
    real.close()
