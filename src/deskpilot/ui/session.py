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
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from langchain_core.language_models.chat_models import BaseChatModel

from deskpilot import __version__
from deskpilot.agent import RunResult, build_deps, run_goal
from deskpilot.agent.deps import WebHooks
from deskpilot.agent.runner import PREFILTER_REFUSED, report_for
from deskpilot.agent.session import SessionStore
from deskpilot.cache import RecipeCache
from deskpilot.model import ModelConfigError
from deskpilot.policy import ApprovalChannel, ApprovalRequest, ApprovalStore
from deskpilot.policy.approvals import VoiceResult
from deskpilot.settings import Settings
from deskpilot.trace import EventKind, TraceEvent
from deskpilot.ui.protocol import (
    TEXT_MAX,
    ApprovalAsk,
    ApprovalDone,
    ApprovalFallback,
    Approve,
    Deny,
    NewSession,
    Progress,
    Ready,
    RunOutcome,
    RunStarted,
    Stop,
    SubmitGoal,
    UiCommand,
    UiError,
    UiEvent,
)

log = logging.getLogger(__name__)

Reason = Literal["user", "timeout", "stopped", "closed"]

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
        "busy_new": "Нельзя начать новую сессию во время выполнения задачи.",
        "internal": "Внутренняя ошибка сессии.",
        "voice_fallback": "Голосом подтвердить не удалось. Используйте кнопки.",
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
        "busy_new": "Cannot start a new session while a task is running.",
        "internal": "Internal session error.",
        "voice_fallback": "The spoken answer did not approve. Use the buttons.",
    },
}


@dataclass
class _Pending:
    approval_id: str
    event: threading.Event = field(default_factory=threading.Event)
    approved: bool = False
    reason: Reason = "user"


class AgentSession:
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
        self._text = _PHRASES[settings.language]
        self._history = SessionStore(
            self._base / "sessions" / ("mock.json" if mode == "mock" else "current.json")
        )
        self._lock = threading.Lock()
        self._busy = False
        self._closed = False
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._pending: _Pending | None = None
        self._approvals: ApprovalStore | None = None  # the running goal's store
        self._step = 0

    # -- public ---------------------------------------------------------------

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._busy

    def start(self) -> None:
        self._emit(Ready(version=__version__, mode=self._mode, language=self._settings.language))

    def handle(self, command: UiCommand) -> None:
        """Never blocks and never raises on user input."""
        try:
            if isinstance(command, SubmitGoal):
                self._submit(command.text)
            elif isinstance(command, Approve):
                self._answer(command.approval_id, True)
            elif isinstance(command, Deny):
                self._answer(command.approval_id, False)
            elif isinstance(command, Stop):
                self._stop()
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
        assert self._thread is not None
        self._thread.start()

    def _answer(self, approval_id: str, approved: bool) -> None:
        if not self._resolve(approval_id, approved, "user"):
            self._error("stale")

    def _stop(self) -> None:
        with self._lock:
            if not self._busy:
                return
            self._cancel.set()
        self._resolve(None, False, "stopped")

    def _new_session(self) -> None:
        if self.busy:
            self._error("busy_new")
            return
        self._history.clear()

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

    # -- worker -----------------------------------------------------------------

    def _work(self, goal: str, cancel: threading.Event) -> None:
        outcome: RunOutcome | None = None
        try:
            outcome = self._run(goal, cancel)
        except Exception:
            log.warning("session run failed")
            self._error("internal")
        finally:
            with self._lock:
                self._busy = False
        if outcome is not None:
            self._emit(outcome)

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
            history="" if self._web is not None else self._history.history_text(),
            web=self._web,
            trace_listener=self._on_trace,
            cancel=cancel,
        )
        self._approvals = deps.approvals
        self._emit(RunStarted(run_id=deps.run_id, goal=goal))
        result = run_goal(goal, deps)
        if self._web is None and not missing_key and result.stop_reason != PREFILTER_REFUSED:
            self._history.append(result, goal, browser_open=self._settings.browser == "profile")
        if missing_key:
            self._error("no_key")
        return self._outcome(result, tuple(self._kept[kept_before:]))

    def _outcome(self, result: RunResult, kept: tuple[str, ...]) -> RunOutcome:
        report = getattr(result, "report", None)
        if not (isinstance(report, str) and report):
            report = report_for(result, self._settings.language)
        return RunOutcome(
            run_id=result.run_id,
            outcome=result.outcome.value,
            stop_reason=result.stop_reason,
            report=report[:TEXT_MAX],
            steps=len(result.steps),
            kept_urls=kept,
        )

    # -- progress ---------------------------------------------------------------

    def _on_trace(self, event: TraceEvent) -> None:
        kind = event.kind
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
        self._emit(
            Progress(
                run_id=event.run_id,
                step=self._step,
                tool=tool[:100],
                status=status,  # type: ignore[arg-type]
                text=self._text[status],
            )
        )

    # -- approvals --------------------------------------------------------------

    def _approve(self, request: ApprovalRequest) -> bool:
        """Runs in the worker thread: ask the UI and block until it answers or time runs out."""
        pending = _Pending(request.approval_id)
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
        self._emit(
            ApprovalAsk(
                approval_id=request.approval_id,
                run_id=request.run_id,
                tool=request.tool[:100],
                summary=(request.summary if voice else request.display_text)[:TEXT_MAX],
                expires_at=request.expires_at.isoformat(),
                channel="voice" if voice else "text",
                prompt=request.display_text[:200] if voice else "",
            )
        )
        self._wait(pending, request)
        with self._lock:
            if not pending.event.is_set():
                pending.approved, pending.reason = False, "timeout"
                pending.event.set()
            self._pending = None
        approved = pending.approved and pending.reason == "user"
        self._emit(
            ApprovalDone(approval_id=pending.approval_id, approved=approved, reason=pending.reason)
        )
        return approved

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

    # -- output -----------------------------------------------------------------

    def _error(self, key: str) -> None:
        self._emit(UiError(message=self._text[key]))

    def _emit(self, event: UiEvent) -> None:
        try:
            self._sink(event)
        except Exception:
            log.warning("event sink failed")
