"""Questions, messages and speech in AgentSession and the island protocol. Offline, no audio."""

from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_ui_session import Sink, make

from deskpilot.agent.dialog import UserAnswer, UserQuestion
from deskpilot.ui import app, protocol
from deskpilot.ui.protocol import (
    AnswerQuestion,
    Approve,
    QuestionAsk,
    QuestionDone,
    Say,
    Speaking,
    Stop,
    StopSpeech,
    UiError,
)
from deskpilot.ui.session import AgentSession
from deskpilot.voice.tts import FakeSpeech

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")

Q = UserQuestion(question="Which file?", options=("a.txt", "b.txt"))


def ask_async(
    session: AgentSession, question: UserQuestion = Q
) -> tuple[list[UserAnswer], threading.Thread]:
    out: list[UserAnswer] = []
    thread = threading.Thread(target=lambda: out.append(session.ask(question)), daemon=True)
    thread.start()
    return out, thread


def test_answer_by_exact_id(tmp_path: Path) -> None:
    session, sink, _ = make(tmp_path)
    out, thread = ask_async(session)
    ask = sink.wait(QuestionAsk)
    assert ask.question == "Which file?" and ask.options == ("a.txt", "b.txt")
    assert session.awaiting_answer
    session.handle(AnswerQuestion(question_id="wrong", text="x"))
    sink.wait(UiError)
    assert session.awaiting_answer
    session.handle(AnswerQuestion(question_id=ask.question_id, text="  a.txt "))
    thread.join(5)
    assert out == [UserAnswer(reason="answered", text="a.txt")]
    assert sink.wait(QuestionDone).reason == "answered"
    session.handle(AnswerQuestion(question_id=ask.question_id, text="again"))  # single use
    sink.wait(UiError)
    assert not session.awaiting_answer
    session.close()


def test_timeout_stop_and_close(tmp_path: Path) -> None:
    for name in "abc":
        (tmp_path / name).mkdir()
    session, sink, _ = make(tmp_path / "a", question_timeout_s=0.1)
    out, thread = ask_async(session)
    thread.join(5)
    assert out[0].reason == "timeout" and sink.wait(QuestionDone).reason == "timeout"
    session.close()

    session, sink, _ = make(tmp_path / "b")
    session.handle(Stop())  # idle: no effect
    out, thread = ask_async(session)
    sink.wait(QuestionAsk)
    session._busy = True  # a run is active, so Stop applies
    session.handle(Stop())
    thread.join(5)
    assert out[0].reason == "stopped"
    out, thread = ask_async(session)  # cancelled run: refused at once
    thread.join(5)
    assert out[0].reason == "stopped"
    session.close()
    assert ask_async(session)[1].join(5) is None

    session, sink, _ = make(tmp_path / "c")
    out, thread = ask_async(session)
    sink.wait(QuestionAsk)
    session.close()
    thread.join(5)
    assert out[0].reason == "closed" and sink.wait(QuestionDone).reason == "closed"


def test_answers_and_approvals_never_cross(tmp_path: Path) -> None:
    session, sink, _ = make(tmp_path)
    out, thread = ask_async(session)
    ask = sink.wait(QuestionAsk)
    session.handle(Approve(approval_id=ask.question_id))
    sink.wait(UiError)
    assert session.awaiting_answer and not out
    assert not session.answer_question("   ")
    assert session.answer_question("b.txt")  # the voice path: current question only
    thread.join(5)
    assert out[0].text == "b.txt"
    assert not session.answer_question("late")
    # an answer cannot settle an approval
    session._pending = type("P", (), {"approval_id": "ap1", "event": threading.Event()})()  # type: ignore[assignment]
    session.handle(AnswerQuestion(question_id="ap1", text="yes"))
    sink.wait(UiError)
    assert not session._pending.event.is_set()  # type: ignore[union-attr]
    session._pending = None
    session.close()


def test_long_texts_are_bounded(tmp_path: Path) -> None:
    session, sink, _ = make(tmp_path)
    ask_async(session, UserQuestion(question="q" * 500, options=("o" * 80,) * 4))
    ask = sink.wait(QuestionAsk)
    assert len(ask.question) == 500
    assert session.answer_question("z" * 5000)
    session.say("s" * 9000)
    assert len(sink.wait(Say).text) <= protocol.TEXT_MAX
    session.close()


def test_say_is_text_only_and_question_is_spoken(tmp_path: Path) -> None:
    speech = FakeSpeech()
    session, sink, _ = make(tmp_path, speech=speech)
    assert not session.say("**Hello** there")
    assert sink.wait(Say).text == "**Hello** there"
    assert speech.spoken == []
    speech.set_speaking(True)
    assert sink.wait(Speaking).active is True
    session.handle(StopSpeech())
    assert sink.wait(Speaking).active is False and speech.stops == 1
    out, thread = ask_async(session)
    ask = sink.wait(QuestionAsk)
    assert speech.spoken[-1][0] == "Which file?" and "a.txt" not in speech.spoken[-1][0]
    session.handle(AnswerQuestion(question_id=ask.question_id, text="a.txt"))
    thread.join(5)
    session.close()
    assert speech.closed is False and speech.stops >= 3


def test_speech_failure_never_breaks_the_session(tmp_path: Path) -> None:
    class Broken(FakeSpeech):
        def speak(self, text: str, language: str) -> None:
            raise RuntimeError("engine")

        def stop(self) -> None:
            raise RuntimeError("engine")

    session, sink, _ = make(tmp_path, speech=Broken())
    assert not session.say("hi")
    session.handle(StopSpeech())
    session.close()


def test_outcome_speech_is_spoken_after_the_outcome(tmp_path: Path) -> None:
    from test_agent_graph import PLAN, Chats, make_settings, sandbox

    from deskpilot.fake_model import ai_tool_call

    root = sandbox(tmp_path)
    settings = make_settings(root, sandbox_dir=root)
    speech, sink = FakeSpeech(), Sink()
    session = AgentSession(
        settings,
        sink=sink,
        chat_factory=Chats(
            settings,
            fast=[
                PLAN,
                ai_tool_call("files__read_text", {"path": str(root / "a.txt")}),
                ai_tool_call(
                    "finish", {"summary": "Done", "success": True, "speech": "Short answer"}
                ),
            ],
        ),
        mode="mock",
        base_dir=tmp_path / "home",
        use_cache=False,
        speech=speech,
    )
    from deskpilot.ui.protocol import RunOutcome, SubmitGoal

    session.handle(SubmitGoal(text="say hi"))
    outcome = sink.wait(RunOutcome)
    session.close()
    assert outcome.speech == "Short answer"
    assert [t for t, _ in speech.spoken] == ["Short answer"]


def test_text_progress_does_not_suppress_final_speech(tmp_path: Path) -> None:
    from test_agent_graph import PLAN, Chats, make_settings, sandbox

    from deskpilot.fake_model import ai_tool_call

    root = sandbox(tmp_path)
    settings = make_settings(root, sandbox_dir=root)
    speech, sink = FakeSpeech(), Sink()
    session = AgentSession(
        settings,
        sink=sink,
        chat_factory=Chats(
            settings,
            fast=[
                PLAN,
                ai_tool_call("user__say", {"text": "Short answer.", "intent": "answer"}),
                ai_tool_call(
                    "finish", {"summary": "Done", "success": True, "speech": "Short answer"}
                ),
            ],
        ),
        mode="mock",
        base_dir=tmp_path / "home",
        use_cache=False,
        speech=speech,
    )
    from deskpilot.ui.protocol import RunOutcome, SubmitGoal

    session.handle(SubmitGoal(text="say hi"))
    outcome = sink.wait(RunOutcome)
    session.close()
    assert outcome.speech == ""
    assert [t for t, _ in speech.spoken] == ["Short answer."]


def test_protocol_bounds() -> None:
    with pytest.raises(ValidationError):
        protocol.parse_command({"type": "answer_question", "question_id": "a", "text": ""})
    with pytest.raises(ValidationError):
        protocol.parse_command({"type": "answer_question", "question_id": "a", "text": "x" * 1001})
    with pytest.raises(ValidationError):
        protocol.parse_command({"type": "stop_speech", "extra": 1})
    with pytest.raises(ValidationError):
        QuestionAsk(question_id="a", run_id="r", question="q", options=("x",) * 5, expires_at="t")
    assert isinstance(protocol.parse_command({"type": "stop_speech"}), StopSpeech)


def test_holder_answers_only_the_current_question(tmp_path: Path) -> None:
    session, sink, _ = make(tmp_path)
    holder = app.SessionHolder(lambda _sink: session, sink)
    assert not holder.awaiting_answer and not holder.answer_question("x")
    out, thread = ask_async(session)
    sink.wait(QuestionAsk)
    assert holder.awaiting_answer and holder.answer_question("yes")
    thread.join(5)
    assert out[0].text == "yes"
    session.close()


def test_explicit_speech_respects_muted_gate(tmp_path: Path) -> None:
    from deskpilot.ui.app import SpeechGate

    engine = FakeSpeech()
    gate = SpeechGate(lambda: engine, False, lambda _: None)
    session, _, _ = make(tmp_path, speech=gate)
    session._speech_requested = True
    assert not session.say_with_intent("Hello", "answer")
    assert not session._last_said
    assert engine.spoken == []
    session.close()


def test_empty_acknowledgement_only_spoken_when_requested(tmp_path: Path) -> None:
    from types import SimpleNamespace

    session, _, _ = make(tmp_path)
    result = SimpleNamespace(
        speech="Готово!",
        run_id="r",
        outcome=SimpleNamespace(value="completed"),
        stop_reason="finished",
        steps=(),
        report="Done",
    )
    assert session._outcome(result, ()).speech == ""
    session._speech_requested = True
    assert session._outcome(result, ()).speech == "Готово!"
    session.close()


def test_speech_gate_propagates_rejected_queue(tmp_path: Path) -> None:
    from deskpilot.ui.app import SpeechGate
    from deskpilot.voice.tts import NullSpeech

    gate = SpeechGate(NullSpeech, True, lambda _: None)
    session, _, _ = make(tmp_path, speech=gate)
    session._speech_requested = True
    assert not session.say_with_intent("Hello", "answer")
    assert session._last_said == ""
    session.close()


def test_forbidden_optional_speech_is_suppressed(tmp_path: Path) -> None:
    from types import SimpleNamespace

    session, _, _ = make(tmp_path)
    session._speech_forbidden = True
    result = SimpleNamespace(
        speech="Useful answer",
        run_id="r",
        outcome=SimpleNamespace(value="completed"),
        stop_reason="finished",
        steps=(),
        report="Done",
    )
    assert session._outcome(result, ()).speech == ""
    session.close()


@pytest.mark.parametrize(
    ("goal", "expected"),
    [
        ("не говори вслух, найди ответ", []),
        ("не озвучь ответ", []),
        ("не отвечай голосом", []),
        ("только текстом", []),
        ("don't speak, find the answer", []),
        ("ответь голосом", ["Useful answer"]),
        ("найди ответ", ["Useful answer"]),
    ],
)
def test_goal_controls_optional_speech(tmp_path: Path, goal: str, expected: list[str]) -> None:
    from test_agent_graph import PLAN, Chats, make_settings, sandbox

    from deskpilot.fake_model import ai_tool_call
    from deskpilot.ui.protocol import RunOutcome, SubmitGoal

    root = sandbox(tmp_path)
    settings = make_settings(root, sandbox_dir=root)
    speech, sink = FakeSpeech(), Sink()
    session = AgentSession(
        settings,
        sink=sink,
        mode="mock",
        base_dir=tmp_path / "home",
        use_cache=False,
        speech=speech,
        chat_factory=Chats(
            settings,
            fast=[
                PLAN,
                ai_tool_call("user__say", {"text": "Progress", "intent": "progress"}),
                ai_tool_call(
                    "finish", {"summary": "Answer", "success": False, "speech": "Useful answer"}
                ),
            ],
        ),
    )
    session.handle(SubmitGoal(text=goal))
    sink.wait(RunOutcome)
    session.close()
    spoken = [text for text, _ in speech.spoken]
    assert spoken == expected


@pytest.mark.parametrize("intent", ["answer", "blocker"])
def test_meaningful_message_spoken_once_and_silence_wins(tmp_path: Path, intent: str) -> None:
    speech = FakeSpeech()
    session, _, _ = make(tmp_path, speech=speech)
    session._speech_requested = True
    assert not session.say_with_intent("Working", "progress")
    assert session.say_with_intent("Useful information", intent)
    assert not session.say_with_intent("Another message", intent)
    assert [text for text, _ in speech.spoken] == ["Useful information"]
    session._speech_forbidden = True
    session._last_said = ""
    assert not session.say_with_intent("Silent", intent)
    session.close()


def test_new_run_invalidates_old_outcome_speech(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deskpilot.ui.protocol import RunOutcome

    speech = FakeSpeech()
    session, _, _ = make(tmp_path, speech=speech)
    old_cancel = threading.Event()
    session._cancel = old_cancel
    outcome = RunOutcome(
        run_id="old",
        outcome="completed",
        stop_reason="finished",
        report="Done",
        speech="Old result",
        steps=0,
        kept_urls=(),
    )
    monkeypatch.setattr(session, "_grant_phrases", lambda goal, cancel: goal)
    monkeypatch.setattr(session, "_run", lambda goal, cancel: outcome)

    def rotate_on_outcome(event: object) -> None:
        if isinstance(event, RunOutcome):
            with session._lock:
                session._cancel = threading.Event()

    session._sink = rotate_on_outcome
    session._work("old", old_cancel)
    assert speech.spoken == []
    session.close()
