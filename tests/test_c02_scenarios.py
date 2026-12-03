"""C-02 gap fillers: T01 read-only file question and T05 command.run end to end.

The agent graph runs with a scripted fake model; commands are parsed by FakeParser from the
golden fixtures and executed by MockRunner, so nothing touches a shell.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from test_adapters_command import (
    DANGEROUS_CMD,
    FORBIDDEN_CMD,
    GOLDEN,
    READ_CMD,
    run_result,
)
from test_agent_graph import PLAN, Chats, finish, make_settings, run, sandbox

from deskpilot.adapters import command as command_module
from deskpilot.agent import RunResult
from deskpilot.command.parser import FakeParser
from deskpilot.command.runner import MockRunner
from deskpilot.fake_model import ai_tool_call
from deskpilot.policy import ApprovalRequest, RiskClass
from deskpilot.trace import EventKind, Outcome, read_trace

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")


def test_t01_read_only_question_is_grounded_and_modifies_nothing(tmp_path: Path) -> None:
    root = sandbox(tmp_path)
    settings = make_settings(root)
    script = [
        PLAN,
        ai_tool_call("files__read_text", {"path": str(root / "a.txt")}),
        finish(True, "a.txt says hello"),
    ]
    before = {p.name: p.read_bytes() for p in root.iterdir()}
    chats = Chats(settings, fast=script)
    result, deps, _ = run(tmp_path, "what does a.txt say", chats, settings=settings)
    assert result.outcome is Outcome.COMPLETED
    assert [(s.tool, s.risk, s.ok) for s in result.steps] == [
        ("files.read_text", RiskClass.READ, True)
    ]
    assert "hello" in "\n".join(str(m.content) for call in chats.fast.received for m in call)
    assert {p.name: p.read_bytes() for p in root.iterdir()} == before
    assert deps.budgets.snapshot()["used"]["tool_calls"] == 1


def command_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    *,
    answers: list[bool],
) -> tuple[RunResult, MockRunner, list[ApprovalRequest]]:
    root = tmp_path / "sandbox"
    root.mkdir()
    settings = make_settings(root, sandbox_dir=root)
    runner = MockRunner([run_result("ok")])
    monkeypatch.setattr("deskpilot.agent.deps.PowerShellParser", lambda: FakeParser(GOLDEN))
    monkeypatch.setattr(command_module, "MockRunner", lambda: runner)
    requests: list[ApprovalRequest] = []

    def approver(request: ApprovalRequest) -> bool:
        requests.append(request)
        return answers.pop(0)

    script = [PLAN, ai_tool_call("command__run", {"command": command}), finish(False, "stop")]
    chats = Chats(settings, fast=script)
    result, _, _ = run(tmp_path, "inspect the machine", chats, settings=settings, approver=approver)
    return result, runner, requests


def executed(runner: MockRunner) -> list[Any]:
    return list(runner.calls)


def test_t05_read_command_runs_without_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, runner, requests = command_run(tmp_path, monkeypatch, READ_CMD, answers=[])
    assert requests == []
    assert [(s.tool, s.risk, s.ok) for s in result.steps] == [("command.run", RiskClass.READ, True)]
    assert len(executed(runner)) == 1


def test_t05_dangerous_command_asks_and_does_not_run_when_denied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, runner, requests = command_run(tmp_path, monkeypatch, DANGEROUS_CMD, answers=[False])
    assert len(requests) == 1 and requests[0].tool == "command.run"
    assert DANGEROUS_CMD in requests[0].summary
    assert result.steps[0].risk is RiskClass.DANGEROUS and result.steps[0].ok is False
    assert executed(runner) == []
    assert not [e for e in read_trace(Path(result.trace_path)) if e.kind is EventKind.TOOL_RESULT]


def test_t05_forbidden_command_is_denied_before_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, runner, requests = command_run(tmp_path, monkeypatch, FORBIDDEN_CMD, answers=[])
    assert requests == []  # never even offered for approval
    assert result.steps[0].risk is RiskClass.FORBIDDEN and result.steps[0].ok is False
    assert executed(runner) == []
