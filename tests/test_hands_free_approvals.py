"""UC-09 part B: voice-only approvals and the spoken takeover answer, hands-free.

Layers, bottom up: the approval store (new code after an unclear answer, fallback), the gate hook
(channel only), build_deps wiring, the takeover answer, the session (cards, refused buttons,
fallbacks) and the controller (microphone opened by Python, never two captures, no leaks).
"""

from __future__ import annotations

import random
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError
from test_agent_graph import Chats, make_settings, sandbox
from test_desktop_tools import Rig, ScriptedUser
from test_ui_session import Sink
from test_voice_controller import SPEECH, Events, Host
from test_voice_controller import Rig as VoiceRig

from deskpilot.agent.deps import (
    TAKEOVER_UNCLEAR_MAX,
    UserStop,
    build_deps,
    make_pause,
    takeover_answer,
)
from deskpilot.agent.dialog import UserAnswer, UserQuestion, WaitClock
from deskpilot.policy import (
    ActionGate,
    ApprovalStore,
    BudgetTracker,
    PathPolicy,
    PolicyDenied,
)
from deskpilot.policy.approvals import (
    TEXT_TTL_S,
    VOICE_ONLY_TRIES,
    VOICE_ONLY_TTL_S,
    VOICE_TTL_S,
    ApprovalRequest,
    ApprovalStatus,
    VoiceResult,
)
from deskpilot.policy.types import (
    ActionRequest,
    ApprovalChannel,
    ReasonCode,
    RiskClass,
    Verdict,
)
from deskpilot.settings import Budgets, Settings
from deskpilot.ui import protocol
from deskpilot.ui.session import AgentSession
from deskpilot.voice.audio import ArraySource, AudioError, MicSilent
from deskpilot.voice.stt import Transcript, VoiceError

T0 = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
TEXT, VOICE = ApprovalChannel.TEXT, ApprovalChannel.VOICE
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")
SILENCE = np.zeros(16000, dtype=np.float32)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class FixedRng:
    def __init__(self, value: int = 47) -> None:
        self.value = value

    def randint(self, a: int, b: int) -> int:
        return self.value


def act(tool: str = "desktop.act", risk: RiskClass = RiskClass.MODIFY, **kw: Any) -> ActionRequest:
    base: dict[str, Any] = {
        "run_id": "r1",
        "tool": tool,
        "risk_class": risk,
        "args": {"n": 1},
        "summary": "Нажать «Отправить»",
    }
    return ActionRequest(**(base | kw))


def voice_only(store: ApprovalStore) -> ApprovalRequest:
    return store.request(act(), VOICE, voice_only=True)


# ---- the store ----------------------------------------------------------------------------


def test_voice_only_request_lives_sixty_seconds_and_hides_its_code_from_speech() -> None:
    store = ApprovalStore(clock=Clock(), rng=FixedRng())
    req = voice_only(store)
    assert req.voice_only and req.expires_at - req.created_at == timedelta(seconds=60)
    assert VOICE_ONLY_TTL_S == 60 and req.challenge_code == "47"
    assert "47" not in req.spoken_prompt and "47" in req.display_text
    plain = store.request(act(tool="files.delete", risk=RiskClass.DANGEROUS), VOICE)
    assert not plain.voice_only
    assert plain.expires_at - plain.created_at == timedelta(seconds=VOICE_TTL_S)


def test_voice_only_needs_the_voice_channel() -> None:
    store = ApprovalStore(clock=Clock(), rng=FixedRng())
    with pytest.raises(ValueError):
        store.request(act(), TEXT, voice_only=True)
    with pytest.raises(ValidationError):
        ApprovalRequest(
            run_id="r",
            action_fingerprint="0" * 64,
            tool="t",
            summary="s",
            channel=TEXT,
            created_at=T0,
            expires_at=T0 + timedelta(seconds=5),
            spoken_prompt="p",
            display_text="p",
            voice_only=True,
        )


@pytest.mark.parametrize(
    ("text", "confidence"),
    [
        ("подтверждаю, сорок два", 0.95),  # wrong code
        ("подтверждаю", 0.95),  # no code
        ("сорок семь", 0.95),  # no confirm word
        ("подтверждаю, сорок семь", 0.5),  # low confidence
        ("подтверждаю, сорок семь", float("nan")),
        ("Назовите код подтверждения с экрана подтверждаю сорок семь", 0.95),  # echo
        ("", 0.95),
    ],
)
def test_unclear_answer_keeps_voice_with_a_new_code_and_renewed_expiry(
    text: str, confidence: float
) -> None:
    clock = Clock()
    store = ApprovalStore(clock=clock, rng=FixedRng())
    req = voice_only(store)
    clock.advance(40)
    assert store.resolve_voice(req.approval_id, text, confidence) is VoiceResult.RETRY
    now = store.get(req.approval_id)
    assert now.channel is VOICE and now.voice_only and now.challenge_code != "47"
    assert now.challenge_code is not None and now.challenge_code in now.display_text
    assert now.expires_at == T0 + timedelta(seconds=40 + VOICE_ONLY_TTL_S)  # renewed
    assert store.status(req.approval_id) is ApprovalStatus.PENDING
    result = store.resolve_voice(req.approval_id, "подтверждаю 47", 0.95)
    assert result is VoiceResult.RETRY  # the old code is dead


def test_the_new_code_never_repeats_the_previous_one_and_works() -> None:
    store = ApprovalStore(clock=Clock(), rng=random.Random(5))
    req = voice_only(store)
    seen = [req.challenge_code]
    for _ in range(VOICE_ONLY_TRIES - 1):
        assert store.resolve_voice(req.approval_id, "бла", 0.99) is VoiceResult.RETRY
        seen.append(store.get(req.approval_id).challenge_code)
    assert all(a != b for a, b in zip(seen, seen[1:], strict=False))
    code = store.get(req.approval_id).challenge_code
    assert store.resolve_voice(req.approval_id, f"подтверждаю {code}", 0.9) is VoiceResult.APPROVED


def test_code_wraps_instead_of_repeating_on_an_unlucky_draw() -> None:
    store = ApprovalStore(clock=Clock(), rng=FixedRng(99))
    req = voice_only(store)
    store.resolve_voice(req.approval_id, "бла", 0.9)
    assert store.get(req.approval_id).challenge_code == "10"


def test_third_unclear_answer_falls_back_to_text_as_before() -> None:
    store = ApprovalStore(clock=Clock(), rng=FixedRng())
    req = voice_only(store)
    results = [store.resolve_voice(req.approval_id, "бла", 0.9) for _ in range(VOICE_ONLY_TRIES)]
    assert results == [VoiceResult.RETRY] * (VOICE_ONLY_TRIES - 1) + [VoiceResult.FALLBACK_TO_TEXT]
    now = store.get(req.approval_id)
    assert now.channel is TEXT and not now.voice_only and now.challenge_code is None
    assert now.expires_at == T0 + timedelta(seconds=TEXT_TTL_S)
    assert store.status(req.approval_id) is ApprovalStatus.PENDING
    assert store.resolve_text(req.approval_id, True) is ApprovalStatus.APPROVED


@pytest.mark.parametrize("confidence", [0.95, 0.1, float("nan")])
def test_a_refusal_word_denies_a_voice_only_request_at_once(confidence: float) -> None:
    store = ApprovalStore(clock=Clock(), rng=FixedRng())
    req = voice_only(store)
    assert store.resolve_voice(req.approval_id, "нет, отмена", confidence) is VoiceResult.DENIED
    assert store.status(req.approval_id) is ApprovalStatus.DENIED


def test_ordinary_voice_requests_behave_as_before() -> None:
    store = ApprovalStore(clock=Clock(), rng=FixedRng())
    req = store.request(act(tool="files.delete", risk=RiskClass.DANGEROUS), VOICE)
    result = store.resolve_voice(req.approval_id, "подтверждаю 47", 0.5)
    assert result is VoiceResult.FALLBACK_TO_TEXT and store.get(req.approval_id).channel is TEXT
    other = store.request(act(tool="files.move", risk=RiskClass.DANGEROUS), VOICE)
    assert store.resolve_voice(other.approval_id, "нет", 0.1) is VoiceResult.FALLBACK_TO_TEXT


def test_silence_is_not_an_unclear_answer_and_time_still_expires_it() -> None:
    clock = Clock()
    store = ApprovalStore(clock=clock, rng=FixedRng())
    req = voice_only(store)
    clock.advance(VOICE_ONLY_TTL_S + 1)  # nobody spoke: the controller never calls resolve_voice
    assert store.status(req.approval_id) is ApprovalStatus.EXPIRED
    result = store.resolve_voice(req.approval_id, "подтверждаю 47", 0.99)
    assert result is VoiceResult.FALLBACK_TO_TEXT
    assert store.status(req.approval_id) is ApprovalStatus.EXPIRED


def test_explicit_fallback_shows_the_buttons_and_never_approves() -> None:
    clock = Clock()
    store = ApprovalStore(clock=clock, rng=FixedRng())
    req = voice_only(store)
    assert store.fall_back_to_text(req.approval_id) is True
    now = store.get(req.approval_id)
    assert now.channel is TEXT and not now.voice_only
    assert store.status(req.approval_id) is ApprovalStatus.PENDING
    assert store.fall_back_to_text(req.approval_id) is False  # nothing left to change
    assert store.consume(req.approval_id, act()) is False
    done = voice_only(store)
    store.resolve_text(done.approval_id, False)
    assert store.fall_back_to_text(done.approval_id) is False
    assert store.status(done.approval_id) is ApprovalStatus.DENIED
    expired = voice_only(store)
    clock.advance(100)
    assert store.fall_back_to_text(expired.approval_id) is False
    assert store.status(expired.approval_id) is ApprovalStatus.EXPIRED
    with pytest.raises(KeyError):
        store.fall_back_to_text("nope")


def test_a_voice_only_approval_is_bound_and_single_use() -> None:
    store = ApprovalStore(clock=Clock(), rng=FixedRng())
    req = voice_only(store)
    result = store.resolve_voice(req.approval_id, "Подтверждаю, сорок семь", 0.9)
    assert result is VoiceResult.APPROVED
    assert store.consume(req.approval_id, act(args={"n": 2})) is False
    assert store.consume(req.approval_id, act()) is True
    assert store.consume(req.approval_id, act()) is False


# ---- the gate hook ------------------------------------------------------------------------

RISKS = {
    "desktop.act": RiskClass.MODIFY,
    "desktop.use": RiskClass.MODIFY,
    "desktop.windows": RiskClass.READ,
    "files.delete": RiskClass.DANGEROUS,
    "files.create_file": RiskClass.MODIFY,
    "bad.tool": RiskClass.FORBIDDEN,
}


def gate_with(
    tmp_path: Path, hook: Any, modify: str = "text", dangerous: str = "text"
) -> ActionGate:
    root = tmp_path / "docs"
    root.mkdir(exist_ok=True)
    settings = Settings(
        allowed_roots=(root,),
        approvals={"modify": modify, "dangerous": dangerous},
        budgets=Budgets(tool_calls=100),
    )
    return ActionGate(
        settings,
        tool_risks=RISKS,
        paths=PathPolicy([root], settings_dir=tmp_path / "settings"),
        budgets=BudgetTracker(settings.budgets),
        approvals=ApprovalStore(),
        voice_only=hook,
    )


@windows_only
@pytest.mark.parametrize("tool", ["desktop.act", "desktop.use"])
@pytest.mark.parametrize("modify", ["none", "text", "voice"])
def test_hook_moves_a_needed_approval_to_voice_whatever_the_settings_say(
    tmp_path: Path, tool: str, modify: str
) -> None:
    gate = gate_with(tmp_path, lambda a: True, modify)
    action = act(tool)
    decision = gate.evaluate(action)
    assert decision.verdict is Verdict.NEEDS_APPROVAL and decision.approval_channel is VOICE
    request = gate.request_approval(action, decision)
    assert request.channel is VOICE and request.voice_only
    assert request.challenge_code is not None


@windows_only
def test_dangerous_approval_also_moves_to_voice_with_text_settings(tmp_path: Path) -> None:
    gate = gate_with(tmp_path, lambda a: True, dangerous="text")
    decision = gate.evaluate(act("files.delete", RiskClass.DANGEROUS))
    assert decision.approval_channel is VOICE
    assert decision.reason is ReasonCode.DANGEROUS_APPROVAL_REQUIRED


@windows_only
def test_hook_never_changes_a_verdict_or_allows_anything(tmp_path: Path) -> None:
    yes = gate_with(tmp_path, lambda a: True, modify="none")
    no = gate_with(tmp_path, None, modify="none")
    for tool, risk in (
        ("desktop.windows", RiskClass.READ),
        ("bad.tool", RiskClass.FORBIDDEN),
        ("unknown.tool", RiskClass.MODIFY),
        ("files.create_file", RiskClass.MODIFY),
        ("desktop.act", RiskClass.MODIFY),
        ("files.delete", RiskClass.DANGEROUS),
    ):
        a, b = yes.evaluate(act(tool, risk)), no.evaluate(act(tool, risk))
        assert (a.verdict, a.reason, a.risk_class) == (b.verdict, b.reason, b.risk_class), tool
        if a.verdict is not Verdict.NEEDS_APPROVAL:
            assert a.approval_channel is None, tool
    assert yes.evaluate(act("files.create_file")).verdict is Verdict.ALLOW


def _boom(_: ActionRequest) -> bool:
    raise RuntimeError("hook failed")


@windows_only
@pytest.mark.parametrize("hook", [lambda a: None, lambda a: "yes", lambda a: 1, _boom])
def test_a_hook_that_is_not_exactly_true_or_fails_keeps_the_settings_channel(
    tmp_path: Path, hook: Any
) -> None:
    gate = gate_with(tmp_path, hook, modify="text")
    decision = gate.evaluate(act())
    assert decision.verdict is Verdict.NEEDS_APPROVAL and decision.approval_channel is TEXT
    assert not gate.request_approval(act(), decision).voice_only


@windows_only
def test_requests_stay_valid_when_readiness_changes_between_the_steps(tmp_path: Path) -> None:
    ready = [True]
    gate = gate_with(tmp_path, lambda a: ready[0])
    action = act()
    first = gate.evaluate(action)  # voice
    ready[0] = False
    request = gate.request_approval(action, first)  # created on the channel of now: text
    assert request.channel is TEXT and not request.voice_only
    gate._approvals.resolve_text(request.approval_id, True)
    ready[0] = True
    permit = gate.authorize(action, approval_id=request.approval_id)  # decision is voice again
    assert permit.approval_id == request.approval_id

    action2 = act(args={"n": 2})
    voice_request = gate.request_approval(action2, gate.evaluate(action2))
    assert voice_request.voice_only
    ready[0] = False  # voice goes away while the person is speaking
    said = f"подтверждаю {voice_request.challenge_code}"
    assert gate._approvals.resolve_voice(voice_request.approval_id, said, 0.95) is (
        VoiceResult.APPROVED
    )
    assert gate.authorize(action2, approval_id=voice_request.approval_id).approval_id


@windows_only
def test_a_pending_or_missing_approval_is_still_refused_under_the_hook(tmp_path: Path) -> None:
    gate = gate_with(tmp_path, lambda a: True)
    action = act()
    request = gate.request_approval(action, gate.evaluate(action))
    with pytest.raises(PolicyDenied):
        gate.authorize(action, approval_id=request.approval_id)  # still pending
    with pytest.raises(PolicyDenied):
        gate.authorize(action)


# ---- build_deps wiring --------------------------------------------------------------------


def deps_with(tmp_path: Path, rig: Rig, ready: list[bool] | None) -> Any:
    return build_deps(
        rig.settings,
        "work with a program",
        chat_factory=lambda _model: None,  # type: ignore[arg-type, return-value]
        trace_path=tmp_path / f"t{id(ready)}.jsonl",
        desktop=rig.hooks,
        voice_ready=None if ready is None else (lambda: ready[0]),
    )


@windows_only
def test_desktop_tools_ask_by_voice_only_when_voice_is_ready(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    ready = [True]
    deps = deps_with(tmp_path, rig, ready)
    use = act("desktop.use", run_id=deps.run_id)
    decision = deps.gate.evaluate(use)
    assert decision.verdict is Verdict.NEEDS_APPROVAL and decision.approval_channel is VOICE
    assert deps.gate.request_approval(use, decision).voice_only
    ready[0] = False
    assert deps.gate.evaluate(use).approval_channel is TEXT
    plain = deps_with(tmp_path, rig, None)
    assert plain.gate.evaluate(
        use.model_copy(update={"run_id": plain.run_id})
    ).approval_channel is (TEXT)


@windows_only
def test_after_desktop_use_every_approval_of_the_run_is_spoken(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    ready = [True]
    deps = deps_with(tmp_path, rig, ready)
    path = str(rig.settings.allowed_roots[0] / "x.txt")
    delete = deps.registry.build_action(deps.run_id, "files.delete", {"path": path})
    assert deps.desktop is not None and not deps.desktop.has_permission
    before = deps.gate.evaluate(delete)
    assert before.verdict is Verdict.NEEDS_APPROVAL and before.approval_channel is TEXT
    win = rig.src.add("Editor", exe=r"C:\Program Files\Editor\editor.exe")
    deps.desktop.session.allow_control(win)
    assert deps.desktop.has_permission
    after = deps.gate.evaluate(delete)
    assert after.verdict is Verdict.NEEDS_APPROVAL and after.approval_channel is VOICE
    ready[0] = False
    assert deps.gate.evaluate(delete).approval_channel is TEXT


# ---- the takeover answer ------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["продолжить", "Продолжай.", "ПРОДОЛЖАЕМ!", "да", "Да,", "continue", "Yes", " yes. "],
)
def test_only_a_lone_continue_word_continues(text: str) -> None:
    assert takeover_answer(text) == "go"


@pytest.mark.parametrize(
    "text",
    [
        "остановить",
        "стоп",
        "хватит",
        "нет",
        "отмена",
        "останови",
        "Остановись!",
        "stop",
        "No",
        "cancel",
        "да нет",
        "yes stop",
    ],
)
def test_a_stop_or_refusal_word_stops_whatever_else_is_said(text: str) -> None:
    assert takeover_answer(text) == "stop"


@pytest.mark.parametrize(
    "text", ["", "продолжить пожалуйста", "да да", "continue please", "хорошо", "ну да ладно", "42"]
)
def test_anything_else_is_unclear(text: str) -> None:
    assert takeover_answer(text) == "unclear"


class Voiced(ScriptedUser):
    """A user channel that offers voice answers and records how often it was asked to listen."""

    def __init__(self, *answers: UserAnswer | str) -> None:
        super().__init__(*answers)
        self.listens = 0
        self.order: list[str] = []

    def listen_next(self) -> None:
        self.listens += 1
        self.order.append("listen")

    def ask(self, question: UserQuestion) -> UserAnswer:
        self.order.append("ask")
        return super().ask(question)


def pause_for(user: Voiced | None, ready: Any = lambda: True) -> tuple[Any, UserStop]:
    stop = UserStop()
    return make_pause(user, WaitClock(time.monotonic), "ru", stop, ready), stop


def test_spoken_continue_continues_and_listening_opens_for_the_question() -> None:
    user = Voiced("да")
    pause, stop = pause_for(user)
    assert pause() is True and not stop.requested
    assert user.order == ["listen", "ask"] and len(user.questions) == 1


def test_spoken_stop_stops_the_run() -> None:
    user = Voiced("Хватит.")
    pause, stop = pause_for(user)
    assert pause() is False and stop.requested


def test_unclear_text_is_asked_again_by_voice_then_waits_for_the_buttons() -> None:
    user = Voiced("э-э", "что?", "может быть", "ну")
    pause, stop = pause_for(user)
    assert pause() is False and not stop.requested
    assert len(user.questions) == TAKEOVER_UNCLEAR_MAX + 1
    assert user.listens == TAKEOVER_UNCLEAR_MAX  # the last ask waits for the buttons


def test_an_unclear_answer_then_a_clear_one() -> None:
    user = Voiced("хм", "продолжить")
    pause, _ = pause_for(user)
    assert pause() is True and len(user.questions) == 2


def test_without_ready_voice_the_question_is_buttons_only() -> None:
    user = Voiced("продолжить")
    pause, _ = pause_for(user, ready=lambda: False)
    assert pause() is True and user.listens == 0
    user = Voiced("продолжить")
    assert make_pause(user, WaitClock(time.monotonic), "ru", UserStop())() is True
    assert user.listens == 0
    boom = Voiced("продолжить")
    pause, _ = pause_for(boom, ready=lambda: 1 / 0 > 1)  # a failing check fails closed
    assert pause() is False and boom.listens == 0


@pytest.mark.parametrize("reason", ["timeout", "unavailable"])
def test_timeout_and_unavailable_do_not_continue(reason: str) -> None:
    user = Voiced(UserAnswer(reason=reason))  # type: ignore[arg-type]
    pause, stop = pause_for(user)
    assert pause() is False and not stop.requested and len(user.questions) == 1


@pytest.mark.parametrize("reason", ["stopped", "closed"])
def test_stopped_and_closed_end_the_run(reason: str) -> None:
    user = Voiced(UserAnswer(reason=reason))  # type: ignore[arg-type]
    pause, stop = pause_for(user)
    assert pause() is False and stop.requested


def test_a_button_answer_is_read_the_same_way() -> None:
    for text, verdict in (("Продолжить", True), ("Остановить", False), ("Continue", True)):
        user = Voiced(text)
        pause, stop = pause_for(user, ready=lambda: False)
        assert pause() is verdict and stop.requested is (not verdict)


# ---- the session --------------------------------------------------------------------------


class Listener:
    """A fake controller as the session sees it."""

    def __init__(self, ready: bool = True, boom: bool = False) -> None:
        self.ready, self.boom = ready, boom
        self.calls: list[tuple[str, str]] = []
        self.stops: list[str] = []

    def hands_free_ready(self) -> bool:
        return self.ready

    def listen_for(self, kind: str, item_id: str) -> None:
        if self.boom:
            raise RuntimeError("no microphone")
        self.calls.append((kind, item_id))

    def stop_listening(self, item_id: str) -> None:
        self.stops.append(item_id)


class Desk:
    """A voice-only approval waiting in a real AgentSession worker thread."""

    def __init__(
        self, tmp_path: Path, listener: Listener | None = None, timeout_s: float = 10.0
    ) -> None:
        root = sandbox(tmp_path)
        self.sink = Sink()
        self.store = ApprovalStore(rng=FixedRng())
        self.listener = listener or Listener()
        self.session = AgentSession(
            make_settings(root),
            sink=self.sink,
            chat_factory=Chats(make_settings(root)),
            mode="mock",
            base_dir=tmp_path / "home",
            use_cache=False,
            approval_timeout_s=timeout_s,
        )
        self.session.set_hands_free(self.listener)
        self.session._approvals = self.store
        self.request = voice_only(self.store)
        self.result: list[bool] = []
        self.thread = threading.Thread(
            target=lambda: self.result.append(self.session._approve(self.request)), daemon=True
        )
        self.thread.start()
        self.ask = self.sink.wait(protocol.ApprovalAsk)

    @property
    def id(self) -> str:
        return self.request.approval_id

    def say(self, text: str, confidence: float | None = 0.95) -> None:
        self.session.answer_voice(self.id, text, confidence)

    def wait_listening(self) -> None:
        deadline = time.monotonic() + 5
        while not self.listener.calls and time.monotonic() < deadline:
            time.sleep(0.01)

    def end(self) -> None:
        self.session.handle(protocol.Deny(approval_id=self.id))
        self.thread.join(5)


@windows_only
def test_the_card_is_voice_only_and_the_microphone_opens_for_that_approval(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    desk.wait_listening()
    ask = desk.ask
    assert ask.voice_only and ask.channel == "voice" and "47" in ask.prompt
    assert "47" not in ask.summary and ask.grant_offer == ""
    assert desk.listener.calls == [("approval", desk.id)]
    desk.end()
    assert desk.listener.stops[-1] == desk.id and desk.result == [False]


@windows_only
def test_approve_and_always_allow_are_refused_while_voice_only(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    desk.session.handle(protocol.Approve(approval_id=desk.id))
    desk.session.handle(protocol.ApproveAlways(approval_id=desk.id))
    errors = desk.sink.of(protocol.UiError)
    assert len(errors) == 2 and all(not e.ends_run for e in errors)
    assert not desk.sink.of(protocol.ApprovalDone) and desk.thread.is_alive()
    assert desk.store.status(desk.id) is ApprovalStatus.PENDING
    desk.end()
    assert desk.result == [False]


@windows_only
def test_even_a_forced_resolve_cannot_approve_without_the_spoken_code(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    assert desk.session._resolve(desk.id, True, "user")  # something other than answer_voice
    desk.thread.join(5)
    assert desk.result == [False]
    assert desk.sink.wait(protocol.ApprovalDone).approved is False


@windows_only
def test_unclear_answer_keeps_listening_with_a_new_code_then_the_new_code_approves(
    tmp_path: Path,
) -> None:
    desk = Desk(tmp_path)
    desk.say("подтверждаю, сорок два")
    retry = desk.sink.wait(protocol.ApprovalRetry)
    assert retry.approval_id == desk.id and "47" not in retry.prompt and retry.message
    assert desk.thread.is_alive() and desk.listener.stops == []  # still listening
    second = desk.store.get(desk.id).challenge_code
    desk.say("подтверждаю, 47")  # the first code is dead
    desk.sink.wait(protocol.ApprovalRetry)
    code = desk.store.get(desk.id).challenge_code
    assert second is not None and code is not None and code != second
    desk.say(f"подтверждаю {code}")
    done = desk.sink.wait(protocol.ApprovalDone)
    desk.thread.join(5)
    assert done.approved and desk.result == [True] and set(desk.listener.stops) == {desk.id}


@windows_only
def test_three_unclear_answers_show_the_buttons_and_they_work(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    for _ in range(VOICE_ONLY_TRIES):
        desk.say("бла бла")
    fb = desk.sink.wait(protocol.ApprovalFallback)
    assert fb.approval_id == desk.id and len(desk.sink.of(protocol.ApprovalRetry)) == 2
    assert desk.listener.stops == [desk.id]
    desk.session.handle(protocol.Approve(approval_id=desk.id))
    assert desk.sink.wait(protocol.ApprovalDone).approved
    desk.thread.join(5)
    assert desk.result == [True]


@windows_only
def test_a_refusal_word_denies_at_once_and_closes_the_microphone(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    desk.say("нет", 0.3)
    done = desk.sink.wait(protocol.ApprovalDone)
    desk.thread.join(5)
    assert not done.approved and set(desk.listener.stops) == {desk.id} and desk.result == [False]


@windows_only
def test_timeout_and_stop_close_the_microphone_and_deny(tmp_path: Path) -> None:
    desk = Desk(tmp_path, timeout_s=0.3)
    desk.thread.join(5)
    assert desk.result == [False] and set(desk.listener.stops) == {desk.id}
    assert desk.sink.wait(protocol.ApprovalDone).reason == "timeout"
    (tmp_path / "b").mkdir()
    other = Desk(tmp_path / "b")
    other.session._busy = True
    other.session.handle(protocol.Stop())
    other.thread.join(5)
    assert other.result == [False] and set(other.listener.stops) == {other.id}


@windows_only
def test_close_of_the_session_closes_the_microphone(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    desk.session.close()
    desk.thread.join(5)
    assert desk.result == [False] and set(desk.listener.stops) == {desk.id}


@windows_only
@pytest.mark.parametrize("kw", [{"ready": False}, {"boom": True}], ids=["not-ready", "start-fails"])
def test_not_ready_or_a_failing_start_falls_back_to_buttons_at_once(
    tmp_path: Path, kw: dict[str, bool]
) -> None:
    desk = Desk(tmp_path, Listener(**kw))
    fb = desk.sink.wait(protocol.ApprovalFallback)
    assert fb.approval_id == desk.id and "buttons" in fb.message
    assert desk.store.status(desk.id) is ApprovalStatus.PENDING
    assert not desk.store.get(desk.id).voice_only
    assert desk.thread.is_alive()  # the run waits for the buttons, never approved
    desk.session.handle(protocol.Approve(approval_id=desk.id))
    desk.thread.join(5)
    assert desk.result == [True]


@windows_only
def test_a_microphone_failure_reported_later_falls_back_and_never_approves(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    desk.session.listen_failed("approval", desk.id)
    fb = desk.sink.wait(protocol.ApprovalFallback)
    assert fb.approval_id == desk.id
    assert desk.store.status(desk.id) is ApprovalStatus.PENDING and desk.thread.is_alive()
    desk.session.listen_failed("approval", desk.id)  # nothing left to change
    desk.session.listen_failed("approval", "other")
    assert len(desk.sink.of(protocol.ApprovalFallback)) == 1
    desk.end()
    assert desk.result == [False]


def make_session(tmp_path: Path, **kw: Any) -> tuple[AgentSession, Sink]:
    root = sandbox(tmp_path)
    sink = Sink()
    session = AgentSession(
        make_settings(root),
        sink=sink,
        chat_factory=Chats(make_settings(root)),
        mode="mock",
        base_dir=tmp_path / "home",
        use_cache=False,
        **kw,
    )
    return session, sink


@windows_only
def test_ordinary_voice_requests_do_not_open_the_microphone(tmp_path: Path) -> None:
    session, sink = make_session(tmp_path)
    listener = Listener()
    session.set_hands_free(listener)
    store = ApprovalStore(rng=FixedRng())
    session._approvals = store
    request = store.request(act("files.delete", RiskClass.DANGEROUS), VOICE)
    thread = threading.Thread(target=lambda: session._approve(request), daemon=True)
    thread.start()
    ask = sink.wait(protocol.ApprovalAsk)
    assert not ask.voice_only and listener.calls == []
    session.handle(protocol.Deny(approval_id=request.approval_id))
    thread.join(5)


@windows_only
def test_the_takeover_question_listens_only_when_asked_to_and_after_it_was_spoken(
    tmp_path: Path,
) -> None:
    from deskpilot.voice.tts import FakeSpeech

    speech = FakeSpeech()
    session, sink = make_session(tmp_path, speech=speech)
    listener = Listener()
    session.set_hands_free(listener)
    question = UserQuestion(question="Продолжить?", options=("Продолжить", "Остановить"))
    answers: list[UserAnswer] = []

    def ask() -> None:
        answers.append(session.ask(question))

    session.listen_next()
    speech.set_speaking(True)  # DeskPilot is reading the question aloud
    thread = threading.Thread(target=ask, daemon=True)
    thread.start()
    asked = sink.wait(protocol.QuestionAsk)
    time.sleep(0.6)
    assert listener.calls == []  # not while it speaks
    speech.set_speaking(False)
    deadline = time.monotonic() + 5
    while not listener.calls and time.monotonic() < deadline:
        time.sleep(0.02)
    assert listener.calls == [("answer", asked.question_id)]
    # an echo or noise read as "yes", or an answer to an older question, continues nothing
    for low in (0.1, None, float("nan")):
        assert not session.answer_listened(asked.question_id, "да", low)
    assert not session.answer_listened("older", "продолжить", 0.95)
    assert answers == []
    assert session.answer_listened(asked.question_id, "продолжить", 0.95)
    thread.join(5)
    assert answers[0].text == "продолжить" and listener.stops == [asked.question_id]

    # the next question is an ordinary one: no flag, no microphone
    listener.calls.clear()
    plain = threading.Thread(target=ask, daemon=True)
    plain.start()
    sink.wait(protocol.QuestionAsk)
    time.sleep(0.4)
    assert listener.calls == []
    session.answer_question("ok")
    plain.join(5)
    session.close()


@windows_only
def test_a_stop_word_stops_the_takeover_question_even_when_poorly_recognized(
    tmp_path: Path,
) -> None:
    session, sink = make_session(tmp_path)
    answers: list[UserAnswer] = []
    question = UserQuestion(question="Продолжить?", options=("Продолжить", "Остановить"))
    thread = threading.Thread(target=lambda: answers.append(session.ask(question)), daemon=True)
    thread.start()
    asked = sink.wait(protocol.QuestionAsk)
    assert session.answer_listened(asked.question_id, "стоп", 0.3)
    thread.join(5)
    assert answers[0].text == "стоп"
    session.close()


@windows_only
def test_a_failed_microphone_for_the_takeover_question_only_reports(tmp_path: Path) -> None:
    session, sink = make_session(tmp_path)
    session.listen_failed("answer", "q1")
    assert sink.wait(protocol.UiError).ends_run is False


def test_protocol_events_are_bounded() -> None:
    plain = protocol.ApprovalAsk(approval_id="a", run_id="r", tool="t", summary="s", expires_at="x")
    assert not plain.voice_only and plain.model_copy(update={"voice_only": True}).voice_only
    with pytest.raises(ValidationError):
        protocol.ApprovalRetry(approval_id="a", expires_at="x", prompt="я" * 201)
    with pytest.raises(ValidationError):
        protocol.ApprovalRetry(approval_id="a", expires_at="x", prompt="p", message="я" * 301)
    event = protocol.ApprovalRetry(approval_id="a", expires_at="x", prompt="p")
    assert protocol.EVENTS.validate_json(protocol.event_json(event)) == event
    with pytest.raises(ValidationError):
        protocol.parse_command({"type": "approve", "approval_id": "a", "voice_only": False})


# ---- the controller -----------------------------------------------------------------------


class Script:
    """Final engine that returns scripted transcripts; the last one repeats."""

    def __init__(self, *items: tuple[str, float | None] | Exception) -> None:
        self.items = list(items)
        self.calls = 0

    def transcribe(self, samples: np.ndarray) -> Transcript:
        self.calls += 1
        item = self.items.pop(0) if len(self.items) > 1 else self.items[0]
        if isinstance(item, Exception):
            raise item
        return Transcript(text=item[0], confidence=item[1], duration_ms=100)


class Mic:
    """Counts open sources: two at once would be a bug."""

    def __init__(self, *recordings: np.ndarray) -> None:
        self.recordings = list(recordings)
        self.open = 0
        self.max_open = 0
        self.made = 0
        self.lock = threading.Lock()

    def __call__(self) -> ArraySource:
        with self.lock:
            self.made += 1
            samples = self.recordings.pop(0) if len(self.recordings) > 1 else self.recordings[0]
        mic = self
        source = ArraySource(samples)
        real_start, real_close = source.start, source.close

        def start() -> None:
            with mic.lock:
                mic.open += 1
                mic.max_open = max(mic.max_open, mic.open)
            real_start()

        def close() -> None:
            with mic.lock:
                if source.started and not source.closed:
                    mic.open -= 1
            real_close()

        source.start, source.close = start, close  # type: ignore[method-assign]
        return source


class ListenHost(Host):
    def __init__(self) -> None:
        super().__init__()
        self.failed: list[tuple[str, str]] = []
        self.questions: list[tuple[str, str, float | None]] = []
        self.takes = 1  # the answer that the host accepts

    def listen_failed(self, kind: str, item_id: str) -> None:
        self.failed.append((kind, item_id))

    def answer_listened(self, question_id: str, text: str, confidence: float | None) -> bool:
        self.questions.append((question_id, text, confidence))
        return len(self.questions) >= self.takes


class Listening(VoiceRig):
    def __init__(self, script: Script, mic: Mic) -> None:
        self.script, self.mic = script, mic
        super().__init__(host=ListenHost(), models_present=lambda: True)
        self.host: ListenHost
        self.controller._make_source = mic  # type: ignore[assignment]
        self.controller._make_final = lambda: script  # type: ignore[assignment]

    def wait_for(self, check: Any, seconds: float = 5.0) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if check():
                return True
            time.sleep(0.01)
        return False


def no_listener_threads() -> bool:
    end = time.monotonic() + 3
    while time.monotonic() < end:
        if not [t for t in threading.enumerate() if t.name == "deskpilot-listen"]:
            return True
        time.sleep(0.01)
    return False


def test_hands_free_approval_answer_reaches_the_host_and_stops_when_released() -> None:
    mic = Mic(SPEECH)
    rig = Listening(Script(("подтверждаю, сорок семь", 0.93)), mic)
    rig.controller.listen_for("approval", "ap-1")
    assert rig.wait_for(lambda: rig.host.answers)
    assert rig.host.answers[0] == ("ap-1", "подтверждаю, сорок семь", 0.93)
    assert rig.host.commands == []  # the controller never decides
    rig.controller.stop_listening("ap-1")
    assert no_listener_threads() and mic.open == 0 and not rig.controller.active
    rig.controller.close()


def test_silence_and_unclear_answers_just_listen_again_until_released() -> None:
    mic = Mic(SILENCE, SILENCE, SPEECH)
    rig = Listening(Script(("э-э", 0.9)), mic)
    rig.controller.listen_for("approval", "ap-1")
    assert rig.wait_for(lambda: len(rig.host.answers) >= 3)  # keeps going after each answer
    assert mic.made >= 4 and mic.max_open == 1
    rig.controller.stop_listening("ap-1")
    assert no_listener_threads() and mic.open == 0
    assert rig.host.failed == []


def test_nothing_heard_sends_nothing() -> None:
    mic = Mic(SILENCE)
    rig = Listening(Script(("не должно прозвучать", 0.9)), mic)
    rig.controller.listen_for("approval", "ap-1")
    assert rig.wait_for(lambda: mic.made >= 3)
    assert rig.host.answers == [] and rig.script.calls == 0
    rig.controller.close()
    assert no_listener_threads() and mic.open == 0


@pytest.mark.parametrize(
    "failure",
    [VoiceError("model missing"), AudioError("no device"), MicSilent("muted"), RuntimeError("x")],
    ids=["voice", "audio", "silent", "bug"],
)
def test_a_failing_model_or_microphone_is_reported_once_and_paused(failure: Exception) -> None:
    mic = Mic(SPEECH)
    rig = Listening(Script(failure), mic)
    assert rig.controller.hands_free_ready()
    rig.controller.listen_for("approval", "ap-1")
    assert rig.wait_for(lambda: rig.host.failed)
    assert rig.host.failed == [("approval", "ap-1")] and rig.host.answers == []
    assert no_listener_threads() and mic.open == 0
    assert not rig.controller.hands_free_ready()  # the next request goes straight to the buttons


def test_a_microphone_that_cannot_open_is_a_failure_too() -> None:
    rig = Listening(Script(("x", 0.9)), Mic(SPEECH))

    def broken() -> ArraySource:
        raise AudioError("no device")

    rig.controller._make_source = broken  # type: ignore[assignment]
    rig.controller.listen_for("approval", "ap-1")
    assert rig.wait_for(lambda: rig.host.failed) and no_listener_threads()


def test_readiness_needs_models_and_an_open_controller() -> None:
    rig = Listening(Script(("x", 0.9)), Mic(SPEECH))
    assert rig.controller.hands_free_ready()
    rig.controller._models_present = lambda: False
    assert not rig.controller.hands_free_ready()
    rig.controller._models_present = lambda: 1 / 0 > 1  # type: ignore[assignment]
    assert not rig.controller.hands_free_ready()
    rig.controller._models_present = lambda: True
    rig.controller.close()
    assert not rig.controller.hands_free_ready()
    rig.controller.listen_for("approval", "late")  # closed: nothing starts
    assert no_listener_threads()


def test_it_does_not_listen_while_deskpilot_speaks() -> None:
    mic = Mic(SPEECH)
    rig = Listening(Script(("подтверждаю 47", 0.9)), mic)
    rig.controller.mute()  # the speech engine started
    rig.controller.listen_for("approval", "ap-1")
    time.sleep(0.5)
    assert mic.made == 0 and rig.host.answers == []
    rig.controller.unmute()
    assert rig.wait_for(lambda: rig.host.answers)  # after the echo tail
    rig.controller.close()
    assert no_listener_threads()


def test_a_running_capture_is_not_broken_and_no_two_captures_overlap() -> None:
    mic = Mic(SPEECH)
    rig = Listening(Script(("подтверждаю 47", 0.9)), mic)
    rig.controller._thread = threading.current_thread()  # a push-to-talk capture is running
    rig.controller.listen_for("approval", "ap-1")
    time.sleep(0.4)
    assert mic.made == 0 and rig.controller._thread is threading.current_thread()
    with rig.controller._lock:
        rig.controller._thread = None
    assert rig.wait_for(lambda: rig.host.answers)
    rig.controller.close()
    assert mic.max_open == 1 and no_listener_threads()


def test_a_wake_capture_in_progress_is_waited_for() -> None:
    mic = Mic(SPEECH)
    rig = Listening(Script(("подтверждаю 47", 0.9)), mic)
    rig.controller._hands_free = True
    rig.controller.listen_for("approval", "ap-1")
    time.sleep(0.3)
    assert mic.made == 0
    rig.controller._hands_free = False
    assert rig.wait_for(lambda: rig.host.answers)
    rig.controller.close()


def test_release_while_a_capture_runs_closes_the_microphone_and_sends_nothing() -> None:
    mic = Mic(SILENCE)
    rig = Listening(Script(("подтверждаю 47", 0.9)), mic)
    rig.controller.listen_for("approval", "ap-1")
    assert rig.wait_for(lambda: mic.made >= 1)
    rig.controller.stop_listening("other")  # another request: no effect
    assert rig.controller._listen is not None
    rig.controller.stop_listening("ap-1")
    assert no_listener_threads() and mic.open == 0 and rig.host.answers == []


def test_a_newer_listening_replaces_the_older_one() -> None:
    mic = Mic(SILENCE)
    rig = Listening(Script(("x", 0.9)), mic)
    rig.controller.listen_for("approval", "ap-1")
    rig.controller.listen_for("approval", "ap-2")
    time.sleep(0.2)
    assert len([t for t in threading.enumerate() if t.name == "deskpilot-listen"]) == 1
    assert mic.max_open == 1
    rig.controller.close()
    assert no_listener_threads()


def test_the_takeover_answer_goes_to_the_question_once() -> None:
    mic = Mic(SPEECH)
    rig = Listening(Script(("да", 0.4), ("продолжить", 0.9)), mic)
    rig.host.takes = 2  # the host does not take the first text: listening goes on
    rig.controller.listen_for("answer", "q-1")
    assert rig.wait_for(lambda: len(rig.host.questions) == 2)
    assert rig.host.questions == [("q-1", "да", 0.4), ("q-1", "продолжить", 0.9)]
    assert rig.host.answers == []
    assert no_listener_threads() and mic.open == 0  # one answer per question


def test_goal_submission_is_never_made_from_what_a_waiting_request_hears() -> None:
    rig = Listening(Script(("x", 0.9)), Mic(SILENCE))
    rig.controller.listen_for("approval", "ap-1")
    assert rig.wait_for(lambda: rig.controller._listen is not None)
    rig.controller._deliver_hands_free("открой блокнот подтверждаю 47", "джарвис")
    rig.controller._deliver_hands_free("подтверждаю, сорок семь", "джарвис")
    assert rig.host.commands == [] and rig.host.answers == []  # no goal, no approval
    rig.controller.close()


def test_events_show_the_listening_state_for_the_approval_purpose() -> None:
    rig = Listening(Script(("э-э", 0.9)), Mic(SPEECH))
    rig.controller.listen_for("approval", "ap-1")
    assert rig.wait_for(lambda: rig.host.answers)
    events: Events = rig.events
    states = [(e.state, e.purpose) for e in events.of(protocol.VoiceState)]
    assert ("listening", "approval") in states and ("transcribing", "approval") in states
    assert all(p == "approval" for _, p in states)
    rig.controller.close()
