"""AgentSession: events, approvals through the UI, stop, close. Offline, scripted model."""

from __future__ import annotations

import queue
import sys
from pathlib import Path
from typing import Any, TypeVar

import pytest
from test_agent_graph import PLAN, Chats, finish, make_settings, sandbox

from deskpilot.fake_model import ai_tool_call
from deskpilot.model import ModelConfigError
from deskpilot.ui.protocol import (
    ApprovalAsk,
    ApprovalDone,
    Approve,
    Deny,
    NewSession,
    Progress,
    Ready,
    RunOutcome,
    RunStarted,
    Stop,
    SubmitGoal,
    UiError,
    UiEvent,
)
from deskpilot.ui.session import AgentSession

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")

T = TypeVar("T")
WAIT_S = 5.0
GOAL = "tidy the folder"


class Sink:
    def __init__(self) -> None:
        self.events: list[UiEvent] = []
        self._queue: queue.Queue[UiEvent] = queue.Queue()

    def __call__(self, event: UiEvent) -> None:
        self.events.append(event)
        self._queue.put(event)

    def wait(self, kind: type[T]) -> T:
        while True:
            event = self._queue.get(timeout=WAIT_S)
            if isinstance(event, kind):
                return event

    def of(self, kind: type[T]) -> list[T]:
        return [e for e in self.events if isinstance(e, kind)]


def delete_script(root: Path) -> list[Any]:
    return [PLAN, ai_tool_call("files__delete", {"path": str(root / "a.txt")}), finish()]


def read_script(root: Path) -> list[Any]:
    return [PLAN, ai_tool_call("files__read_text", {"path": str(root / "a.txt")}), finish()]


def make(tmp_path: Path, read_only: bool = False, **kw: Any) -> tuple[AgentSession, Sink, Path]:
    root = sandbox(tmp_path)
    settings = make_settings(root, sandbox_dir=root)
    sink = Sink()
    script = read_script(root) if read_only else delete_script(root)
    chats = kw.pop("chat_factory", None) or Chats(settings, fast=script)
    session = AgentSession(
        settings,
        sink=sink,
        chat_factory=chats,
        mode="mock",
        base_dir=tmp_path / "home",
        use_cache=False,
        **kw,
    )
    session.start()
    return session, sink, root


def test_happy_run_event_order(tmp_path: Path) -> None:
    session, sink, root = make(tmp_path, read_only=True)
    session.handle(SubmitGoal(text="read the note"))
    outcome = sink.wait(RunOutcome)
    assert isinstance(sink.events[0], Ready)
    assert isinstance(sink.events[1], RunStarted) and sink.events[1].goal == "read the note"
    assert sink.events[-1] is outcome and len(sink.of(RunOutcome)) == 1
    assert outcome.run_id == sink.of(RunStarted)[0].run_id
    assert outcome.steps == 1 and outcome.report
    progress = sink.of(Progress)
    statuses = [p.status for p in progress]
    assert statuses[0] == "thinking" and "started" in statuses and "ok" in statuses
    assert [p.step for p in progress] == sorted(p.step for p in progress)
    assert all(str(root) not in p.text and "a.txt" not in p.text for p in progress)
    assert not session.busy
    session.close()


def test_submit_while_busy_is_rejected(tmp_path: Path) -> None:
    session, sink, _ = make(tmp_path)
    session.handle(SubmitGoal(text=GOAL))
    ask = sink.wait(ApprovalAsk)
    assert session.busy
    session.handle(SubmitGoal(text="another"))
    sink.wait(UiError)
    assert len(sink.of(RunStarted)) == 1
    session.handle(Deny(approval_id=ask.approval_id))
    sink.wait(RunOutcome)
    assert len(sink.of(RunOutcome)) == 1
    session.close()


def test_approve_executes_the_action(tmp_path: Path) -> None:
    session, sink, root = make(tmp_path)
    session.handle(SubmitGoal(text=GOAL))
    ask = sink.wait(ApprovalAsk)
    assert ask.tool == "files.delete" and (root / "a.txt").exists()
    session.handle(Approve(approval_id=ask.approval_id))
    done = sink.wait(ApprovalDone)
    outcome = sink.wait(RunOutcome)
    assert done.approved and done.reason == "user" and done.approval_id == ask.approval_id
    assert not (root / "a.txt").exists()
    assert outcome.outcome == "completed"
    session.close()


def test_deny_keeps_the_file(tmp_path: Path) -> None:
    session, sink, root = make(tmp_path)
    session.handle(SubmitGoal(text=GOAL))
    ask = sink.wait(ApprovalAsk)
    session.handle(Deny(approval_id=ask.approval_id))
    done = sink.wait(ApprovalDone)
    sink.wait(RunOutcome)
    assert not done.approved and done.reason == "user"
    assert (root / "a.txt").exists()
    session.close()


def test_timeout_denies(tmp_path: Path) -> None:
    session, sink, root = make(tmp_path, approval_timeout_s=0.1)
    session.handle(SubmitGoal(text=GOAL))
    sink.wait(ApprovalAsk)
    done = sink.wait(ApprovalDone)
    sink.wait(RunOutcome)
    assert not done.approved and done.reason == "timeout"
    assert (root / "a.txt").exists()
    session.close()


def test_stale_or_wrong_id_approves_nothing(tmp_path: Path) -> None:
    session, sink, root = make(tmp_path)
    session.handle(Approve(approval_id="nothing-pending"))
    sink.wait(UiError)
    session.handle(SubmitGoal(text=GOAL))
    ask = sink.wait(ApprovalAsk)
    session.handle(Approve(approval_id="wrong-id"))
    sink.wait(UiError)
    assert (root / "a.txt").exists() and not sink.of(ApprovalDone)
    session.handle(Deny(approval_id=ask.approval_id))
    sink.wait(RunOutcome)
    session.handle(Approve(approval_id=ask.approval_id))  # already settled
    sink.wait(UiError)
    assert (root / "a.txt").exists()
    session.close()


def test_stop_during_pending_approval(tmp_path: Path) -> None:
    session, sink, root = make(tmp_path)
    session.handle(SubmitGoal(text=GOAL))
    sink.wait(ApprovalAsk)
    session.handle(Stop())
    done = sink.wait(ApprovalDone)
    outcome = sink.wait(RunOutcome)
    assert not done.approved and done.reason == "stopped"
    assert outcome.stop_reason == "stopped_by_user" and outcome.outcome in ("failed", "partial")
    assert (root / "a.txt").exists()
    session.close()


def test_stop_while_idle_is_a_noop(tmp_path: Path) -> None:
    session, sink, _ = make(tmp_path)
    session.handle(Stop())
    assert [type(e) for e in sink.events] == [Ready]
    session.close()


def test_sink_failure_does_not_break_the_run(tmp_path: Path) -> None:
    root = sandbox(tmp_path)
    settings = make_settings(root, sandbox_dir=root)
    seen: list[UiEvent] = []

    def bad_sink(event: UiEvent) -> None:
        seen.append(event)
        raise RuntimeError("ui is gone")

    session = AgentSession(
        settings,
        sink=bad_sink,
        chat_factory=Chats(settings, fast=[PLAN, finish(False, "nothing to do")]),
        mode="mock",
        base_dir=tmp_path / "home",
        use_cache=False,
    )
    session.handle(SubmitGoal(text="say hi"))
    session.close()
    assert isinstance(seen[-1], RunOutcome) and not session.busy


def test_missing_api_key(tmp_path: Path) -> None:
    def no_key(_model_id: str) -> Any:
        raise ModelConfigError("OPENAI_API_KEY is not set")

    session, sink, _ = make(tmp_path, chat_factory=no_key)
    session.handle(SubmitGoal(text="say hi"))
    outcome = sink.wait(RunOutcome)
    assert "OPENAI_API_KEY" in sink.of(UiError)[0].message
    assert outcome.outcome == "failed" and not session.busy
    assert not (tmp_path / "home" / "sessions" / "mock.json").exists()
    session.close()


def test_close_denies_pending_approval(tmp_path: Path) -> None:
    session, sink, root = make(tmp_path)
    session.handle(SubmitGoal(text=GOAL))
    sink.wait(ApprovalAsk)
    session.close()
    session.close()
    done = sink.of(ApprovalDone)
    assert len(done) == 1 and not done[0].approved and done[0].reason == "closed"
    assert not session.busy and (root / "a.txt").exists()


def test_new_session_clears_history(tmp_path: Path) -> None:
    session, sink, _ = make(tmp_path, read_only=True)
    session.handle(SubmitGoal(text="read the note"))
    sink.wait(RunOutcome)
    history = tmp_path / "home" / "sessions" / "mock.json"
    assert "read the note" in history.read_text(encoding="utf-8")
    session.handle(NewSession())
    assert not history.exists() or "read the note" not in history.read_text(encoding="utf-8")
    session.close()
