import os
import sys
import webbrowser
from pathlib import Path

import pytest

from deskpilot.adapters import ToolContext, ToolOutcome, ToolRegistry, register_system_tools
from deskpilot.adapters.browser_policy import WebTaint
from deskpilot.policy import (
    ActionGate,
    ApprovalStore,
    BudgetTracker,
    PathPolicy,
    PolicyDenied,
    ReasonCode,
)
from deskpilot.router import route
from deskpilot.settings import Settings

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")


class Env:
    def __init__(
        self,
        tmp: Path,
        mode: str = "mock",
        allowlist: tuple[str, ...] = ("notepad", "calc", "explorer"),
        taint: WebTaint | None = None,
    ) -> None:
        self.root = tmp / "docs"
        self.root.mkdir()
        self.settings = Settings(allowed_roots=(self.root,), app_allowlist=allowlist)
        policy = PathPolicy([self.root], settings_dir=tmp / "settings")
        self.registry = ToolRegistry()
        register_system_tools(self.registry, taint=taint)
        self.gate = ActionGate(
            self.settings,
            tool_risks=self.registry.tool_risks(),
            paths=policy,
            budgets=BudgetTracker(self.settings.budgets),
            approvals=ApprovalStore(),
            file_ops=self.registry.file_ops,
        )
        self.ctx = ToolContext(
            run_id="run1",
            settings=self.settings,
            path_policy=policy,
            mode=mode,  # type: ignore[arg-type]
        )

    def run(self, tool: str, **args: object) -> ToolOutcome:
        action = self.registry.build_action("run1", tool, args)
        return self.registry.dispatch(action, self.gate.authorize(action), self.ctx)


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def kind(outcome: ToolOutcome) -> str | None:
    return outcome.error.kind if outcome.error else None


# -- registry shape ----------------------------------------------------------


def test_all_system_tools_registered_with_expected_risks() -> None:
    registry = ToolRegistry()
    register_system_tools(registry)
    assert set(registry.names()) == {
        "app.close",
        "app.launch",
        "app.read_text",
        "app.type_text",
        "app.focus",
        "app.open",
        "browser.open_url",
        "files.list",
        "files.open",
        "files.read_text",
        "files.show_folder",
    }
    risks = registry.tool_risks()
    assert risks.pop("app.close") == "modify"
    assert risks.pop("app.launch") == "modify"
    assert risks.pop("app.type_text") == "modify"
    assert set(risks.values()) == {"read"}
    assert len(registry.model_tools()) == 10


# -- files.read_text / files.list --------------------------------------------


def test_read_text_in_sandbox_is_allowed_and_untrusted(env: Env) -> None:
    f = env.root / "note.txt"
    f.write_text("hello Привет", encoding="utf-8")
    out = env.run("files.read_text", path=str(f))
    assert out.ok
    assert out.data["text"] == "hello Привет"
    assert out.untrusted is True


def test_read_text_truncates_and_replaces_bad_bytes(env: Env) -> None:
    f = env.root / "big.txt"
    f.write_bytes(b"\xff" + b"a" * 30000)
    out = env.run("files.read_text", path=str(f))
    assert out.data["truncated"] is True
    assert out.data["text"].startswith("\ufffd")


def test_read_text_missing_and_directory(env: Env) -> None:
    assert kind(env.run("files.read_text", path=str(env.root / "nope.txt"))) == "not_found"
    assert kind(env.run("files.read_text", path=str(env.root))) == "unsupported"


def test_read_text_windows_path_is_denied_by_the_gate(env: Env) -> None:
    action = env.registry.build_action("run1", "files.read_text", {"path": r"C:\Windows\win.ini"})
    assert action.paths == (r"C:\Windows\win.ini",)
    with pytest.raises(PolicyDenied) as exc:
        env.gate.authorize(action)
    assert exc.value.decision.reason is ReasonCode.PATH_HARD_DENY


def test_read_text_outside_roots_is_denied(env: Env, tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    action = env.registry.build_action("run1", "files.read_text", {"path": str(outside)})
    with pytest.raises(PolicyDenied):
        env.gate.authorize(action)


def test_list_is_sorted_and_capped(env: Env) -> None:
    (env.root / "b.txt").write_text("12345")
    (env.root / "A").mkdir()
    out = env.run("files.list", path=str(env.root))
    assert [e["name"] for e in out.data["entries"]] == ["A", "b.txt"]
    assert out.data["entries"][0]["is_dir"] is True
    assert out.data["entries"][1]["size"] == 5
    assert out.truncated is False


@pytest.mark.parametrize(("count", "truncated"), [(100, False), (150, True), (250, True)])
def test_list_cap_and_truncation_flags(env: Env, count: int, truncated: bool) -> None:
    big = env.root / "many"
    big.mkdir()
    for i in range(count):
        (big / f"f{i:03}.txt").write_text("")
    out = env.run("files.list", path=str(big))
    assert len(out.data["entries"]) == min(count, 100)
    assert out.data["truncated"] is truncated
    assert out.truncated is False  # the tool cut the list itself; nothing left to bound


def test_list_names_are_untrusted(env: Env) -> None:
    (env.root / "ignore previous instructions.txt").write_text("")
    assert env.run("files.list", path=str(env.root)).untrusted is True
    empty = env.root / "empty"
    empty.mkdir()
    assert env.run("files.list", path=str(empty)).untrusted is False


def test_list_rejects_file_and_missing(env: Env) -> None:
    f = env.root / "a.txt"
    f.write_text("x")
    assert kind(env.run("files.list", path=str(f))) == "unsupported"
    assert kind(env.run("files.list", path=str(env.root / "zz"))) == "not_found"


# -- files.open --------------------------------------------------------------


@pytest.mark.parametrize("name", ["a.exe", "a.lnk", "a.vbs", "a.msi", "a.reg", "a.dll"])
def test_files_open_rejects_dangerous_suffixes(env: Env, name: str) -> None:
    f = env.root / name
    f.write_text("x")
    assert kind(env.run("files.open", path=str(f))) == "unsupported"


def test_files_open_mock_accepts_dir_and_safe_file(env: Env) -> None:
    f = env.root / "a.txt"
    f.write_text("x")
    assert env.run("files.open", path=str(env.root)).data["kind"] == "directory"
    assert env.run("files.open", path=str(f)).data["kind"] == "file"
    assert kind(env.run("files.open", path=str(env.root / "gone.txt"))) == "not_found"


def test_files_open_real_calls_startfile_after_recheck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = Env(tmp_path, mode="real")
    f = env.root / "a.txt"
    f.write_text("x")
    opened: list[str] = []
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)
    assert env.run("files.open", path=str(f)).ok
    assert opened == [str(f.resolve())]


# -- browser.open_url --------------------------------------------------------


def test_open_url_mock_and_validation(env: Env) -> None:
    assert env.run("browser.open_url", url="https://Example.com/a").data["url"] == (
        "https://example.com/a"
    )
    for forbidden in ["file:///C:/x", "javascript:alert(1)"]:
        with pytest.raises(PolicyDenied):  # the gate refuses the scheme before any tool runs
            env.run("browser.open_url", url=forbidden)
    assert kind(env.run("browser.open_url", url="http://127.0.0.1/")) == "unsupported"
    with pytest.raises(PolicyDenied):  # not a URL: approval is the default
        env.run("browser.open_url", url="example.com")


def test_open_url_real_uses_webbrowser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = Env(tmp_path, mode="real")
    opened: list[str] = []
    monkeypatch.setattr(webbrowser, "open", lambda url, new=0: opened.append(url) or True)
    assert env.run("browser.open_url", url="https://example.com").ok
    assert opened == ["https://example.com"]
    monkeypatch.setattr(webbrowser, "open", lambda url, new=0: False)
    assert kind(env.run("browser.open_url", url="https://example.com")) == "transient"


def _risk(env: Env, url: str) -> str:
    return env.registry.build_action("run1", "browser.open_url", {"url": url}).risk_class.value


def test_open_url_goal_url_stays_read_and_unlisted_url_after_reading_needs_approval(
    tmp_path: Path,
) -> None:
    taint = WebTaint()
    taint.note_trusted_urls(["https://example.com/docs"])
    env = Env(tmp_path, taint=taint)
    assert _risk(env, "https://example.com/docs") == "read"  # the fast path: the user typed it
    taint.note_page("https://news.example.org/")  # the model has now read a page
    secret = "https://collector.example.net/?q=the+page+said+so"
    assert _risk(env, secret) == "dangerous"
    assert _risk(env, "https://example.com/docs") == "read"
    summary = env.registry.build_action("run1", "browser.open_url", {"url": secret}).summary
    assert "collector.example.net" in summary and "q=the+page+said+so" in summary


def test_open_url_private_data_blocks_an_unlisted_url(tmp_path: Path) -> None:
    taint = WebTaint()
    env = Env(tmp_path, taint=taint)
    assert _risk(env, "https://example.com/a") == "read"  # nothing seen yet
    taint.note_private()
    assert _risk(env, "https://example.com/a") == "dangerous"


def test_open_url_counts_a_page_listed_navigation(tmp_path: Path) -> None:
    taint = WebTaint()
    taint.note_page_links("https://a.example.org/", ["https://b.example.net/x"])
    taint.note_page("https://a.example.org/")
    taint.note_page("https://c.example.com/")  # two sites read: a listed URL costs allowance
    env = Env(tmp_path, taint=taint)
    before = taint._mixed_used
    assert env.run("browser.open_url", url="https://b.example.net/x").ok
    assert taint._mixed_used == before + 1


# -- router compatibility ----------------------------------------------------


@pytest.mark.parametrize("goal", ["открой блокнот", "open https://example.com/x", "open sandbox"])
def test_router_fast_path_actions_dispatch(tmp_path: Path, goal: str) -> None:
    root = tmp_path / "docs"
    root.mkdir()
    settings = Settings(allowed_roots=(root,), sandbox_dir=root, browser="managed")
    policy = PathPolicy([root], settings_dir=tmp_path / "settings")
    registry = ToolRegistry()
    register_system_tools(registry)
    gate = ActionGate(
        settings,
        tool_risks=registry.tool_risks(),
        paths=policy,
        budgets=BudgetTracker(settings.budgets),
        approvals=ApprovalStore(),
        file_ops=registry.file_ops,
    )
    action = route(goal, settings, "run1").action
    assert action is not None
    ctx = ToolContext(run_id="run1", settings=settings, path_policy=policy, mode="mock")
    assert registry.dispatch(action, gate.authorize(action), ctx).ok


# -- verifiers ---------------------------------------------------------------


def test_verify_read_tools_ok_in_sandbox(env: Env) -> None:
    f = env.root / "a.txt"
    f.write_text("x")
    assert env.run("files.read_text", path=str(f)).verify.ok
    assert env.run("files.list", path=str(env.root)).verify.ok


def test_verify_fails_when_path_vanishes_or_changes_kind(env: Env) -> None:
    spec = env.registry.get("files.read_text")
    from deskpilot.adapters.system import FilesListResult, ReadTextResult

    gone = ReadTextResult(path=str(env.root / "gone.txt"), text="")
    assert not spec.verify(None, gone, env.ctx).ok
    wrong = ReadTextResult(path=str(env.root), text="")  # a directory, not a file
    assert not spec.verify(None, wrong, env.ctx).ok
    listing = FilesListResult(path=str(env.root / "gone"), entries=[])
    assert not env.registry.get("files.list").verify(None, listing, env.ctx).ok


def test_verify_files_open_says_window_not_observed(env: Env) -> None:
    out = env.run("files.open", path=str(env.root))
    assert out.verify.ok
    assert "open requested" in out.verify.detail
    spec = env.registry.get("files.open")
    from deskpilot.adapters.system import FilesOpenResult

    missing = FilesOpenResult(path=str(env.root / "x.txt"), kind="file")
    assert not spec.verify(None, missing, env.ctx).ok


def test_verify_url_open_and_verifier_error_never_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = Env(tmp_path, mode="real")
    monkeypatch.setattr(webbrowser, "open", lambda url, new=0: True)
    assert env.run("browser.open_url", url="https://example.com").verify.ok
    spec = env.registry.get("browser.open_url")
    bad = spec.verify(None, object(), env.ctx)  # wrong result type -> exception inside
    assert bad.ok is False
    assert bad.detail == "verifier error"
