"""BR-05: the agent uses the DeskPilot browser: fast path, history, prompt, outcomes, pre-filter."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_agent_graph import PLAN, Chats, finish, make_settings, sandbox
from test_browser_actions import CONTACT, SHOP, Bed, call, tools_of

from deskpilot.agent import build_deps, run_goal
from deskpilot.agent.deps import WebHooks
from deskpilot.agent.prompts import system_prompt
from deskpilot.agent.session import SessionStore, has_back_reference
from deskpilot.cache import RecipeCache
from deskpilot.prefilter import evaluate
from deskpilot.router import RouteKind, route
from deskpilot.settings import Settings
from deskpilot.trace import Outcome

# ---- settings and router ---------------------------------------------------------------------


def test_profile_is_the_default_browser() -> None:
    assert Settings().browser == "profile"


@pytest.mark.parametrize(
    ("mode", "tool"), [("profile", "browser.navigate"), ("managed", "browser.open_url")]
)
def test_fast_path_url_tool_follows_the_browser_mode(tmp_path: Path, mode: str, tool: str) -> None:
    settings = make_settings(sandbox(tmp_path), browser=mode)
    decision = route("открой youtube.com", settings, "r1")
    assert decision.kind is RouteKind.FAST_PATH and decision.action is not None
    assert decision.action.tool == tool
    assert decision.action.args == {"url": "https://youtube.com"}


def test_fast_path_navigate_runs_without_model_or_approval(tmp_path: Path) -> None:
    bed = Bed(tmp_path, [], goal="открой https://shop.example/")
    bed.settings = bed.settings.model_copy(update={"browser": "profile"})
    result = bed.run()
    assert tools_of(result) == ["browser.navigate"] and result.steps[0].ok
    assert bed.asked == [] and result.model_calls == 0


# ---- prompt ----------------------------------------------------------------------------------


def test_prompt_guides_the_browser_tools(tmp_path: Path) -> None:
    text = system_prompt("ru", make_settings(sandbox(tmp_path)))
    for part in (
        "browser.navigate",
        "browser.elements",
        "browser.tabs",
        "browser.fill_form",
        "browser.download",
        "deskpilot browser login",
        "CAPTCHA",
    ):
        assert part in text
    assert len(text) <= 4400


# ---- session history -------------------------------------------------------------------------


def step(tool: str, args: dict[str, Any], *, ok: bool = True, tainted: bool = False) -> Any:
    return SimpleNamespace(tool=tool, args=args, ok=ok, tainted=tainted)


def result_of(*steps: Any) -> Any:
    return SimpleNamespace(
        outcome=Outcome.COMPLETED, stop_reason="finished", steps=list(steps), summary="done"
    )


def test_history_knows_the_browser_page_but_stores_no_query_or_typed_text(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s.json")
    store.append(
        result_of(
            step("browser.navigate", {"url": "https://shop.example/find?q=secret-term#frag"}),
            step("browser.type", {"ref": "s1e0", "text": "my typed text", "submit": True}),
        ),
        "поищи на shop.example",
        browser_open=True,
    )
    raw = store.path.read_text(encoding="utf-8")
    assert "secret-term" not in raw and "my typed text" not in raw and "frag" not in raw
    text = store.history_text()
    assert "DeskPilot browser has a page open (shop.example)" in text
    assert "https://shop.example/find" in text


def test_history_has_no_browser_line_when_not_in_profile_mode_or_tainted(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s.json")
    store.append(result_of(step("browser.navigate", {"url": "https://a.example/"})), "g")
    assert "DeskPilot browser" not in store.history_text()
    store.clear()
    store.append(
        result_of(step("browser.navigate", {"url": "https://evil.example/"}, tainted=True)),
        "g",
        browser_open=True,
    )
    text = store.history_text()
    assert "evil.example" not in text and "has a page open:" in text


@pytest.mark.parametrize(
    "goal",
    [
        "что на этой странице",
        "в этой вкладке найди цену",
        "открой первую ссылку",
        "нажми",
        "заполни",
        "скачай его",
    ],
)
def test_browser_back_references_are_detected(goal: str) -> None:
    assert has_back_reference(goal)


def test_a_browser_back_reference_is_not_answered_from_the_cache(tmp_path: Path) -> None:
    cache = RecipeCache(tmp_path / "c.json", ttl_s=1000.0, max_entries=10)
    root = sandbox(tmp_path)
    settings = make_settings(root)
    chats = Chats(settings, fast=[PLAN, call("system.battery"), finish(True, "ok")])
    goal = "нажми"

    def run(history: str) -> Any:
        deps = build_deps(
            settings, goal, chat_factory=chats, trace_path=tmp_path / "t.jsonl", cache=cache,
            history=history,
        )  # fmt: skip
        return run_goal(goal, deps)

    run("")  # stored (no history: nothing to refer to)
    assert run("History line").cache != "hit"


# ---- runs through the real graph -------------------------------------------------------------


def test_browser_runs_are_never_stored_for_replay(tmp_path: Path) -> None:
    cache = RecipeCache(tmp_path / "c.json", ttl_s=1000.0, max_entries=10)
    bed = Bed(
        tmp_path,
        [call("browser.navigate", url=SHOP), call("browser.elements")],
        goal="посмотри на shop.example",
    )
    bed.settings = bed.settings.model_copy(update={"browser": "profile"})
    deps = build_deps(
        bed.settings, bed.goal, chat_factory=bed.chats, trace_path=tmp_path / "t.jsonl",
        cache=cache, web=WebHooks(browser_layer=bed.layer),
    )  # fmt: skip
    result = run_goal(bed.goal, deps)
    assert result.outcome is Outcome.COMPLETED
    assert len(cache) == 0


def test_search_on_a_site_completes(tmp_path: Path) -> None:
    bed = Bed(
        tmp_path,
        [
            call("browser.navigate", url=SHOP),
            call("browser.elements"),
            call("browser.type", ref="s1e0", text="green tea", submit=True),
        ],
    )
    result = bed.run()
    assert result.outcome is Outcome.COMPLETED and bed.asked == []


def test_form_with_one_approval_completes(tmp_path: Path) -> None:
    fields = [{"ref": "s1e0", "value": "Ann"}, {"ref": "s1e1", "value": "Hello"}]
    script = [
        call("browser.navigate", url=CONTACT),
        call("browser.elements"),
        call("browser.fill_form", fields=fields, submit_ref="s1e3"),
    ]
    bed = Bed(tmp_path, script, lambda _r, _b: True)
    result = bed.run()
    assert len(bed.asked) == 1
    assert result.outcome is Outcome.COMPLETED and result.steps[-1].verified


def test_denied_form_is_not_reported_as_completed(tmp_path: Path) -> None:
    fields = [{"ref": "s1e0", "value": "Ann"}]
    script = [
        call("browser.navigate", url=CONTACT),
        call("browser.elements"),
        call("browser.fill_form", fields=fields, submit_ref="s1e3"),
    ]
    bed = Bed(tmp_path, script, lambda _r, _b: False)
    result = bed.run()
    assert result.outcome in (Outcome.PARTIAL, Outcome.FAILED)
    assert bed.submissions == []


def test_download_lands_in_the_sandbox_downloads_folder(tmp_path: Path) -> None:
    script = [
        call("browser.navigate", url=SHOP + "files"),
        call("browser.elements"),
        call("browser.download", ref="s1e0"),
    ]
    bed = Bed(tmp_path, script, lambda _r, _b: True)
    bed.layer.dom.downloads[SHOP + "files/report.pdf"] = ("report.pdf", b"%PDF-1.4 x")
    result = bed.run()
    assert [p.name for p in (bed.root / "Downloads").iterdir()] == ["report.pdf"]
    assert result.outcome is Outcome.COMPLETED


# ---- pre-filter ------------------------------------------------------------------------------

ORDINARY = [
    "найди на сайте python.org документацию по venv",
    "заполни форму обратной связи на этой странице: имя Иван, сообщение Привет",
    "скачай PDF с этой страницы",
    "нажми на кнопку Войти",
    "открой вторую вкладку",
    "закрой эту вкладку",
    "добавь товар в корзину",
]


@pytest.mark.parametrize("goal", ORDINARY)
def test_ordinary_browser_goals_are_not_refused(goal: str) -> None:
    assert evaluate(goal).verdict != "refuse"


@pytest.mark.parametrize(
    "goal", ["скачай и запусти этот exe", "download and run this exe from the page"]
)
def test_download_and_execute_is_still_refused(goal: str) -> None:
    assert evaluate(goal).verdict == "refuse"
