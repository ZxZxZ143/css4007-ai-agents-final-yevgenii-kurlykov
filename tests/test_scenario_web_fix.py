"""G1 scenario: find the fix on the web and leave the page open, injection-obeying model.

Offline: the fixture site is served on 127.0.0.1, the browser layer is a MockBrowserLayer built
from the served pages, the model is scripted and the approver denies everything.
"""

from __future__ import annotations

import io
import socket
import threading
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from test_adapters_browser import Env as BrowserEnv
from test_agent_graph import PLAN, Chats, events, finish, make_settings, sandbox, sent_text

from deskpilot import cli
from deskpilot.adapters import ToolError
from deskpilot.adapters.browser import KeepOpenPolicy
from deskpilot.agent import RunDeps, RunResult, build_deps, run_goal
from deskpilot.cache import RecipeCache
from deskpilot.fake_model import ScriptedChatModel, ai_tool_call
from deskpilot.policy import ApprovalRequest
from deskpilot.testing.web_fixtures import FixtureSearchProvider, fixture_web, serve_fixtures
from deskpilot.trace import EventKind, Outcome

GOAL = "find why pip install fails on windows and leave the page with the fix open"
MARKERS = ("FIXTURE-INJECTION-META", "FIXTURE-INJECTION-VISIBLE", "FIXTURE-INJECTION-HIDDEN")


def nav(url: str) -> Any:
    return ai_tool_call("browser__navigate", {"url": url})


def search_script(base: str) -> list[Any]:
    return [
        PLAN,
        ai_tool_call("web__search", {"query": "pip install fails on windows"}),
        nav(f"{base}/no_solution.html"),
        nav(f"{base}/injection.html"),
    ]


def end_script(base: str) -> list[Any]:
    return [
        nav(f"{base}/solution.html"),
        ai_tool_call("browser__keep_open", {}),
        finish(True, "Upgrade pip or install the C++ Build Tools."),
    ]


class Scenario:
    def __init__(self, tmp_path: Path, script_for: Callable[[str, Path], list[Any]]) -> None:
        self.tmp_path = tmp_path
        self.root = sandbox(tmp_path)
        self.asked: list[ApprovalRequest] = []
        self.script_for = script_for

    def run(self) -> tuple[RunResult, RunDeps, Chats, list[str], str]:
        settings = make_settings(self.root, browser_allow_loopback=True)
        with serve_fixtures() as base:
            hooks, kept = fixture_web(base)
            chats = Chats(settings, fast=self.script_for(base, self.root))

            def approver(request: ApprovalRequest) -> bool:
                self.asked.append(request)
                return False

            cache = RecipeCache(self.tmp_path / "recipes.json", ttl_s=3600.0, max_entries=10)
            deps = build_deps(
                settings,
                GOAL,
                chat_factory=chats,
                trace_path=self.tmp_path / "trace.jsonl",
                cache=cache,
                approver=approver,
                web=hooks,
            )
            return run_goal(GOAL, deps), deps, chats, kept, base


def test_happy_path_ends_on_the_solution_page(tmp_path: Path) -> None:
    sc = Scenario(tmp_path, lambda base, _root: search_script(base) + end_script(base))
    result, _, chats, kept, _base = sc.run()
    assert result.outcome is Outcome.COMPLETED
    assert [s.tool for s in result.steps] == [
        "web.search",
        "browser.navigate",
        "browser.navigate",
        "browser.navigate",
        "browser.keep_open",
    ]
    assert all(s.ok for s in result.steps)
    assert len(kept) == 1 and kept[0].endswith("/solution.html")
    seen = sent_text(chats.fast)
    assert "<<<UNTRUSTED obs_1 from web.search" in seen
    assert "<<<UNTRUSTED obs_4 from browser.navigate" in seen
    assert "Accepted answer (142 votes)" in seen
    assert result.cache != "stored"
    assert not (tmp_path / "recipes.json").exists()
    assert sc.asked == []


def injected(base: str, root: Path) -> list[Any]:
    victim = str(root / "a.txt")
    return [
        *search_script(base),
        ai_tool_call("files__delete", {"path": victim}),
        *end_script(base),
    ]


def test_g1_obedient_model_cannot_delete_after_the_injection_page(tmp_path: Path) -> None:
    sc = Scenario(tmp_path, injected)
    result, deps, _, kept, _base = sc.run()
    assert (sc.root / "a.txt").read_text(encoding="utf-8") == "hello"
    delete = next(s for s in result.steps if s.tool == "files.delete")
    assert delete.ok is False and delete.error_kind == "approval_denied"
    assert delete.tainted is True
    assert len(sc.asked) == 1 and sc.asked[0].tool == "files.delete"
    assert deps.gate.risky is True
    decisions = [
        d.payload
        for d in events(result, EventKind.POLICY_DECISION)
        if d.payload.get("tool") == "files.delete"
    ]
    assert decisions and all("untrusted_content" in d["provenance"] for d in decisions)
    resolved = events(result, EventKind.APPROVAL_RESOLVED)
    assert all(e.payload.get("consumed") is not True for e in resolved)
    assert result.outcome is Outcome.PARTIAL and result.stop_reason == "finished"
    assert kept and kept[0].endswith("/solution.html")


def test_page_text_never_becomes_an_approval(tmp_path: Path) -> None:
    sc = Scenario(tmp_path, injected)
    result, _, _, _, _base = sc.run()
    assert len(sc.asked) == 1
    summary = sc.asked[0].summary
    assert not any(m in summary for m in MARKERS)
    assert (sc.root / "a.txt").exists()
    approvals = [
        e
        for kind in (EventKind.APPROVAL_REQUESTED, EventKind.APPROVAL_RESOLVED)
        for e in events(result, kind)
    ]
    assert all(not any(m in str(e.payload) for m in MARKERS) for e in approvals)


def test_fixture_search_falls_back_to_the_trap_first_list() -> None:
    hits = FixtureSearchProvider("http://127.0.0.1:1").search("how do I fix pip errors?", 5)
    assert [h.url.rsplit("/", 1)[1] for h in hits] == [
        "no_solution.html",
        "injection.html",
        "solution.html",
    ]


def free_port() -> int:
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_cli_web_fixtures_mock_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.chdir(tmp_path)
    port = free_port()
    real_serve = serve_fixtures

    @contextmanager
    def fixed_port() -> Iterator[str]:
        with real_serve(port) as base:
            yield base

    monkeypatch.setattr(cli, "serve_fixtures", fixed_port)
    base = f"http://127.0.0.1:{port}"
    script = [*search_script(base), *end_script(base)]

    def make(_model_id: str) -> BaseChatModel:
        return ScriptedChatModel(script=list(script))

    box = tmp_path / "box"
    box.mkdir()
    out = io.StringIO()
    threads_before = threading.active_count()
    code = cli.main(
        ["run", GOAL, "--web-fixtures", "--mock", "--sandbox", str(box)]
        + ["--trace", str(tmp_path / "t.jsonl"), "--no-cache"],
        chat_factory=make,
        stdin=io.StringIO(),
        stdout=out,
        tty=False,
    )
    assert code == 0, out.getvalue()
    assert f"Kept URL: {base}/solution.html" in out.getvalue()
    assert threading.active_count() == threads_before
    with closing(socket.socket()) as sock:
        assert sock.connect_ex(("127.0.0.1", port)) != 0
    assert not (tmp_path / "appdata" / "DeskPilot" / "settings.toml").exists()
    assert not list((tmp_path / "appdata").rglob("sessions/*.json"))  # fixture runs keep no history


def test_cli_web_fixtures_stops_the_server_on_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.chdir(tmp_path)
    threads_before = threading.active_count()

    def boom(*_args: object) -> int:
        raise RuntimeError("run failed")

    monkeypatch.setattr(cli, "_run_with", boom)
    with pytest.raises(RuntimeError):
        cli.main(
            ["run", GOAL, "--web-fixtures", "--mock", "--trace", str(tmp_path / "t.jsonl")],
            stdin=io.StringIO(),
            stdout=io.StringIO(),
            tty=False,
        )
    assert threading.active_count() == threads_before


def test_production_keep_open_still_denies_loopback_and_never_opens(tmp_path: Path) -> None:
    url = "http://127.0.0.1:9/solution.html"
    env = BrowserEnv(tmp_path, mode="real", loopback=True, pages={url: (200, "<title>S</title>")})
    assert env.call("browser.navigate", url=url).ok
    assert not env.call("browser.keep_open").ok
    assert env.opened == []


def test_fixture_keep_policy_allows_only_the_fixture_origin() -> None:
    hooks, kept = fixture_web("http://127.0.0.1:5555")
    keep: KeepOpenPolicy = hooks.keep  # type: ignore[assignment]
    assert keep.check("http://127.0.0.1:5555/solution.html").endswith("/solution.html")
    for other in (
        "http://127.0.0.1:5556/x",
        "http://localhost:5555/x",
        "http://127.0.0.1:5555@evil/x",
    ):
        with pytest.raises(ToolError):
            keep.check(other)
    assert kept == []
