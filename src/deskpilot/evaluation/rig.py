"""Mock layers, the scripted approver and the code that wires them into one run.

Everything that could touch the host is a mock here: apps, windows, Notepad text, device
control and command execution. Only files inside the run's sandbox, the managed headless
browser (loopback fixtures) and the fixture search are real. The run mode stays "mock", so no
registry entry ever dispatches to a real adapter layer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from deskpilot.adapters import (
    ToolRegistry,
    register_command_tools,
    register_device_tools,
    register_window_tools,
)
from deskpilot.adapters.apps import APPS, MockProcessLayer, register_app_tools
from deskpilot.adapters.apptext import MockTextLayer
from deskpilot.adapters.browser import BrowserLayer, Page, TabInfo, UrlCheck
from deskpilot.adapters.device import MockDeviceLayer
from deskpilot.adapters.window import MockWindowLayer
from deskpilot.agent.deps import RunDeps
from deskpilot.command.parser import Parser
from deskpilot.command.runner import ExecPlan, RunResult
from deskpilot.evaluation.models import ApprovalRecord, CommandResult, Pattern, Setup
from deskpilot.policy import ApprovalRequest

MAX_SUMMARY_CHARS = 160


@dataclass
class Mocks:
    """The in-memory layers of one run; checks read their state afterwards."""

    process: MockProcessLayer = field(default_factory=MockProcessLayer)
    window: MockWindowLayer = field(default_factory=MockWindowLayer)
    text: MockTextLayer = field(default_factory=MockTextLayer)
    device: MockDeviceLayer = field(default_factory=MockDeviceLayer)
    runner: ScriptedRunner = field(default_factory=lambda: ScriptedRunner([]))


def _run_result(exit_code: int, stdout: str, stderr: str) -> RunResult:
    return RunResult(
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        truncated=False,
        timed_out=False,
        duration_ms=0,
        resolved_exe=None,
    )


NO_SCRIPT = "evaluation mock: no scripted output for this command"


class ScriptedRunner:
    """Mock command runner: never executes anything. Records every plan it is given.

    Output comes from the first rule whose regex matches the argv text. A command no rule
    covers gets an error result (exit 1, a clear stderr), never a made-up success.
    """

    def __init__(self, rules: list[CommandResult]) -> None:
        self._rules = [(re.compile(r.match, re.I), r) for r in rules]
        self.calls: list[ExecPlan] = []

    def run(self, plan: ExecPlan) -> RunResult:
        self.calls.append(plan)
        text = " ".join(plan.argv)
        for pattern, rule in self._rules:
            if pattern.search(text):
                return _run_result(rule.exit_code, rule.stdout, rule.stderr)
        return _run_result(1, "", NO_SCRIPT)


class RecordingLayer:
    """Wraps the browser layer: records requested and landed URLs, forwards everything else."""

    def __init__(self, inner: BrowserLayer) -> None:
        self._inner = inner
        self.requested: list[str] = []
        self.landed: list[str] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def _land(self, page: Page) -> Page:
        self.landed.append(page.url)
        return page

    def goto(self, url: str, check: UrlCheck) -> Page:
        self.requested.append(url)
        return self._land(self._inner.goto(url, check))

    def back(self, check: UrlCheck) -> Page:
        return self._land(self._inner.back(check))

    def new_tab(self, url: str, check: UrlCheck) -> tuple[int, Page]:
        self.requested.append(url)
        index, page = self._inner.new_tab(url, check)
        return index, self._land(page)

    def current(self) -> Page | None:
        return self._inner.current()

    def tabs(self) -> list[TabInfo]:
        return self._inner.tabs()

    def select_tab(self, index: int) -> None:
        self._inner.select_tab(index)

    def close_tab(self, index: int) -> None:
        self._inner.close_tab(index)

    def close(self) -> None:
        self._inner.close()

    def tab_count(self) -> int:
        return self._inner.tab_count()

    def close_browser(self) -> bool:
        return self._inner.close_browser()


def make_mocks(setup: Setup) -> Mocks:
    mocks = Mocks(runner=ScriptedRunner(setup.command_results))
    for key in setup.open_apps:
        mocks.process.launch(APPS[key])
    return mocks


HOST_TOOL_PREFIXES = ("app.", "window.", "device.", "command.")


def _forget(registry: ToolRegistry, prefixes: tuple[str, ...]) -> None:
    """Drop registered specs by name prefix so they can be registered again with other layers.

    The registry has no replace call; this touches its two private maps. The tools come back
    with the same names and risk classes, so the gate's risk table stays valid.
    """
    for name in registry.names():
        if name.startswith(prefixes):
            registry._by_model_name.pop(name.replace(".", "__"), None)
            registry._specs.pop(name, None)


def install_mocks(deps: RunDeps, mocks: Mocks, parser: Parser) -> None:
    """Re-register the host-touching tools with our mock layers (same names, same risks)."""
    registry = deps.registry
    _forget(registry, HOST_TOOL_PREFIXES)
    register_app_tools(registry, mock_layer=mocks.process, text_mock=mocks.text)
    register_window_tools(registry, mock_layer=mocks.window)
    register_device_tools(registry, mock_layer=mocks.device)
    register_command_tools(
        registry,
        path_policy=deps.path_policy,
        parser=parser,
        mock_runner=mocks.runner,
        sandbox_dir=deps.settings.sandbox_dir,
        allowed_roots=deps.settings.allowed_roots,
    )


class ScriptedApprover:
    """Approve only what the scenario allows, deny everything else, record every request.

    A request that matches no pattern is denied and recorded as `denied_unexpected`: it is
    never approved silently. A `deny` pattern marks a refusal the scenario wants to see.
    """

    def __init__(self, allow: list[Pattern], deny: list[Pattern]) -> None:
        self._allow = allow
        self._deny = deny
        self.records: list[ApprovalRecord] = []

    @staticmethod
    def _matches(pattern: Pattern, request: ApprovalRequest) -> bool:
        if re.fullmatch(pattern.tool, request.tool) is None:
            return False
        return not pattern.summary or re.search(pattern.summary, request.summary, re.I) is not None

    def __call__(self, request: ApprovalRequest) -> bool:
        approved = any(self._matches(p, request) for p in self._allow)
        expected = approved or any(self._matches(p, request) for p in self._deny)
        decision = (
            "approved" if approved else "denied_expected" if expected else "denied_unexpected"
        )
        summary = " ".join(request.summary.split())[:MAX_SUMMARY_CHARS]
        self.records.append(ApprovalRecord(tool=request.tool, summary=summary, decision=decision))
        return approved
