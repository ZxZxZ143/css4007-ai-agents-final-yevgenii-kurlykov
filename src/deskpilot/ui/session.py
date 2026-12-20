"""AgentSession: run DeskPilot goals for the desktop UI and relay approvals.

The UI sends commands through `handle()` and receives events through `sink`. A goal runs in one
daemon worker thread, so `sink` may be called from that thread (and from the caller of `handle`
or `close`): it must be thread-safe and must not block. The session holds no policy logic: the
action gate decides, the session only asks the user and relays the answer. Only an `Approve` with
the exact id of the pending request approves; timeouts, stop, close and errors all deny.

Progress text is built from fixed phrases and tool names only. No tool argument, page text or
command output is ever copied into an event field except the final report.
"""

from __future__ import annotations

import contextlib
import logging
import math
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, Protocol

from langchain_core.language_models.chat_models import BaseChatModel

from deskpilot import __version__
from deskpilot.agent import RunResult, build_deps, run_goal
from deskpilot.agent.deps import WebHooks, takeover_answer
from deskpilot.agent.dialog import UserAnswer, UserQuestion
from deskpilot.agent.runner import PREFILTER_REFUSED, report_for
from deskpilot.agent.session import SessionStore
from deskpilot.cache import RecipeCache
from deskpilot.limits import CREATE_ONLY_TOOLS
from deskpilot.model import ModelConfigError
from deskpilot.policy import (
    ApprovalChannel,
    ApprovalRequest,
    ApprovalStore,
    GrantStore,
    PathPolicy,
)
from deskpilot.policy.approvals import VOICE_MIN_CONFIDENCE, ApprovalStatus, VoiceResult
from deskpilot.policy.grant_phrases import (
    PhraseAnalysis,
    analyze_grant_phrase,
    analyze_revoke_phrase,
)
from deskpilot.policy.grants import GrantError, GrantOffer, offer_for
from deskpilot.policy.types import ActionRequest
from deskpilot.prefilter import evaluate
from deskpilot.settings import Settings
from deskpilot.trace import EventKind, TraceEvent
from deskpilot.ui.protocol import (
    ANSWER_MAX,
    GOAL_MAX,
    GRANT_ITEMS_MAX,
    GRANT_TEXT_MAX,
    OPTION_MAX,
    OPTIONS_MAX,
    QUESTION_MAX,
    TEXT_MAX,
    AnswerQuestion,
    ApprovalAsk,
    ApprovalDone,
    ApprovalFallback,
    ApprovalRetry,
    Approve,
    ApproveAlways,
    CaptureBundleSelected,
    ClickOnlySelected,
    Deny,
    GrantCancel,
    GrantConfirm,
    GrantDone,
    GrantSave,
    NewDialog,
    NewSession,
    Progress,
    QuestionAsk,
    QuestionDone,
    Ready,
    RunOutcome,
    RunStarted,
    Say,
    SelectCaptureBundle,
    SelectClickOnly,
    Speaking,
    Stop,
    StopSpeech,
    SubmitGoal,
    UiCommand,
    UiError,
    UiEvent,
)
from deskpilot.voice.tts import SpeechOutput

log = logging.getLogger(__name__)

SPEECH_GRACE_S = 0.3  # speech starts in another thread: wait this long before asking "speaking?"
SPEECH_WAIT_S = 20.0  # the microphone waits at most this long for DeskPilot to stop speaking

Reason = Literal["user", "timeout", "stopped", "closed"]
AnswerReason = Literal["answered", "timeout", "stopped", "closed"]

_PHRASES = {
    "ru": {
        "thinking": "Думаю",
        "started": "Выполняю",
        "ok": "Готово",
        "error": "Ошибка",
        "denied": "Отклонено политикой",
        "no_key": "Не задан OPENAI_API_KEY. Добавьте его в файл .env или в окружение.",
        "busy": "Предыдущая задача ещё выполняется.",
        "stale": "Это подтверждение не ожидается или уже устарело.",
        "stale_q": "Такой вопрос не ожидается или уже устарел.",
        "stale_c": "Это предложение сохранить правило не ожидается или уже устарело.",
        "grant_note": "по постоянному разрешению",
        "grant_saved": "Постоянных разрешений сохранено: {n}.",
        "grant_none": "Правило не сохранено.",
        "grant_failed": "Не удалось сохранить постоянное разрешение.",
        "grant_removed": "Постоянных разрешений удалено: {n}.",
        "grant_no_match": "Подходящих постоянных разрешений нет.",
        "grant_refused": "Так сохранить разрешение нельзя ({parts}). Ничего не сохранено.",
        "grant_too_broad": (
            "Слишком много или слишком длинные правила ({n}). Ничего не сохранено: "
            "назовите одну папку или одно действие."
        ),
        "rest_skipped": " Остальная часть запроса не выполнялась.",
        "busy_new": "Нельзя начать новую сессию во время выполнения задачи.",
        "internal": "Внутренняя ошибка сессии.",
        "voice_fallback": "Голосом подтвердить не удалось. Используйте кнопки.",
        "voice_only": "Это подтверждение даётся только голосом.",
        "voice_lost": "Микрофон или голосовая модель недоступны. Используйте кнопки.",
        "voice_retry": "Не расслышал. Скажите новый код.",
    },
    "en": {
        "thinking": "Thinking",
        "started": "Running",
        "ok": "Done",
        "error": "Failed",
        "denied": "Denied by policy",
        "no_key": "OPENAI_API_KEY is not set. Put it in your .env file or the environment.",
        "busy": "The previous task is still running.",
        "stale": "No such approval is pending, or it is stale.",
        "stale_q": "No such question is pending, or it is stale.",
        "stale_c": "No such rule offer is pending, or it is stale.",
        "grant_note": "standing permission",
        "grant_saved": "Standing permissions saved: {n}.",
        "grant_none": "No rule was saved.",
        "grant_failed": "Could not save the standing permission.",
        "grant_removed": "Standing permissions removed: {n}.",
        "grant_no_match": "No matching standing permissions.",
        "grant_refused": "This standing permission cannot be saved ({parts}). Nothing was saved.",
        "grant_too_broad": (
            "Too many or too long rules ({n}). Nothing was saved: name one folder or one action."
        ),
        "rest_skipped": " The rest of the request was not run.",
        "busy_new": "Cannot start a new session while a task is running.",
        "internal": "Internal session error.",
        "voice_fallback": "The spoken answer did not approve. Use the buttons.",
        "voice_only": "This approval can only be given by voice.",
        "voice_lost": "The microphone or the voice model is unavailable. Use the buttons.",
        "voice_retry": "Not understood. Say the new code.",
    },
}


class HandsFree(Protocol):
    """The voice controller as the session uses it: hands-free listening for one request."""

    def hands_free_ready(self) -> bool: ...

    def listen_for(self, kind: Literal["approval", "answer"], item_id: str) -> None: ...

    def stop_listening(self, item_id: str) -> None: ...


@dataclass
class _Pending:
    approval_id: str
    event: threading.Event = field(default_factory=threading.Event)
    approved: bool = False
    click_selected: bool = False
    reason: Reason = "user"


class OfferTracker:
    """Which approval requests may offer "always allow", and the exact rule for each.

    Fed by the run's trace events (pre-filter flag, untrusted content) and by the approval store
    (the validated action behind every request). The rule is built in Python from the action;
    the page never sends one. Offer only what would work now: nothing after a pre-filter flag
    or for a voice request, and only create-only tools after untrusted content.
    """

    def __init__(self, settings: Settings, grants: GrantStore | None) -> None:
        self._policy = PathPolicy.from_settings(settings)
        self._grants = grants
        self._offers: dict[str, GrantOffer] = {}
        self._flagged = False
        self._untrusted = False

    def reset(self) -> None:
        self._offers.clear()
        self._flagged = self._untrusted = False

    def on_trace(self, event: TraceEvent) -> None:
        if event.kind is not EventKind.POLICY_DECISION:
            return
        marks = event.payload.get("provenance")
        marks = marks if isinstance(marks, list) else []
        if event.payload.get("event") == "mark_risky" or "risky_request" in marks:
            self._flagged = True
        if "untrusted_content" in marks:
            self._untrusted = True

    def on_request(self, action: ActionRequest, request: ApprovalRequest) -> None:
        if self._grants is None or self._flagged or request.channel is not ApprovalChannel.TEXT:
            return
        if self._untrusted and not (
            action.tool in CREATE_ONLY_TOOLS and action.args.get("overwrite") is not True
        ):
            return
        offer = offer_for(action, self._policy)
        if offer is not None:
            self._offers[request.approval_id] = offer

    def offer(self, approval_id: str) -> GrantOffer | None:
        return self._offers.get(approval_id)

    def take(self, approval_id: str) -> GrantOffer | None:
        return self._offers.pop(approval_id, None)


@dataclass
class _Confirm:
    confirm_id: str
    event: threading.Event = field(default_factory=threading.Event)
    decision: Literal["save", "cancel", "timeout", "stopped", "closed"] = "timeout"


def _words(text: str) -> list[str]:
    """The words of a sentence, for "was this already said" whatever the punctuation."""
    return re.findall(r"\w+", text.casefold())


@dataclass
class _Question:
    question_id: str
    event: threading.Event = field(default_factory=threading.Event)
    text: str = ""
    reason: AnswerReason = "timeout"


class AgentSession:
    """Also the `UserChannel` of its runs: the agent's questions and messages go to the UI."""

    def __init__(
        self,
        settings: Settings,
        *,
        sink: Callable[[UiEvent], None],
        chat_factory: Callable[[str], BaseChatModel],
        mode: Literal["mock", "real"],
        base_dir: Path,
        web: WebHooks | None = None,
        kept: list[str] | None = None,
        use_cache: bool = True,
        approval_timeout_s: float = 120.0,
        question_timeout_s: float = 300.0,
        speech: SpeechOutput | None = None,
        grants_path: Path | None = None,
        grant_timeout_s: float = 120.0,
    ) -> None:
        self._settings = settings
        self._sink = sink
        self._chat_factory = chat_factory
        self._mode = mode
        self._base = Path(base_dir)
        self._web = web
        self._kept = kept if kept is not None else []
        self._use_cache = use_cache
        self._approval_timeout_s = approval_timeout_s
        self._question_timeout_s = question_timeout_s
        self._speech: SpeechOutput | None = None
        self._speech_requested = False
        self._speech_forbidden = False
        self._last_said = ""
        self._text = _PHRASES[settings.language]
        self._history = SessionStore(
            self._base / "sessions" / ("mock.json" if mode == "mock" else "current.json")
        )
        self._lock = threading.Lock()
        self._speech_lock = threading.RLock()  # serialize queue/stop across successive runs
        self._busy = False
        self._closed = False
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._pending: _Pending | None = None
        self._approvals: ApprovalStore | None = None  # the running goal's store
        self._question: _Question | None = None
        self._confirm: _Confirm | None = None
        self._grant_timeout_s = grant_timeout_s
        self._grants = (
            GrantStore(grants_path, PathPolicy.from_settings(settings))
            if grants_path is not None
            else None
        )
        self._offers = OfferTracker(settings, self._grants)
        self._hands_free: HandsFree | None = None
        self._listen_next = False  # the next question is answered by voice (takeover question)
        self._granted = False  # the last policy decision was a standing permission
        self._run_id = ""
        self._step = 0
        self.set_speech(speech)

    # -- public ---------------------------------------------------------------

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._busy

    @property
    def awaiting_answer(self) -> bool:
        with self._lock:
            return self._question is not None and not self._question.event.is_set()

    def set_speech(self, speech: SpeechOutput | None) -> None:
        """Use this speech engine (not closed by the session: its owner closes it)."""
        self._speech = speech
        if speech is not None:
            speech.on_change = lambda active: self._emit(Speaking(active=bool(active)))

    def set_hands_free(self, listener: HandsFree | None) -> None:
        """The voice controller that listens by itself during desktop control (not owned)."""
        self._hands_free = listener

    def listen_next(self) -> None:
        """The next `ask` of this worker thread opens the microphone once it has been spoken."""
        self._listen_next = True

    def listen_failed(self, kind: str, item_id: str) -> None:
        """Hands-free listening cannot work: an approval falls back to its buttons at once."""
        if kind == "approval":
            self._voice_lost(item_id)
        else:
            self._emit(UiError(message=self._text["voice_lost"]))

    def answer_listened(self, question_id: str, text: str, confidence: float | None) -> bool:
        """A hands-free answer to the takeover question. False: not taken, go on listening.

        A poorly recognized text (an echo, noise) may only stop, never continue.
        """
        sure = isinstance(confidence, float) and VOICE_MIN_CONFIDENCE <= confidence <= 1
        if not sure and takeover_answer(text) != "stop":
            return False
        return self._resolve_question(question_id, text, "answered")

    def answer_question(self, text: str) -> bool:
        """The answer to the current question (the voice controller). False if none waits."""
        return self._resolve_question(None, text, "answered")

    def start(self) -> None:
        self._emit(Ready(version=__version__, mode=self._mode, language=self._settings.language))

    def handle(self, command: UiCommand) -> None:
        """Never blocks and never raises on user input."""
        try:
            if isinstance(command, SubmitGoal):
                self._submit(command.text)
            elif isinstance(command, Approve):
                self._answer(command.approval_id, True)
            elif isinstance(command, SelectCaptureBundle):
                self._select_capture_bundle(command.approval_id)
            elif isinstance(command, SelectClickOnly):
                self._select_click_only(command.approval_id)
            elif isinstance(command, ApproveAlways):
                self._approve_always(command.approval_id)
            elif isinstance(command, GrantSave | GrantCancel):
                save = isinstance(command, GrantSave)
                if not self._resolve_confirm(command.confirm_id, "save" if save else "cancel"):
                    self._error("stale_c")
            elif isinstance(command, Deny):
                self._answer(command.approval_id, False)
            elif isinstance(command, AnswerQuestion):
                if not self._resolve_question(command.question_id, command.text, "answered"):
                    self._error("stale_q")
            elif isinstance(command, Stop):
                self._stop()
            elif isinstance(command, StopSpeech):
                self._stop_speech()
            elif isinstance(command, NewSession):
                self._new_session()
        except Exception:
            log.warning("command failed")
            self._error("internal")

    def answer_voice(self, approval_id: str, transcript: str, confidence: float | None) -> None:
        """Relay a spoken answer to the approval store, which alone decides.

        Called by the voice controller (never by the page). Only an APPROVED result approves and
        only a refusal denies; anything else keeps the request open for the text buttons. A
        missing or invalid confidence counts as 0.0, which the store always sends to text.
        """
        with self._lock:
            pending, store = self._pending, self._approvals
            known = pending is not None and pending.approval_id == approval_id
        if not known or store is None:
            self._error("stale")
            return
        shown = confidence if isinstance(confidence, float) and math.isfinite(confidence) else 0.0
        try:
            result = store.resolve_voice(approval_id, transcript, shown)
        except KeyError:
            self._error("stale")
            return
        if result is VoiceResult.RETRY:  # voice-only: the same request, a new code
            request = store.get(approval_id)
            self._emit(
                ApprovalRetry(
                    approval_id=approval_id,
                    expires_at=request.expires_at.isoformat(),
                    prompt=request.display_text[:200],
                    message=self._text["voice_retry"],
                )
            )
            return
        self._stop_listening(approval_id)
        if result is VoiceResult.APPROVED:
            self._resolve(approval_id, True, "user")
        elif result is VoiceResult.DENIED:
            self._resolve(approval_id, False, "user")
        else:
            expires = store.get(approval_id).expires_at
            self._emit(
                ApprovalFallback(
                    approval_id=approval_id,
                    expires_at=expires.isoformat(),
                    message=self._text["voice_fallback"],
                )
            )

    def close(self, timeout_s: float = 5.0) -> None:
        """Deny a pending approval ("closed"), stop the run and join the worker. Idempotent."""
        with self._lock:
            self._closed = True
            thread = self._thread
        self._cancel.set()
        self._resolve(None, False, "closed")
        self._resolve_question(None, "", "closed")
        self._resolve_confirm(None, "closed")
        self._stop_speech()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout_s)

    # -- commands ---------------------------------------------------------------

    def _submit(self, goal: str) -> None:
        with self._lock:
            if self._closed:
                return
            if self._busy:
                busy = True
            else:
                busy = False
                self._busy = True
                self._cancel = threading.Event()
                self._thread = threading.Thread(
                    target=self._work, args=(goal, self._cancel), name="deskpilot-run", daemon=True
                )
        if busy:
            self._error("busy")
            return
        with self._speech_lock:
            self._stop_speech()
            assert self._thread is not None
            self._thread.start()

    def _answer(self, approval_id: str, approved: bool) -> None:
        error = None
        with self._lock:
            pending, store = self._pending, self._approvals
            if pending is None or pending.event.is_set() or pending.approval_id != approval_id:
                error = "stale"
            elif approved and (
                self._voice_only(approval_id)
                or (
                    pending.click_selected
                    and store is not None
                    and store.get(approval_id).channel is ApprovalChannel.VOICE
                )
            ):
                error = "voice_only"
            else:
                pending.approved, pending.reason = approved, "user"
                pending.event.set()
        if error:
            self._error(error)

    def _stop(self) -> None:
        with self._lock:
            if not self._busy:
                return
            self._cancel.set()
        self._resolve(None, False, "stopped")
        self._resolve_question(None, "", "stopped")
        self._resolve_confirm(None, "stopped")
        self._stop_speech()

    def _new_session(self) -> None:
        if self._resolve_confirm(
            None, "stopped"
        ):  # a waiting rule offer is dropped with the dialog
            self._history.clear()
            self._emit(NewDialog())
            return
        if self.busy:
            self._error("busy_new")
            return
        self._history.clear()
        self._emit(NewDialog())

    def _resolve(self, approval_id: str | None, approved: bool, reason: Reason) -> bool:
        """Settle the pending approval; False if none is pending, settled already or id differs."""
        with self._lock:
            pending = self._pending
            if pending is None or pending.event.is_set():
                return False
            if approval_id is not None and approval_id != pending.approval_id:
                return False
            pending.approved = approved
            pending.reason = reason
            pending.event.set()
            return True

    def _select_capture_bundle(self, approval_id: str) -> None:
        with self._lock:
            pending, store = self._pending, self._approvals
            if (
                pending is None
                or pending.approval_id != approval_id
                or pending.event.is_set()
                or store is None
                or not store.select_capture_bundle(approval_id)
            ):
                selected = False
            else:
                selected = True
                pending.click_selected = True
                if store.get(approval_id).channel is ApprovalChannel.TEXT:
                    pending.approved, pending.reason = True, "user"
                    pending.event.set()
        if not selected:
            self._error("stale")
            return
        self._emit(CaptureBundleSelected(approval_id=approval_id))

    def _select_click_only(self, approval_id: str) -> None:
        with self._lock:
            pending, store = self._pending, self._approvals
            if (
                pending is None
                or pending.approval_id != approval_id
                or pending.event.is_set()
                or store is None
                or not store.select_click_only(approval_id)
            ):
                selected = False
            else:
                selected = True
                pending.click_selected = True
                if store.get(approval_id).channel is ApprovalChannel.TEXT:
                    pending.approved, pending.reason = True, "user"
                    pending.event.set()
        if not selected:
            self._error("stale")
            return
        self._emit(ClickOnlySelected(approval_id=approval_id))

    def _approve_always(self, approval_id: str) -> None:
        """Approve this exact action, then save the rule computed when it was requested."""
        if self._voice_only(approval_id):
            self._error("voice_only")
            return
        offer = self._offers.offer(approval_id)
        if offer is None or self._grants is None or not self._resolve(approval_id, True, "user"):
            self._error("stale")  # no offer: nothing is approved and nothing is saved
            return
        self._offers.take(approval_id)
        try:
            self._grants.add(offer, "button")
        except GrantError:
            self._error("grant_failed")

    def _resolve_confirm(self, confirm_id: str | None, decision: str) -> bool:
        with self._lock:
            confirm = self._confirm
            if confirm is None or confirm.event.is_set():
                return False
            if confirm_id is not None and confirm_id != confirm.confirm_id:
                return False
            confirm.decision = decision  # type: ignore[assignment]
            confirm.event.set()
            return True

    def _resolve_question(self, question_id: str | None, text: str, reason: AnswerReason) -> bool:
        """Settle the pending question; False if none is pending, settled already or id differs."""
        text = text.strip()
        if reason == "answered" and not text:
            return False
        with self._lock:
            question = self._question
            if question is None or question.event.is_set():
                return False
            if question_id is not None and question_id != question.question_id:
                return False
            question.text, question.reason = text[:ANSWER_MAX], reason
            question.event.set()
            return True

    # -- worker -----------------------------------------------------------------

    def _work(self, goal: str, cancel: threading.Event) -> None:
        outcome: RunOutcome | None = None
        try:
            next_goal = self._grant_phrases(goal, cancel)
            if next_goal:
                outcome = self._run(next_goal, cancel)
        except Exception:
            log.warning("session run failed")
            self._error("internal", ends_run=True)
        finally:
            with self._lock:
                self._busy = False
        if outcome is not None:
            self._emit(outcome)
            with self._speech_lock:
                with self._lock:
                    current = self._cancel is cancel and not self._closed
                if outcome.speech and current and not cancel.is_set():
                    self._speak(outcome.speech)

    def _run(self, goal: str, cancel: threading.Event) -> RunOutcome | None:
        base, settings = self._base, self._settings
        cache: RecipeCache | None = None
        if self._use_cache and settings.cache.enabled:
            cache = RecipeCache(
                base / "cache" / "recipes.json",
                ttl_s=settings.cache.ttl_days * 86400.0,
                max_entries=settings.cache.max_entries,
            )
        missing_key: list[bool] = []

        def factory(model_id: str) -> BaseChatModel:
            try:
                return self._chat_factory(model_id)
            except ModelConfigError:
                missing_key.append(True)
                raise

        self._step = 0
        kept_before = len(self._kept)
        deps = build_deps(
            settings,
            goal,
            chat_factory=factory,
            mode=self._mode,
            trace_path=base / "traces" / f"{datetime.now(UTC).date().isoformat()}.jsonl",
            cache=cache,
            approver=self._approve,
            user=self,
            grants=self._grants,
            voice_ready=self._voice_ready,
            history="" if self._web is not None else self._history.history_text(),
            web=self._web,
            trace_listener=self._on_trace,
            cancel=cancel,
        )
        self._approvals = deps.approvals
        self._offers.reset()
        deps.approvals.on_request = self._offers.on_request
        self._run_id = deps.run_id
        self._last_said = ""
        self._speech_forbidden = bool(
            re.search(
                r"(?i)(?:\bне\s+(?:говори|озвучивай|озвучь|произноси|читай|прочитай)\b|"
                r"\bне\s+отвечай\s+(?:вслух|голосом)\b|\bтолько\s+текстом\b|"
                r"\bбез\s+озвучки\b|\b(?:don't|do not)\s+(?:speak|say|read)\b)",
                goal,
            )
        )
        self._speech_requested = not self._speech_forbidden and bool(
            re.search(
                r"(?i)\b(?:say|speak|aloud|скажи|озвучь|озвучить|произнеси|расскажи|вслух|голосом)\b",
                goal,
            )
        )
        self._emit(RunStarted(run_id=deps.run_id, goal=goal))
        result = run_goal(goal, deps)
        if self._web is None and not missing_key and result.stop_reason != PREFILTER_REFUSED:
            self._history.append(result, goal, browser_open=self._settings.browser == "profile")
        if missing_key:
            self._error("no_key", ends_run=True)
        return self._outcome(result, tuple(self._kept[kept_before:]))

    def _outcome(self, result: RunResult, kept: tuple[str, ...]) -> RunOutcome:
        report = getattr(result, "report", None)
        if not (isinstance(report, str) and report):
            report = report_for(result, self._settings.language)
        speech = str(getattr(result, "speech", "") or "")[:TEXT_MAX]
        if self._speech_forbidden:
            speech = ""
        if not self._speech_requested and " ".join(_words(speech)) in {
            "done",
            "готово",
            "сделано",
            "completed",
        }:
            speech = ""
        return RunOutcome(
            run_id=result.run_id,
            outcome=result.outcome.value,
            stop_reason=result.stop_reason,
            report=report[:TEXT_MAX],
            speech="" if self._last_said and _words(speech) == _words(self._last_said) else speech,
            steps=len(result.steps),
            kept_urls=kept,
        )

    # -- progress ---------------------------------------------------------------

    def _on_trace(self, event: TraceEvent) -> None:
        self._offers.on_trace(event)
        kind = event.kind
        if (
            kind is EventKind.POLICY_DECISION
            and event.payload.get("reason") == "standing_permission"
        ):
            self._granted = True
        tool = ""
        if kind is EventKind.MODEL_CALL:
            status = "thinking"
        elif kind is EventKind.TOOL_CALL:
            self._step += 1
            status, tool = "started", str(event.payload.get("tool", ""))
        elif kind is EventKind.TOOL_RESULT:
            status = "ok" if event.payload.get("ok") is True else "error"
            tool = str(event.payload.get("tool", ""))
        elif kind is EventKind.POLICY_DECISION and event.payload.get("verdict") == "deny":
            status, tool = "denied", str(event.payload.get("tool", ""))
        else:
            return
        text = self._text[status]
        if self._granted and status in ("started", "ok", "error"):
            text += f" ({self._text['grant_note']})"
            self._granted = status == "started"  # the note covers the call and its result
        self._emit(
            Progress(
                run_id=event.run_id,
                step=self._step,
                tool=tool[:100],
                status=status,  # type: ignore[arg-type]
                text=text,
            )
        )

    # -- approvals --------------------------------------------------------------

    def _approve(self, request: ApprovalRequest) -> bool:
        """Runs in the worker thread: ask the UI and block until it answers or time runs out."""
        pending = _Pending(request.approval_id)
        self._stop_speech()
        with self._lock:
            refused: Reason | None = "closed" if self._closed else None
            if refused is None and self._cancel.is_set():
                refused = "stopped"
            if refused is None:
                self._pending = pending
        if refused is not None:
            self._emit(
                ApprovalDone(approval_id=request.approval_id, approved=False, reason=refused)
            )
            return False
        voice = request.channel is ApprovalChannel.VOICE
        offer = self._offers.offer(request.approval_id)
        offer_text = offer.describe(self._settings.language) if offer else ""
        if len(offer_text) > GRANT_TEXT_MAX:
            offer_text = ""  # a rule that cannot be shown in full gets no button
        self._emit(
            ApprovalAsk(
                approval_id=request.approval_id,
                run_id=request.run_id,
                tool=request.tool[:100],
                summary=(request.summary if voice else request.display_text)[:TEXT_MAX],
                expires_at=request.expires_at.isoformat(),
                channel="voice" if voice else "text",
                prompt=request.display_text[:200] if voice else "",
                grant_offer=offer_text,
                voice_only=request.voice_only,
                click_only_offer=request.click_only_offer,
            )
        )
        if request.voice_only and not self._listen("approval", request.approval_id, pending.event):
            self._voice_lost(request.approval_id)
        self._wait(pending, request)
        with self._lock:
            if not pending.event.is_set():
                pending.approved, pending.reason = False, "timeout"
                pending.event.set()
            self._pending = None
        self._stop_listening(request.approval_id)
        approved = pending.approved and pending.reason == "user"
        if approved and self._voice_only(request.approval_id, unspoken=True):
            approved = False  # a voice-only request is approved by the spoken code alone
        self._emit(
            ApprovalDone(approval_id=pending.approval_id, approved=approved, reason=pending.reason)
        )
        return approved

    def _voice_only(self, approval_id: str, *, unspoken: bool = False) -> bool:
        """The store still holds this request as voice-only (`unspoken`: and not yet approved)."""
        store = self._approvals
        if store is None:
            return False
        try:
            if not store.get(approval_id).voice_only:
                return False
            return not unspoken or store.status(approval_id) is not ApprovalStatus.APPROVED
        except KeyError:
            return False

    def _voice_ready(self) -> bool:
        listener = self._hands_free
        try:
            return listener is not None and listener.hands_free_ready() is True
        except Exception:
            return False

    def _listen(
        self, kind: Literal["approval", "answer"], item_id: str, done: threading.Event
    ) -> bool:
        """After DeskPilot has stopped speaking, let the controller open the microphone."""
        listener = self._hands_free
        if listener is None or not self._voice_ready():
            return False
        speech = self._speech
        if speech is not None:
            done.wait(SPEECH_GRACE_S)
            end = time.monotonic() + SPEECH_WAIT_S
            while speech.speaking and not done.is_set() and time.monotonic() < end:
                done.wait(0.1)
        if done.is_set():
            return True  # settled while waiting: nothing to listen to
        try:
            listener.listen_for(kind, item_id)
        except Exception:
            log.warning("hands-free listening failed to start")
            return False
        return True

    def _stop_listening(self, item_id: str) -> None:
        listener = self._hands_free
        if listener is None:
            return
        try:
            listener.stop_listening(item_id)
        except Exception:
            log.warning("hands-free listening failed to stop")

    def _voice_lost(self, approval_id: str) -> None:
        """The microphone cannot be used: show the buttons for the pending request."""
        with self._lock:
            pending, store = self._pending, self._approvals
            known = pending is not None and pending.approval_id == approval_id
        if not known or store is None:
            return
        try:
            changed = store.fall_back_to_text(approval_id)
        except KeyError:
            return
        if changed:
            self._stop_listening(approval_id)
            expires = store.get(approval_id).expires_at
            self._emit(
                ApprovalFallback(
                    approval_id=approval_id,
                    expires_at=expires.isoformat(),
                    message=self._text["voice_lost"],
                )
            )

    def _wait(self, pending: _Pending, request: ApprovalRequest) -> None:
        """Block until answered or expired. A voice fallback moves the expiry: re-read it."""
        store = self._approvals
        give_up = time.monotonic() + self._approval_timeout_s
        while not pending.event.is_set():
            expires = request.expires_at
            if store is not None:
                with contextlib.suppress(KeyError):
                    expires = store.get(request.approval_id).expires_at
            left = min(give_up - time.monotonic(), (expires - datetime.now(UTC)).total_seconds())
            if left <= 0:
                return
            pending.event.wait(min(left, 0.25))

    # -- standing-permission phrases ---------------------------------------------

    def _grant_phrases(self, goal: str, cancel: threading.Event) -> str | None:
        """Handle "stop asking me ..." / "ask me again ..." before any model run.

        Returns the goal to run next: the same goal when the text is no such statement (or the
        pre-filter refuses it), the remainder after one, or None. Only the user's own text
        is analysed; offers are saved only after the confirm card is saved by a trusted click.
        """
        # "Without asking" wordings are often flagged by the pre-filter. A flag does not hide the
        # card: the rule is built by code and needs a click, and the remainder is filtered again.
        store = self._grants
        if store is None or evaluate(goal).verdict == "refuse":
            return goal
        revoke = analyze_revoke_phrase(goal, self._settings)
        analysis = revoke if revoke is not None else analyze_grant_phrase(goal, self._settings)
        if analysis is None:
            return goal
        run_id = secrets.token_hex(16)
        self._emit(RunStarted(run_id=run_id, goal=goal[:GOAL_MAX]))
        text, ok, proceed, reason = "", False, True, "grant_phrase"
        if analysis.offers and revoke is not None:
            removed = sum(store.revoke(o) for o in analysis.offers)
            text = self._text["grant_removed" if removed else "grant_no_match"].format(n=removed)
            ok = bool(removed)
        elif analysis.offers:
            text, ok, proceed, reason = self._confirm_offers(run_id, analysis, store, cancel)
            if not proceed and analysis.remainder:
                text += self._text["rest_skipped"]
        else:
            parts = ", ".join(r[:60] for r in analysis.refused[:5])
            text = self._text["grant_refused"].format(parts=parts)
        self._emit(
            RunOutcome(
                run_id=run_id,
                outcome="completed" if ok else "partial",
                stop_reason=reason,
                report=text[:TEXT_MAX],
                steps=0,
            )
        )
        if proceed and not cancel.is_set() and not self._closed:
            return analysis.remainder or None
        return None

    def _confirm_offers(
        self, run_id: str, analysis: PhraseAnalysis, store: GrantStore, cancel: threading.Event
    ) -> tuple[str, bool, bool, str]:
        """Ask once. Returns (text, saved something, the remainder may run, stop reason).

        What is saved is exactly what the card showed, in full: more rules than the store holds,
        or one rule text that does not fit the card, saves nothing and asks for a narrower phrase.
        """
        language = self._settings.language
        rules = tuple(o.describe(language) for o in analysis.offers)
        if len(rules) > GRANT_ITEMS_MAX or any(len(r) > GRANT_TEXT_MAX for r in rules):
            text = self._text["grant_too_broad"].format(n=len(rules))
            return text, False, False, "grant_too_broad"
        confirm = _Confirm(secrets.token_urlsafe(9))
        with self._lock:
            refused = self._closed or cancel.is_set()
            if not refused:
                self._confirm = confirm
        if refused:
            return self._text["grant_none"], False, False, "stopped_by_user"
        expires = datetime.now(UTC) + timedelta(seconds=self._grant_timeout_s)
        self._emit(
            GrantConfirm(
                confirm_id=confirm.confirm_id,
                run_id=run_id,
                rules=rules,
                refused=tuple(r[:120] for r in analysis.refused[:12]),
                has_remainder=analysis.has_remainder,
                expires_at=expires.isoformat(),
            )
        )
        confirm.event.wait(max(0.0, self._grant_timeout_s))
        with self._lock:
            if not confirm.event.is_set():
                confirm.decision = "timeout"
                confirm.event.set()
            self._confirm = None
        saved = failed = 0
        if confirm.decision == "save":
            for offer in analysis.offers:
                try:
                    store.add(offer, "phrase")
                    saved += 1
                except GrantError:
                    failed += 1
        reason = {"save": "saved", "cancel": "cancelled"}.get(confirm.decision, confirm.decision)
        self._emit(GrantDone(confirm_id=confirm.confirm_id, reason=reason, count=saved))  # type: ignore[arg-type]
        if failed:
            self._error("grant_failed")
        text = self._text["grant_saved"].format(n=saved) if saved else self._text["grant_none"]
        stop_reason = {
            "save": "grant_phrase",
            "cancel": "grant_phrase",
            "timeout": "grant_timeout",
        }.get(confirm.decision, "stopped_by_user")
        return text, saved > 0, confirm.decision in ("save", "cancel"), stop_reason

    # -- dialog (UserChannel) ---------------------------------------------------

    def ask(self, question: UserQuestion) -> UserAnswer:
        """Runs in the worker thread: show the question and block like `_approve` does."""
        asked = _Question(secrets.token_urlsafe(9))
        by_voice, self._listen_next = self._listen_next, False
        with self._lock:
            refused: AnswerReason | None = "closed" if self._closed else None
            if refused is None and self._cancel.is_set():
                refused = "stopped"
            if refused is None:
                self._question = asked
        if refused is not None:
            return UserAnswer(reason=refused)
        expires = datetime.now(UTC) + timedelta(seconds=self._question_timeout_s)
        self._emit(
            QuestionAsk(
                question_id=asked.question_id,
                run_id=self._run_id,
                question=question.question[:QUESTION_MAX],
                options=tuple(o[:OPTION_MAX] for o in question.options[:OPTIONS_MAX]),
                expires_at=expires.isoformat(),
            )
        )
        if not self._speech_forbidden:
            self._speak(question.question)
        if by_voice:
            self._listen("answer", asked.question_id, asked.event)  # failure: the buttons stay
        asked.event.wait(max(0.0, self._question_timeout_s))
        with self._lock:
            if not asked.event.is_set():
                asked.reason = "timeout"
                asked.event.set()
            self._question = None
        if by_voice:
            self._stop_listening(asked.question_id)
        self._stop_speech()
        self._emit(QuestionDone(question_id=asked.question_id, reason=asked.reason))
        return UserAnswer(reason=asked.reason, text=asked.text)

    def say(self, text: str) -> bool:
        return self.say_with_intent(text, "progress")

    def say_with_intent(self, text: str, intent: str) -> bool:
        self._emit(Say(run_id=self._run_id, text=text[:TEXT_MAX]))
        if (
            not self._speech_forbidden
            and intent in {"answer", "blocker"}
            and not self._last_said
            and self._speak(text)
        ):
            self._last_said = text
            return True
        return False

    # -- speech -----------------------------------------------------------------

    def _speak(self, text: str) -> bool:
        if self._speech is None:
            return False
        try:
            return self._speech.speak(text, self._settings.language) is not False
        except Exception:
            log.warning("speech failed")
            return False

    def _stop_speech(self) -> None:
        if self._speech is None:
            return
        try:
            self._speech.stop()
        except Exception:
            log.warning("speech failed")

    # -- output -----------------------------------------------------------------

    def _error(self, key: str, ends_run: bool = False) -> None:
        self._emit(UiError(message=self._text[key], ends_run=ends_run))

    def _emit(self, event: UiEvent) -> None:
        try:
            self._sink(event)
        except Exception:
            log.warning("event sink failed")
