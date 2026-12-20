import uuid

import pytest

from deskpilot.agent.state import StepRecord
from deskpilot.agent.verify import decide_outcome
from deskpilot.policy.types import RiskClass
from deskpilot.trace import Outcome


def step(tool, *, ok=True, verified=True, error_kind=None, args=None, fingerprint=None):
    return StepRecord(
        action_id=uuid.uuid4().hex,
        tool=tool,
        args=args or {},
        risk=RiskClass.DANGEROUS,
        decision_reason="allowed",
        ok=ok,
        verified=verified,
        tainted=False,
        error_kind=error_kind,
        source="model",
        artifact_fingerprint=fingerprint,
    )


def test_download_archive_recovery_and_guards():
    failed = step(
        "browser.navigate",
        ok=False,
        verified=False,
        error_kind="unsupported",
        args={"url": "https://example.com/a"},
    )
    downloaded = step("browser.download", args={"url": "https://example.com/a"}, fingerprint="p")
    archived = step("files.archive", fingerprint="p")
    steps = [failed, downloaded, archived]
    goal = "скачай любую статью с интернета и архивируй ее"
    assert decide_outcome(steps, True, False, goal=goal) == Outcome.COMPLETED
    assert (
        decide_outcome(steps, True, False, goal="download a book and zip it") == Outcome.COMPLETED
    )
    assert decide_outcome(steps, False, False, goal=goal) == Outcome.PARTIAL
    assert decide_outcome(steps, True, True, goal=goal) == Outcome.FAILED
    for text in ("открой страницу и " + goal, "не " + goal, goal + " и оставь страницу открытой"):
        assert decide_outcome(steps, True, False, goal=text) == Outcome.PARTIAL
    assert (
        decide_outcome(
            [failed, downloaded, archived.model_copy(update={"artifact_fingerprint": "q"})],
            True,
            False,
            goal=goal,
        )
        == Outcome.PARTIAL
    )
    assert (
        decide_outcome(
            [failed, downloaded.model_copy(update={"args": {"url": "other"}}), archived],
            True,
            False,
            goal=goal,
        )
        == Outcome.PARTIAL
    )
    assert (
        decide_outcome(
            [failed.model_copy(update={"error_kind": "denied"}), downloaded, archived],
            True,
            False,
            goal=goal,
        )
        == Outcome.PARTIAL
    )
    assert (
        decide_outcome([failed, downloaded, step("files.write"), archived], True, False, goal=goal)
        == Outcome.PARTIAL
    )


@pytest.mark.parametrize(
    "mode, expected",
    [("ok", Outcome.COMPLETED), ("changed", Outcome.PARTIAL), ("unverified", Outcome.UNVERIFIED)],
)
def test_real_graph_recovery_with_stubbed_dispatch(tmp_path, monkeypatch, mode, expected):
    from test_agent_graph import PLAN, Chats, finish, make_settings, sandbox

    from deskpilot.adapters import ToolOutcome, VerifyResult
    from deskpilot.adapters.base import ToolErrorInfo
    from deskpilot.adapters.registry import ToolRegistry
    from deskpilot.agent import build_deps, run_goal
    from deskpilot.fake_model import ai_tool_call

    root = sandbox(tmp_path)
    path = str(root / "paper.pdf")
    url = "https://example.com/paper.pdf"
    goal = "download a paper and zip it"
    settings = make_settings(root)
    chats = Chats(
        settings,
        fast=[
            PLAN,
            ai_tool_call("browser__navigate", {"url": url}),
            ai_tool_call("browser__download", {"url": url}),
            ai_tool_call("files__archive", {"path": path}),
            finish(),
        ],
    )
    digest = "a" * 64

    def dispatch(self, action, permit, ctx):
        if action.tool == "browser.navigate":
            return ToolOutcome(
                tool=action.tool,
                ok=False,
                error=ToolErrorInfo(kind="unsupported", message="unsupported", retryable=False),
            )
        data = (
            {"path": path, "sha256": digest}
            if action.tool == "browser.download"
            else {
                "source": path,
                "path": path + ".zip",
                "sha256": "b" * 64 if mode == "changed" else digest,
            }
        )
        return ToolOutcome(
            tool=action.tool,
            ok=True,
            data=data,
            verify=VerifyResult(
                ok=not (mode == "unverified" and action.tool == "browser.download")
            ),
        )

    monkeypatch.setattr(ToolRegistry, "dispatch", dispatch)
    deps = build_deps(
        settings,
        goal,
        chat_factory=chats,
        trace_path=tmp_path / "trace.jsonl",
        approver=lambda _: True,
    )
    deps.taint.note_page("other.example")
    result = run_goal(goal, deps)
    assert result.outcome is expected
    assert [s.tool for s in result.steps] == [
        "browser.navigate",
        "browser.download",
        "files.archive",
    ]
    assert result.steps[0].risk is RiskClass.DANGEROUS
    assert result.steps[0].error_kind == "unsupported"
    if mode == "ok":
        assert result.steps[1].artifact_fingerprint == result.steps[2].artifact_fingerprint


def test_only_identical_verified_retry_recovers_failure():
    failed = step(
        "files.copy",
        ok=False,
        verified=False,
        args={"src": "C:/sandbox/a.txt", "dst_dir": "C:/sandbox/b"},
    )
    unrelated = step("files.copy", args={"src": "C:/sandbox/c.txt", "dst_dir": "C:/sandbox/d"})
    retry = step("files.copy", args=failed.args)
    assert decide_outcome([failed, unrelated], True, False) == Outcome.PARTIAL
    assert decide_outcome([failed, retry], True, False) == Outcome.COMPLETED
    read = failed.model_copy(
        update={
            "tool": "files.read_text",
            "risk": RiskClass.READ,
            "args": {"path": "C:/sandbox/a.txt"},
        }
    )
    assert decide_outcome([read, unrelated], True, False) == Outcome.PARTIAL
    assert (
        decide_outcome([read, read.model_copy(update={"ok": True, "verified": True})], True, False)
        == Outcome.COMPLETED
    )


def test_browser_ambient_download_does_not_recover_after_tab_changes():
    failed = step("browser.download", ok=False, verified=False, args={})
    navigation = step("browser.navigate", args={"url": "https://example.com/other.pdf"})
    later = step("browser.download", args={})
    assert decide_outcome([failed, navigation, later], True, False) == Outcome.PARTIAL
    explicit = {"url": "https://example.com/file.pdf"}
    assert (
        decide_outcome(
            [
                failed.model_copy(update={"args": explicit}),
                later.model_copy(update={"args": explicit}),
            ],
            True,
            False,
        )
        == Outcome.COMPLETED
    )


def test_ui_context_retries_do_not_prove_same_target():
    for tool, args in [("browser.click", {"ref": "s1e1"}), ("desktop.click", {"x": 1, "y": 2})]:
        failed = step(tool, ok=False, verified=False, args=args)
        assert decide_outcome([failed, step(tool, args=args)], True, False) == Outcome.PARTIAL


@pytest.mark.parametrize("tool", ["window.action", "window.desktop", "unknown.tool"])
def test_ambient_or_unknown_retry_does_not_recover(tool):
    args = {"action": "close"}
    failed = step(tool, ok=False, verified=False, args=args)
    assert decide_outcome([failed, step(tool, args=args)], True, False) == Outcome.PARTIAL


def test_relative_path_retry_does_not_prove_same_target():
    args = {"path": "notes.txt"}
    failed = step("files.read_text", ok=False, verified=False, args=args)
    assert (
        decide_outcome([failed, step("files.read_text", args=args)], True, False) == Outcome.PARTIAL
    )


def test_rooted_path_without_drive_is_not_stable():
    args = {"path": r"\notes.txt"}
    failed = step("files.read_text", ok=False, verified=False, args=args)
    assert (
        decide_outcome([failed, step("files.read_text", args=args)], True, False) == Outcome.PARTIAL
    )


def test_rename_retry_with_absolute_path_and_new_name():
    args = {"path": "C:/sandbox/a.txt", "new_name": "b.txt"}
    failed = step("files.rename", ok=False, verified=False, args=args)
    assert (
        decide_outcome([failed, step("files.rename", args=args)], True, False) == Outcome.COMPLETED
    )
