"""Run dependencies: one object wiring settings, registry, gate, budgets, tiers, trace and cache."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from langchain_core.language_models.chat_models import BaseChatModel

from deskpilot.adapters import (
    ToolContext,
    ToolRegistry,
    register_browser_tools,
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
from deskpilot.adapters.search import SearchProvider
from deskpilot.adapters.system import bind_url_taint
from deskpilot.adapters.user import bind_user_channel
from deskpilot.agent.dialog import UserChannel, UserQuestion, WaitClock
from deskpilot.cache import RecipeCache
from deskpilot.command.parser import PowerShellParser
from deskpilot.model import ModelClient, ModelConfig
from deskpilot.policy import (
    ActionGate,
    ApprovalRequest,
    ApprovalStore,
    BudgetTracker,
    GrantStore,
    PathPolicy,
)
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


def make_pause(
    user: UserChannel | None, waits: WaitClock, language: str, stop: UserStop
) -> Callable[[], bool]:
    """Ask the person after a takeover. Only the exact "continue" answer continues.

    A timeout, "stop", any other text or a missing channel stops desktop input. "stopped" and
    "closed" (and the stop option) also set `stop`, so the run ends as stopped by the user.
    """
    question, go, halt = _PAUSE_TEXT["en" if language == "en" else "ru"]

    def pause() -> bool:
        if user is None:
            return False
        try:
            with waits.paused():  # waiting does not use up the wall-time budget
                answer = user.ask(UserQuestion(question=question, options=(go, halt)))
        except Exception:  # the channel is user-interface code; fail closed
            return False
        said = answer.text.strip().casefold()
        if answer.reason == "answered" and said == go.casefold():
            return True
        if answer.reason in ("stopped", "closed") or (
            answer.reason == "answered" and said == halt.casefold()
        ):
            stop.request()
        return False

    return pause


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
) -> RunDeps:
    """Build everything one run needs. `extra_tools` lets tests or later adapters add tools."""
    registry = ToolRegistry(settings.language)
    taint = WebTaint()
    taint.note_trusted_urls(goal_urls(goal))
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
        pause=make_pause(user, waits, settings.language, stop),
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
    )
    tiers = TierController(settings, budgets, trace=trace, start=initial_tier(goal))
    start_tier = tiers.tier.value
    pool = ModelPool(
        lambda model_id: ModelClient(chat_factory(model_id), ModelConfig(model_id=model_id))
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
        after_user=runtime.after_user,
        closers=[runtime.close],
        desktop=runtime,
    )
