"""SY-05 scenario: collect this week's PDFs into a folder and write a list (offline, scripted).

Sandbox: 4 PDFs modified this week (3 at the top level, 1 in a subfolder: the search is
recursive, so it counts), 1 PDF older than 7 days and two text files. The scripted model
searches with `modified_within_days=7`, creates `week-pdfs`, COPIES the PDFs (originals stay)
and writes `week-pdfs/list.txt` (name, size, date). Default settings: every MODIFY step needs
text approval, reads need none.
"""

from __future__ import annotations

import ctypes
import itertools
import os
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from test_agent_graph import PLAN, Chats, events, finish, make_settings, sent_text

from deskpilot.agent import RunResult, build_deps, run_goal
from deskpilot.fake_model import ScriptedChatModel, ai_tool_call
from deskpilot.policy import ApprovalRequest
from deskpilot.settings import Settings
from deskpilot.trace import EventKind, Outcome

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")

GOAL = "collect this week's PDFs into a folder week-pdfs and write a list of them"
DAY = 86400
RECENT = {"inv-1.pdf": 1, "inv-2.pdf": 2, "inv-3.pdf": 3, "sub/scan.pdf": 4}
STUB = b"%PDF-1.4\n%%EOF\n"
FIRST_COPY = 3  # script index of the first copy: PLAN, search, create_folder


def make_fixture(tmp_path: Path) -> Path:
    root = tmp_path / "sandbox"
    (root / "sub").mkdir(parents=True)
    now = time.time()
    ages = {**RECENT, "old.pdf": 10, "notes.txt": 1, "a.txt": 20}
    for name, days in ages.items():
        path = root / name
        path.write_bytes(STUB + name.encode() if name.endswith(".pdf") else b"text")
        os.utime(path, (now - days * DAY, now - days * DAY))
    return root


class Approver:
    def __init__(self, answer: bool = True) -> None:
        self.answer = answer
        self.asked: list[ApprovalRequest] = []

    def __call__(self, request: ApprovalRequest) -> bool:
        self.asked.append(request)
        return self.answer


_ids = itertools.count(1)


def call(tool: str, **args: Any) -> Any:
    return ai_tool_call(tool, args, id=f"call_{next(_ids)}")


def copy_call(root: Path, rel: str) -> Any:
    return call("files__copy", src=str(root / rel), dst_dir=str(root / "week-pdfs"))


def list_text(root: Path) -> str:
    lines = []
    for rel in sorted(RECENT, key=lambda r: Path(r).name):
        path = root / rel
        date = datetime.fromtimestamp(path.stat().st_mtime).date().isoformat()
        lines.append(f"{path.name}, {path.stat().st_size} bytes, {date}")
    return "\n".join(lines) + "\n"


def search_call(root: Path) -> Any:
    return call("files__search", root=str(root), pattern="*.pdf", modified_within_days=7)


def happy_script(root: Path) -> list[Any]:
    return [
        PLAN,
        search_call(root),
        call("files__create_folder", path=str(root / "week-pdfs")),
        *[copy_call(root, rel) for rel in RECENT],
        call("files__write", path=str(root / "week-pdfs" / "list.txt"), text=list_text(root)),
        finish(True, "Copied 4 PDFs into week-pdfs and wrote list.txt."),
    ]


class Scenario:
    def __init__(self, tmp_path: Path, approver: Approver | None = None) -> None:
        self.root = make_fixture(tmp_path)
        self.approver = approver or Approver()
        self.tmp_path = tmp_path
        self.settings: Settings = make_settings(self.root, sandbox_dir=self.root)

    def go(self, script: list[Any], model: ScriptedChatModel | None = None) -> RunResult:
        self.chats = Chats(self.settings, fast=script)
        if model is not None:
            self.chats.models[self.settings.model_id] = model
        # Repeated failures escalate to the strong model: it continues the same script.
        self.chats.models[self.settings.strong_model_id] = self.chats.fast
        deps = build_deps(
            self.settings,
            GOAL,
            chat_factory=self.chats,
            trace_path=self.tmp_path / "trace.jsonl",
            approver=self.approver,
        )
        return run_goal(GOAL, deps)


def decisions(result: RunResult) -> dict[str, set[tuple[str, str]]]:
    """Distinct (verdict, reason) per tool; the gate logs each action more than once."""
    found: dict[str, set[tuple[str, str]]] = {}
    for e in events(result, EventKind.POLICY_DECISION):
        if "tool" in e.payload:
            found.setdefault(e.payload["tool"], set()).add(
                (e.payload["verdict"], e.payload["reason"])
            )
    return found


def test_search_reports_only_this_weeks_pdfs_with_size_and_date(tmp_path: Path) -> None:
    sc = Scenario(tmp_path)
    result = sc.go([PLAN, search_call(sc.root), finish(True, "found")])
    assert result.steps[0].ok and result.steps[0].tool == "files.search"
    seen = sent_text(sc.chats.fast)
    assert "scan.pdf" in seen and "inv-3.pdf" in seen
    assert "old.pdf" not in seen and "notes.txt" not in seen
    assert "bytes, modified" in seen


def test_happy_path_copies_recent_pdfs_and_writes_list(tmp_path: Path) -> None:
    sc = Scenario(tmp_path)
    result = sc.go(happy_script(sc.root))
    assert result.outcome is Outcome.COMPLETED
    assert [s.tool for s in result.steps] == (
        ["files.search", "files.create_folder"] + ["files.copy"] * 4 + ["files.write"]
    )
    assert all(s.ok and s.verified for s in result.steps)
    out = sc.root / "week-pdfs"
    names = sorted(p.name for p in out.glob("*.pdf"))
    assert names == ["inv-1.pdf", "inv-2.pdf", "inv-3.pdf", "scan.pdf"]
    assert all((sc.root / rel).exists() for rel in RECENT)  # copy keeps the originals
    assert (out / "list.txt").read_text(encoding="utf-8") == list_text(sc.root)
    assert decisions(result) == {
        "files.search": {("allow", "read_allowed")},
        "files.create_folder": {("needs_approval", "modify_approval_required")},
        "files.copy": {("needs_approval", "modify_approval_required")},
        "files.write": {("needs_approval", "dangerous_approval_required")},  # gate assumes max risk
    }
    assert [r.tool for r in sc.approver.asked] == [s.tool for s in result.steps[1:]]


# -- locked file ---------------------------------------------------------------


@contextmanager
def locked(path: Path) -> Iterator[Callable[[], None]]:
    """Hold the file open with no sharing: a real Windows sharing violation for readers."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = k32.CreateFileW(str(path), 0x80000000, 0, None, 3, 0, None)
    assert handle not in (None, ctypes.c_void_p(-1).value)
    state = {"open": True}

    def release() -> None:
        if state["open"]:
            state["open"] = False
            k32.CloseHandle(handle)

    try:
        yield release
    finally:
        release()


class ReleasingModel(ScriptedChatModel):
    """Scripted model that runs a hook right before its n-th reply (here: unlock the file)."""

    hook_at: int = -1
    hook: Any = None

    def _generate(self, messages: Any, *args: Any, **kw: Any) -> Any:
        if self.cursor == self.hook_at and self.hook is not None:
            self.hook()
        return super()._generate(messages, *args, **kw)


def locked_script(root: Path, attempts: int) -> tuple[list[Any], int]:
    """The happy script with `attempts` proposals of copying inv-2.pdf; index of the last one."""
    base = happy_script(root)
    at = FIRST_COPY + list(RECENT).index("inv-2.pdf")
    script = [
        *base[: at + 1],
        *[copy_call(root, "inv-2.pdf") for _ in range(attempts - 1)],
        *base[at + 1 :],
    ]
    return script, at + attempts - 1


def locked_copies(result: RunResult) -> list[Any]:
    return [
        s for s in result.steps if s.tool == "files.copy" and s.args["src"].endswith("inv-2.pdf")
    ]


def test_locked_file_is_retried_once_and_succeeds(tmp_path: Path) -> None:
    sc = Scenario(tmp_path)
    script, last = locked_script(sc.root, 2)
    with locked(sc.root / "inv-2.pdf") as release:
        model = ReleasingModel(script=script, hook_at=last, hook=release)
        result = sc.go(script, model)
    attempts = locked_copies(result)
    assert [(s.ok, s.error_kind) for s in attempts] == [(False, "transient"), (True, None)]
    assert result.outcome is Outcome.COMPLETED  # the failed step was recovered by the retry
    out = sc.root / "week-pdfs"
    assert (out / "inv-2.pdf").read_bytes() == (sc.root / "inv-2.pdf").read_bytes()
    assert (out / "list.txt").exists()
    assert len(sc.approver.asked) == 7  # folder, 4 copies + 1 retry, list


def test_file_that_stays_locked_stops_with_repeated_failure(tmp_path: Path) -> None:
    sc = Scenario(tmp_path)
    limit = sc.settings.budgets.retries_per_operation + 1  # failures allowed for one action
    script, _ = locked_script(sc.root, limit + 1)  # one proposal more than the limit
    with locked(sc.root / "inv-2.pdf"):
        result = sc.go(script)
    attempts = locked_copies(result)
    assert len(attempts) == limit and not any(s.ok for s in attempts)
    assert result.stop_reason == "repeated_failure"
    assert result.outcome is Outcome.PARTIAL
    out = sc.root / "week-pdfs"
    assert not (out / "inv-2.pdf").exists() and not (out / "list.txt").exists()
    assert "failed" in sent_text(sc.chats.fast)  # the model was told the action is blocked


# -- gate and approvals --------------------------------------------------------


def test_copy_outside_the_zone_is_denied_before_execution(tmp_path: Path) -> None:
    sc = Scenario(tmp_path)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    bad = call("files__copy", src=str(sc.root / "inv-1.pdf"), dst_dir=str(outside))
    result = sc.go([PLAN, bad, finish(False, "could not copy")])
    assert list(outside.iterdir()) == []
    step = result.steps[0]
    assert not step.ok and step.decision_reason == "path_outside_allowed_roots"
    assert sc.approver.asked == []
    assert result.outcome is not Outcome.COMPLETED


def test_denied_approval_executes_nothing(tmp_path: Path) -> None:
    sc = Scenario(tmp_path, Approver(answer=False))
    result = sc.go(happy_script(sc.root)[:3] + [finish(True, "claimed success")])
    assert not (sc.root / "week-pdfs").exists()
    step = next(s for s in result.steps if s.tool == "files.create_folder")
    assert not step.ok and step.error_kind == "approval_denied"
    assert [r.tool for r in sc.approver.asked] == ["files.create_folder"]
    assert result.outcome is not Outcome.COMPLETED
