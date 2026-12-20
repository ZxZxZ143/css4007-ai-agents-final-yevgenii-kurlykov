"""Run dependencies: one object wiring settings, registry, gate, budgets, tiers, trace and cache."""

from __future__ import annotations

import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal

from langchain_core.language_models.chat_models import BaseChatModel

from deskpilot.adapters import (
    ToolContext,
    ToolRegistry,
    register_browser_tools,
    register_calculator_tools,
    register_command_tools,
    register_desktop_tools,
    register_device_tools,
    register_file_tools,
    register_search_tools,
    register_sysinfo_tools,
    register_system_tools,
    register_user_tools,
    register_window_tools,
)
from deskpilot.adapters.browser import BrowserLayer, KeepOpenPolicy
from deskpilot.adapters.browser_actions import goal_urls
from deskpilot.adapters.browser_policy import WebTaint
from deskpilot.adapters.desktop_runtime import DesktopHooks, DesktopRuntime, UserStop
from deskpilot.adapters.launcher import is_trusted_launch
from deskpilot.adapters.search import SearchProvider
from deskpilot.adapters.system import bind_url_taint
from deskpilot.adapters.user import bind_user_channel
from deskpilot.agent.dialog import UserAnswer, UserChannel, UserQuestion, WaitClock
from deskpilot.cache import RecipeCache
from deskpilot.command.parser import PowerShellParser
from deskpilot.model import ModelClient, ModelConfig, UsageRates
from deskpilot.policy import (
    ActionGate,
    ApprovalRequest,
    ApprovalStore,
    BudgetTracker,
    GrantStore,
    PathPolicy,
)
from deskpilot.policy.types import ActionRequest
from deskpilot.settings import Settings
from deskpilot.tiers import ModelPool, TierController, initial_tier
from deskpilot.trace import TraceEvent, TraceRecorder

if TYPE_CHECKING:
    from deskpilot.desktop.screen import ImageStore

Approver = Callable[[ApprovalRequest], bool]


def deny_all(_request: ApprovalRequest) -> bool:
    return False


@dataclass(frozen=True)
class WebHooks:
    """Per-run replacements for the web adapters (fixture demo runs and tests)."""

    search_provider: SearchProvider | None = None
    browser_layer: BrowserLayer | None = None
    keep: KeepOpenPolicy | None = None
    opener: Callable[[str], None] | None = None


_PAUSE_TEXT: dict[str, tuple[str, str, str]] = {
    "ru": ("Вы взяли управление на себя. Продолжить?", "Продолжить", "Остановить"),
    "en": ("You took over the computer. Continue?", "Continue", "Stop"),
}


_GO_WORDS: Final = frozenset({"продолжить", "продолжай", "продолжаем", "да", "continue", "yes"})
_HALT_WORDS: Final = frozenset(
    {
        "остановить",
        "останови",
        "остановись",
        "остановитесь",
        "стоп",
        "хватит",
        "нет",
        "отмена",
        "отменить",
        "отмени",
        "stop",
        "no",
        "cancel",
    }
)
TAKEOVER_UNCLEAR_MAX: Final = 3  # unclear answers that are asked again (and listened to)


def takeover_answer(text: str) -> Literal["go", "stop", "unclear"]:
    """Read the answer to the takeover question. Only a lone "continue" word continues."""
    words = re.findall(r"[^\W_]+", text.casefold())
    if any(w in _HALT_WORDS for w in words):
        return "stop"
    return "go" if len(words) == 1 and words[0] in _GO_WORDS else "unclear"


def make_pause(
    user: UserChannel | None,
    waits: WaitClock,
    language: str,
    stop: UserStop,
    voice_ready: Callable[[], bool] | None = None,
) -> Callable[[], bool]:
    """Ask the person after a takeover. Only the exact "continue" answer continues.

    A timeout, "stop", unclear text or a missing channel stops desktop input. "stopped" and
    "closed" (and a stop word) also set `stop`, so the run ends as stopped by the user. Unclear
    text is asked again, up to `TAKEOVER_UNCLEAR_MAX` times, by voice while voice is ready (the
    mouse is what the person just used); after that the buttons and the timeout decide. This
    answer is a question's answer, never an approval.
    """
    question, go, halt = _PAUSE_TEXT["en" if language == "en" else "ru"]

    def ask_once(by_voice: bool) -> UserAnswer:
        listen = getattr(user, "listen_next", None)
        if by_voice and callable(listen):
            listen()  # the channel opens the microphone after it has spoken the question
        assert user is not None
        return user.ask(UserQuestion(question=question, options=(go, halt)))

    def pause() -> bool:
        if user is None:
            return False
        for attempt in range(TAKEOVER_UNCLEAR_MAX + 1):
            try:
                by_voice = (
                    attempt < TAKEOVER_UNCLEAR_MAX and voice_ready is not None and voice_ready()
                )
                with waits.paused():  # waiting does not use up the wall-time budget
                    answer = ask_once(by_voice)
            except Exception:  # the channel is user-interface code; fail closed
                return False
            if answer.reason in ("stopped", "closed"):
                stop.request()
                return False
            if answer.reason != "answered":
                return False
            heard = takeover_answer(answer.text)
            if heard == "go":
                return True
            if heard == "stop":
                stop.request()
                return False
        return False

    return pause


def hands_free_channel(
    voice_ready: Callable[[], bool] | None, runtime: DesktopRuntime
) -> Callable[[ActionRequest], bool] | None:
    """Approvals during desktop control are spoken (the mouse counts as a takeover) when voice is
    ready: for a desktop tool, or any tool once this run holds a per-program permission."""
    if voice_ready is None:
        return None

    def wanted(action: ActionRequest) -> bool:
        return voice_ready() and (action.tool.startswith("desktop.") or runtime.has_permission)

    return wanted


@dataclass
class RunDeps:
    settings: Settings
    mode: Literal["mock", "real"]
    registry: ToolRegistry
    path_policy: PathPolicy
    budgets: BudgetTracker
    approvals: ApprovalStore
    gate: ActionGate
    tiers: TierController
    pool: ModelPool
    trace: TraceRecorder
    ctx: ToolContext
    cache: RecipeCache | None
    approver: Approver
    start_tier: str
    trace_path: Path
    history: str = ""  # untrusted prior-session context for the model; never read by the gate
    cancel: threading.Event | None = None  # cooperative stop, checked before model calls and steps
    taint: WebTaint = field(default_factory=WebTaint)  # what this run has seen (egress rule)
    user: UserChannel | None = None  # asks questions and speaks; None: the user is unavailable
    waits: WaitClock = field(default_factory=lambda: WaitClock(time.monotonic))
    images: ImageStore | None = None  # window pictures of this run, in memory only
    before_user: Callable[[], None] | None = None
    after_user: Callable[[], None] | None = None  # the person has just answered a card
    closers: list[Callable[[], None]] = field(default_factory=list)  # run once when the run ends
    desktop: DesktopRuntime | None = None  # desktop control state of this run

    @property
    def desktop_stop(self) -> bool:
        """The person stopped (or closed) the run during a desktop hand-over."""
        return self.desktop is not None and self.desktop.user_stopped

    @property
    def run_id(self) -> str:
        return self.trace.run_id


def build_deps(
    settings: Settings,
    goal: str,
    *,
    chat_factory: Callable[[str], BaseChatModel],
    mode: Literal["mock", "real"] = "mock",
    trace_path: Path,
    cache: RecipeCache | None = None,
    approver: Approver = deny_all,
    extra_tools: Callable[[ToolRegistry], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    history: str = "",
    web: WebHooks | None = None,
    trace_listener: Callable[[TraceEvent], None] | None = None,
    cancel: threading.Event | None = None,
    user: UserChannel | None = None,
    grants: GrantStore | None = None,
    desktop: DesktopHooks | None = None,
    voice_ready: Callable[[], bool] | None = None,
) -> RunDeps:
    """Build everything one run needs. `extra_tools` lets tests or later adapters add tools."""
    registry = ToolRegistry(settings.language)
    taint = WebTaint()
    taint.note_trusted_urls(goal_urls(goal))
    register_calculator_tools(registry)
    register_system_tools(registry)
    bind_url_taint(registry, taint)
    register_file_tools(registry)
    register_sysinfo_tools(registry)
    register_device_tools(registry)
    register_window_tools(registry)
    waits = WaitClock(clock)  # the wall-time budget does not run while the user is asked
    stop = UserStop()
    runtime = DesktopRuntime(
        mode=mode,
        language=settings.language,
        hooks=desktop,
        pause=make_pause(user, waits, settings.language, stop, voice_ready),
        stop=stop,
        cancel=cancel,
    )
    register_desktop_tools(registry, runtime)
    register_user_tools(registry)
    bind_user_channel(registry, user)
    web = web or WebHooks()
    browser_args: dict[str, Any] = {
        "mock_layer": web.browser_layer,
        "keep": web.keep,
        "taint": taint,
        "settings": settings,
    }
    if web.opener is not None:
        browser_args["opener"] = web.opener
    register_browser_tools(registry, **browser_args)
    register_search_tools(
        registry, mock_provider=web.search_provider, real_provider=web.search_provider
    )
    path_policy = PathPolicy.from_settings(settings)
    register_command_tools(
        registry,
        path_policy=path_policy,
        parser=PowerShellParser(),
        sandbox_dir=settings.sandbox_dir,
        allowed_roots=settings.allowed_roots,
        real_mode=mode == "real",
    )
    if extra_tools is not None:
        extra_tools(registry)
    run_id = uuid.uuid4().hex
    trace = TraceRecorder(trace_path, run_id, listener=trace_listener)
    budgets = BudgetTracker(settings.budgets, clock=waits)
    approvals = ApprovalStore(language=settings.language)
    gate = ActionGate(
        settings,
        tool_risks=registry.tool_risks(),
        paths=path_policy,
        budgets=budgets,
        approvals=approvals,
        trace=trace,
        file_ops=registry.file_ops,
        grants=grants,
        app_session=runtime.covers,
        trusted_launch=lambda action: is_trusted_launch(registry, goal, mode, action.args["name"]),
        voice_only=hands_free_channel(voice_ready, runtime),
    )
    tiers = TierController(settings, budgets, trace=trace, start=initial_tier(goal))
    start_tier = tiers.tier.value
    pool = ModelPool(
        lambda model_id: ModelClient(
            chat_factory(model_id),
            ModelConfig(
                model_id=model_id,
                usage_rates=(
                    UsageRates.model_validate(settings.usage_rates[model_id].model_dump())
                    if model_id in settings.usage_rates
                    else None
                ),
            ),
        )
    )
    ctx = ToolContext(
        run_id=run_id,
        settings=settings,
        path_policy=path_policy,
        mode=mode,
        sandbox_dir=settings.sandbox_dir,
    )
    return RunDeps(
        settings=settings,
        mode=mode,
        registry=registry,
        path_policy=path_policy,
        budgets=budgets,
        approvals=approvals,
        gate=gate,
        tiers=tiers,
        pool=pool,
        trace=trace,
        ctx=ctx,
        cache=cache if settings.cache.enabled else None,
        approver=approver,
        start_tier=start_tier,
        trace_path=trace_path,
        history=history,
        cancel=cancel,
        taint=taint,
        user=user,
        waits=waits,
        images=runtime.images,
        before_user=runtime.before_user,
        after_user=runtime.after_user,
        closers=[runtime.close],
        desktop=runtime,
    )
