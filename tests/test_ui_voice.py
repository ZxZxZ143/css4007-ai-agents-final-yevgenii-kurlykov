"""Voice in the island: protocol, bridge routing, shutdown order and voice approvals.

The approval tests use the real ApprovalStore (and, for the end-to-end ones, the real action
gate): a spoken answer approves only through `resolve_voice`, never through the UI.
"""

import re
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_agent_graph import Chats, make_settings, sandbox
from test_ui_app import FakeSession, FakeShell, make_bridge
from test_ui_session import Sink, delete_script

from deskpilot.policy import ApprovalStore
from deskpilot.policy.approvals import VOICE_TTL_S, ApprovalStatus
from deskpilot.policy.types import ActionRequest, ApprovalChannel, RiskClass
from deskpilot.settings import Approvals
from deskpilot.ui import app, protocol
from deskpilot.ui.session import AgentSession

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")

# ---- protocol ----


def test_voice_commands_carry_no_transcript_or_decision() -> None:
    assert protocol.parse_command({"type": "voice_start"}) == protocol.VoiceStart()
    assert protocol.parse_command({"type": "voice_stop"}) == protocol.VoiceStop()
    start = {"type": "voice_start", "purpose": "approval", "approval_id": "a1"}
    assert protocol.parse_command(start).approval_id == "a1"  # type: ignore[union-attr]
    for bad in (
        {"type": "voice_start", "purpose": "approval"},
        {"type": "voice_start", "approval_id": "a1"},
        {"type": "voice_start", "transcript": "подтверждаю 42"},
        {"type": "voice_stop", "confidence": 1.0},
        {"type": "voice_answer", "approval_id": "a1", "transcript": "подтверждаю", "confidence": 1},
        {"type": "voice_final", "purpose": "goal", "text": "x"},
    ):
        with pytest.raises(ValidationError):
            protocol.parse_command(bad)


def test_voice_events_are_bounded() -> None:
    with pytest.raises(ValidationError):
        protocol.VoicePartial(text="я" * (protocol.PARTIAL_MAX + 1))
    with pytest.raises(ValidationError):
        protocol.VoiceFinal(purpose="goal", text="я" * (protocol.GOAL_MAX + 1))
    assert protocol.EVENTS.validate_json(protocol.event_json(protocol.VoiceReady(auto_submit=True)))


# ---- bridge and shutdown ----


class FakeVoice:
    def __init__(self) -> None:
        self.commands: list[protocol.VoiceCommand] = []
        self.cancelled = 0
        self.log: list[str] = []

    def handle(self, command: protocol.VoiceCommand) -> None:
        self.commands.append(command)

    def cancel(self) -> None:
        self.cancelled += 1

    def announce(self) -> None: ...

    def close(self, timeout_s: float = 5.0) -> None:
        self.log.append("voice.close")


def bridge_with_voice() -> tuple[app.Bridge, FakeSession, FakeVoice]:
    session, voice = FakeSession(), FakeVoice()
    return app.Bridge(session, app.EventPump(), FakeShell(), None, voice), session, voice


def test_bridge_routes_voice_commands_to_the_controller_only() -> None:
    bridge, session, voice = bridge_with_voice()
    assert bridge.send({"type": "voice_start"}) == ""
    assert bridge.send({"type": "voice_stop"}) == ""
    assert bridge.send({"type": "voice_cancel"}) == ""
    assert [c.type for c in voice.commands] == ["voice_start", "voice_stop", "voice_cancel"]
    assert session.commands == []


def test_stop_also_cancels_listening() -> None:
    bridge, session, voice = bridge_with_voice()
    assert bridge.send({"type": "stop"}) == ""
    assert voice.cancelled == 1 and [c.type for c in session.commands] == ["stop"]


def test_voice_commands_are_refused_without_a_controller() -> None:
    bridge, session, _ = make_bridge()
    assert bridge.send({"type": "voice_start"}) == "voice unavailable"
    assert bridge.send({"type": "stop"}) == ""
    assert [c.type for c in session.commands] == ["stop"]


def test_bridge_has_no_way_to_answer_an_approval_by_voice() -> None:
    public = {n for n in dir(app.Bridge) if not n.startswith("_")}
    assert not [n for n in public if "voice" in n or "answer" in n]


def test_quit_closes_the_microphone_before_the_session() -> None:
    log: list[str] = []

    class Rec:
        def __init__(self, name: str) -> None:
            self.name = name

        def close(self, timeout_s: float = 5.0) -> None:
            log.append(f"{self.name}.close")

        def stop(self) -> None:
            log.append(f"{self.name}.stop")

    lifecycle = app.Lifecycle(
        Rec("session"),  # type: ignore[arg-type]
        Rec("tray"),
        Rec("hotkey"),
        lambda: log.append("windows"),
        Rec("voice"),
    )
    lifecycle.quit()
    lifecycle.quit()
    assert log == ["voice.close", "session.close", "tray.stop", "hotkey.stop", "windows", "windows"]


def test_holder_relays_voice_answers_to_the_current_session() -> None:
    class Spy(FakeSession):
        def __init__(self) -> None:
            super().__init__()
            self.answers: list[tuple[str, str, float | None]] = []

        def answer_voice(self, approval_id: str, transcript: str, confidence: float | None) -> None:
            self.answers.append((approval_id, transcript, confidence))

    spy = Spy()
    holder = app.SessionHolder(lambda sink: spy, lambda e: None)  # type: ignore[arg-type,return-value]
    holder.answer_voice("a1", "подтверждаю", 0.9)
    assert spy.answers == [("a1", "подтверждаю", 0.9)]


def test_page_voice_code_keeps_the_trust_rules() -> None:
    js = (app.UI_DIR / "app.js").read_text(encoding="utf-8")
    html = (app.UI_DIR / "index.html").read_text(encoding="utf-8")
    assert "function toggleMic(e) {\n  if (!e.isTrusted" in js
    assert '$("#send-btn").onclick = e => { if (e.isTrusted)' in js
    assert "voice_answer" not in js and "confidence" not in js
    assert 'id="mic-btn"' in html and "disabled" in html.split('id="mic-btn"')[1].split(">")[0]


# ---- voice approvals through the real ApprovalStore ----


class Clock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class FixedRng:
    def randint(self, a: int, b: int) -> int:
        return 42


ACTION = ActionRequest(
    run_id="r1",
    tool="files.delete",
    risk_class=RiskClass.DANGEROUS,
    args={"path": "a.txt"},
    summary="Удалить a.txt",
)


class Pending:
    """A voice approval waiting in a real AgentSession worker thread."""

    def __init__(self, tmp_path: Path, timeout_s: float = 10.0) -> None:
        root = sandbox(tmp_path)
        self.sink = Sink()
        self.clock = Clock()
        self.store = ApprovalStore(clock=self.clock, rng=FixedRng())
        self.session = AgentSession(
            make_settings(root),
            sink=self.sink,
            chat_factory=Chats(make_settings(root)),
            mode="mock",
            base_dir=tmp_path / "home",
            use_cache=False,
            approval_timeout_s=timeout_s,
        )
        self.session._approvals = self.store
        self.request = self.store.request(ACTION, ApprovalChannel.VOICE)
        self.result: list[bool] = []
        self.thread = threading.Thread(target=lambda: self.result.append(self._ask()))
        self.thread.start()
        self.ask = self.sink.wait(protocol.ApprovalAsk)

    def _ask(self) -> bool:
        return self.session._approve(self.request)

    def answer(self, text: str, confidence: float | None) -> None:
        self.session.answer_voice(self.request.approval_id, text, confidence)

    def finish(self) -> None:
        self.session.handle(protocol.Deny(approval_id=self.request.approval_id))
        self.thread.join(5)


@windows_only
def test_the_ask_shows_the_code_on_screen_only_and_keeps_the_summary(tmp_path: Path) -> None:
    pending = Pending(tmp_path)
    ask = pending.ask
    assert ask.channel == "voice" and "42" in ask.prompt and "42" not in ask.summary
    assert ask.summary == "Удалить a.txt"
    pending.finish()


@windows_only
@pytest.mark.parametrize("text", ["подтверждаю, сорок два", "Подтверждаю 42", "confirm forty-two"])
def test_the_right_words_and_code_approve(tmp_path: Path, text: str) -> None:
    pending = Pending(tmp_path)
    pending.answer(text, 0.95)
    done = pending.sink.wait(protocol.ApprovalDone)
    pending.thread.join(5)
    assert done.approved and pending.result == [True]
    assert pending.store.status(pending.request.approval_id) is ApprovalStatus.APPROVED


NEVER_APPROVE = [
    pytest.param("подтверждаю, сорок три", 0.95, id="wrong-code"),
    pytest.param("подтверждаю", 0.95, id="no-number"),
    pytest.param("сорок два", 0.95, id="no-confirm-word"),
    pytest.param("подтверждаю, сорок два", 0.5, id="low-confidence"),
    pytest.param("подтверждаю, сорок два", None, id="no-confidence"),
    pytest.param("подтверждаю, сорок два", float("nan"), id="nan-confidence"),
    pytest.param("подтверждаю, сто сорок два", 0.95, id="other-number"),
    pytest.param("подтверждаю, сорок два, сорок три", 0.95, id="two-numbers"),
    pytest.param("Назовите код подтверждения с экрана, подтверждаю сорок два", 0.95, id="echo"),
    pytest.param("", 0.95, id="empty"),
]


@windows_only
@pytest.mark.parametrize(("text", "confidence"), NEVER_APPROVE)
def test_bad_answers_never_approve_and_keep_the_text_buttons(
    tmp_path: Path, text: str, confidence: float | None
) -> None:
    pending = Pending(tmp_path)
    pending.answer(text, confidence)
    fallback = pending.sink.wait(protocol.ApprovalFallback)
    assert fallback.approval_id == pending.request.approval_id
    assert pending.store.status(pending.request.approval_id) is ApprovalStatus.PENDING
    assert pending.result == [] and pending.sink.of(protocol.ApprovalDone) == []
    pending.finish()
    assert pending.result == [False]
    assert pending.store.status(pending.request.approval_id) is not ApprovalStatus.APPROVED


@windows_only
def test_a_fallback_gives_the_text_buttons_a_fresh_expiry(tmp_path: Path) -> None:
    pending = Pending(tmp_path)
    voice_expiry = datetime.fromisoformat(pending.ask.expires_at)
    pending.answer("мусор", 0.9)
    fallback = pending.sink.wait(protocol.ApprovalFallback)
    assert datetime.fromisoformat(fallback.expires_at) > voice_expiry
    pending.session.handle(protocol.Approve(approval_id=pending.request.approval_id))
    assert pending.sink.wait(protocol.ApprovalDone).approved  # the user's own click
    pending.thread.join(5)


@windows_only
def test_a_refusal_word_denies(tmp_path: Path) -> None:
    pending = Pending(tmp_path)
    pending.answer("нет, не подтверждаю сорок два", 0.95)
    done = pending.sink.wait(protocol.ApprovalDone)
    pending.thread.join(5)
    assert not done.approved and done.reason == "user" and pending.result == [False]


@windows_only
def test_an_answer_after_the_voice_window_never_approves(tmp_path: Path) -> None:
    pending = Pending(tmp_path, timeout_s=1.0)
    pending.clock.advance(VOICE_TTL_S + 1)
    pending.answer("подтверждаю, сорок два", 0.95)
    done = pending.sink.wait(protocol.ApprovalDone)
    pending.thread.join(5)
    assert not done.approved and done.reason == "timeout" and pending.result == [False]
    assert pending.store.status(pending.request.approval_id) is ApprovalStatus.EXPIRED


@windows_only
def test_an_answer_with_nothing_pending_or_a_wrong_id_is_stale(tmp_path: Path) -> None:
    pending = Pending(tmp_path)
    pending.session.answer_voice("other-id", "подтверждаю, сорок два", 0.95)
    assert pending.sink.wait(protocol.UiError)
    assert pending.result == []
    pending.finish()
    pending.session.answer_voice(pending.request.approval_id, "подтверждаю, сорок два", 0.95)
    assert pending.sink.wait(protocol.UiError)
    assert pending.store.status(pending.request.approval_id) is not ApprovalStatus.APPROVED


@windows_only
def test_a_text_channel_request_cannot_be_approved_by_voice(tmp_path: Path) -> None:
    pending = Pending(tmp_path)
    pending.finish()
    text_request = pending.store.request(ACTION, ApprovalChannel.TEXT)
    second = threading.Thread(target=lambda: pending.session._approve(text_request))
    second.start()
    pending.sink.wait(protocol.ApprovalAsk)
    pending.session.answer_voice(text_request.approval_id, "подтверждаю 42", 0.99)
    pending.sink.wait(protocol.ApprovalFallback)
    assert pending.store.status(text_request.approval_id) is ApprovalStatus.PENDING
    pending.session.handle(protocol.Deny(approval_id=text_request.approval_id))
    second.join(5)


# ---- end to end: real gate, voice channel ----


def voice_session(tmp_path: Path) -> tuple[AgentSession, Sink, Path]:
    root = sandbox(tmp_path)
    settings = make_settings(root, sandbox_dir=root, approvals=Approvals(dangerous="voice"))
    sink = Sink()
    session = AgentSession(
        settings,
        sink=sink,
        chat_factory=Chats(settings, fast=delete_script(root)),
        mode="mock",
        base_dir=tmp_path / "home",
        use_cache=False,
    )
    session.start()
    return session, sink, root


def spoken(prompt: str) -> int:
    match = re.search(r"\d{2}", prompt)
    assert match
    return int(match.group())


@windows_only
def test_end_to_end_the_shown_code_approves_the_delete(tmp_path: Path) -> None:
    session, sink, root = voice_session(tmp_path)
    session.handle(protocol.SubmitGoal(text="tidy the folder"))
    ask = sink.wait(protocol.ApprovalAsk)
    assert ask.channel == "voice" and "a.txt" in ask.summary
    assert (root / "a.txt").exists()
    session.answer_voice(ask.approval_id, f"подтверждаю {spoken(ask.prompt)}", 0.99)
    assert sink.wait(protocol.ApprovalDone).approved
    assert sink.wait(protocol.RunOutcome).outcome == "completed"
    assert not (root / "a.txt").exists()
    session.close()


@windows_only
def test_end_to_end_a_wrong_code_then_deny_keeps_the_file(tmp_path: Path) -> None:
    session, sink, root = voice_session(tmp_path)
    session.handle(protocol.SubmitGoal(text="tidy the folder"))
    ask = sink.wait(protocol.ApprovalAsk)
    wrong = (spoken(ask.prompt) % 89) + 10
    session.answer_voice(ask.approval_id, f"подтверждаю {wrong}", 0.99)
    sink.wait(protocol.ApprovalFallback)
    session.handle(protocol.Deny(approval_id=ask.approval_id))
    assert not sink.wait(protocol.ApprovalDone).approved
    sink.wait(protocol.RunOutcome)
    assert (root / "a.txt").exists()
    session.close()


@windows_only
def test_end_to_end_close_during_a_voice_approval_denies(tmp_path: Path) -> None:
    session, sink, root = voice_session(tmp_path)
    session.handle(protocol.SubmitGoal(text="tidy the folder"))
    sink.wait(protocol.ApprovalAsk)
    session.close()
    done = sink.wait(protocol.ApprovalDone)
    assert not done.approved and done.reason == "closed" and (root / "a.txt").exists()
