"""BR-08: browser.close, and checkboxes and radio buttons in browser.fill_form (offline)."""

from __future__ import annotations

import copy
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_browser_actions import Bed, call, tools_of
from test_browser_session import FakeLauncher, make

from deskpilot.adapters import ToolError, ToolOutcome, browser_session
from deskpilot.adapters.base import ToolContext
from deskpilot.adapters.browser import (
    MockBrowserLayer,
    NoArgs,
    PlaywrightLayer,
    bind_mode,
    register_browser_tools,
)
from deskpilot.adapters.browser_actions import note_outcome
from deskpilot.adapters.browser_policy import Reason, Verdict
from deskpilot.adapters.browser_session import ProfileLayer
from deskpilot.adapters.registry import ToolRegistry
from deskpilot.agent import build_deps
from deskpilot.agent.deps import WebHooks
from deskpilot.agent.graph import SUPERSEDED
from deskpilot.agent.prompts import system_prompt
from deskpilot.agent.session import SessionStore
from deskpilot.cache import NEVER_CACHED_TOOLS, RecipeCache
from deskpilot.policy import ApprovalRequest, PathPolicy, RiskClass
from deskpilot.policy import Verdict as GateVerdict
from deskpilot.settings import Settings
from deskpilot.trace import Outcome

SHOP = "https://shop.example/"
PIZZA = SHOP + "pizza"
PIZZA_HTML = (
    '<title>Pizza</title><form action="/order" method="post">'
    '<label for="n">Customer name</label><input id="n" name="custname" type="text">'
    '<label><input type="radio" name="size" value="small"> Small</label>'
    '<label><input type="radio" name="size" value="medium"> Medium</label>'
    '<label><input type="checkbox" name="bacon" value="yes"> Bacon</label>'
    '<label><input type="checkbox" name="cheese" value="yes" checked> Extra cheese</label>'
    '<label><input type="checkbox" name="agree" value="1">'
    "I agree to subscribe to the newsletter</label>"
    '<div role="checkbox" aria-checked="false" id="fake">Custom toggle</div>'
    '<button type="submit">Submit order</button></form>'
)
# refs after one browser.elements: name, small, medium, bacon, cheese, agree, fake, submit
NAME, SMALL, MEDIUM, BACON, CHEESE, AGREE, FAKE, SEND = (f"s1e{i}" for i in range(8))


class Rig:
    """Tools through the real registry, gate and approvals on the mock layer; approvals recorded."""

    def __init__(self, tmp_path: Path, *, approve: bool = True, settings: Settings | None = None):
        root = tmp_path / "sandbox"
        root.mkdir()
        self.settings = settings or Settings(allowed_roots=(root,), sandbox_dir=root, language="en")
        self.layer = MockBrowserLayer(
            {PIZZA: (200, PIZZA_HTML), SHOP: (200, "<title>Shop</title>")}
        )
        self.asked: list[ApprovalRequest] = []
        self.approve = approve
        self.deps = build_deps(
            self.settings,
            "look at shop.example",
            chat_factory=lambda _id: None,  # type: ignore[arg-type,return-value]
            trace_path=tmp_path / "trace.jsonl",
            web=WebHooks(browser_layer=self.layer),
        )

    def act(self, tool: str, **args: Any) -> ToolOutcome | Any:
        deps = self.deps
        action = deps.registry.build_action(deps.run_id, tool, args)
        decision = deps.gate.evaluate(action)
        approval_id = None
        if decision.verdict is GateVerdict.NEEDS_APPROVAL:
            request = deps.gate.request_approval(action, decision)
            self.asked.append(request)
            deps.approvals.resolve_text(request.approval_id, self.approve)
            if not self.approve:
                return decision
            approval_id = request.approval_id
        elif decision.verdict is GateVerdict.DENY:
            return decision
        permit = deps.gate.authorize(action, approval_id=approval_id)
        outcome = deps.registry.dispatch(action, permit, deps.ctx)
        note_outcome(deps.taint, tool, outcome)
        return outcome

    def open_pizza(self) -> None:
        assert self.act("browser.navigate", url=PIZZA).ok
        assert self.act("browser.elements").ok

    def tools(self) -> Any:
        return self.deps.registry.get("browser.close").summary.__self__  # type: ignore[union-attr]


def refused(rig: Rig, **args: Any) -> ToolError:
    """The call is invalid: the tool registry refuses it before the gate and any approval."""
    with pytest.raises(ToolError) as exc:
        rig.act("browser.fill_form", **args)
    assert rig.asked == []
    return exc.value


# ---- browser.close: contract -------------------------------------------------------------


def test_close_is_modify_without_arguments_and_never_cached(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    spec = rig.deps.registry.get("browser.close")
    assert spec is not None and spec.risk is RiskClass.MODIFY
    assert spec.args_model is NoArgs and spec.untrusted_fields == frozenset()
    with pytest.raises(ToolError):
        rig.deps.registry.build_action(rig.deps.run_id, "browser.close", {"all": True})
    assert "browser.close" in NEVER_CACHED_TOOLS


def test_close_needs_approval_and_the_text_tells_what_is_lost(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.open_pizza()
    rig.layer.new_tab(SHOP, lambda url: url)
    out = rig.act("browser.close")
    assert out.ok and out.data["closed"] is True and out.data["tabs"] == 2
    assert out.verify is not None and out.verify.ok
    text = rig.asked[0].summary
    assert "DeskPilot browser window" in text and "2 open tabs" in text
    assert "Unsaved input" in text and "Your own Chrome is not touched" in text
    assert rig.layer.tab_count() == 0 and rig.layer.current() is None


def test_close_that_is_denied_closes_nothing(tmp_path: Path) -> None:
    rig = Rig(tmp_path, approve=False)
    rig.open_pizza()
    rig.act("browser.close")
    assert len(rig.asked) == 1 and rig.layer.tab_count() == 1


def test_close_without_a_browser_does_nothing_and_says_so(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    out = rig.act("browser.close")
    assert out.ok and out.data["was_open"] is False and out.data["closed"] is True
    assert "no browser is open" in rig.asked[0].summary
    assert "nothing done" in out.data["detail"] and out.verify is not None and out.verify.ok
    assert rig.layer.tab_count() == 0


def test_close_clears_refs_links_and_current_url_but_not_the_egress_state(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.act("browser.navigate", url=SHOP)
    rig.act("browser.links")
    rig.act("browser.elements")
    tools = rig.tools()
    assert tools.snapshot is not None and tools.current_url
    taint = copy.deepcopy(vars(tools.taint))
    assert rig.act("browser.close").ok
    assert tools.snapshot is None and tools.current_url == "" and tools._links is None
    assert vars(tools.taint) == taint
    with pytest.raises(ToolError) as stale:
        rig.act("browser.click", ref="s1e0")
    assert stale.value.kind == "not_found"


def test_unverified_close_is_reported_not_ok(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.open_pizza()
    rig.layer.close_browser = lambda: False  # type: ignore[method-assign]
    out = rig.act("browser.close")
    assert out.ok and out.data["closed"] is False
    assert out.verify is not None and not out.verify.ok


def test_a_later_navigation_starts_the_browser_again(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.open_pizza()
    rig.act("browser.close")
    assert rig.act("browser.navigate", url=SHOP).ok and rig.layer.tab_count() == 1


# ---- browser.close in the graph --------------------------------------------------------------


def test_close_the_browser_completes_with_one_approval_and_stubs_old_listings(
    tmp_path: Path,
) -> None:
    bed = Bed(
        tmp_path,
        [call("browser.navigate", url=PIZZA), call("browser.elements"), call("browser.close")],
        lambda _r, _b: True,
        goal="закрой окно браузера",
    )
    bed.layer.pages[PIZZA] = (200, PIZZA_HTML)
    result = bed.run()
    assert result.outcome is Outcome.COMPLETED and len(bed.asked) == 1
    assert tools_of(result) == ["browser.navigate", "browser.elements", "browser.close"]
    assert result.steps[-1].verified and bed.layer.tab_count() == 0
    last = "\n".join(str(m.content) for m in bed.chats.fast.received[-1])
    assert SUPERSEDED in last and "s1e3 checkbox" not in last


def test_denied_close_does_not_end_completed(tmp_path: Path) -> None:
    bed = Bed(
        tmp_path,
        [call("browser.navigate", url=PIZZA), call("browser.close")],
        lambda _r, _b: False,
        goal="закрой окно браузера",
    )
    bed.layer.pages[PIZZA] = (200, PIZZA_HTML)
    result = bed.run()
    assert result.outcome in (Outcome.PARTIAL, Outcome.FAILED)
    assert bed.layer.tab_count() == 1


def test_a_close_run_is_not_stored_for_replay(tmp_path: Path) -> None:
    cache = RecipeCache(tmp_path / "c.json", ttl_s=1000.0, max_entries=10)
    bed = Bed(tmp_path, [call("browser.close")], lambda _r, _b: True, goal="закрой окно браузера")
    deps = build_deps(
        bed.settings, bed.goal, chat_factory=bed.chats, trace_path=tmp_path / "t.jsonl",
        cache=cache, approver=bed.approver, web=WebHooks(browser_layer=bed.layer),
    )  # fmt: skip
    from deskpilot.agent import run_goal

    assert run_goal(bed.goal, deps).outcome is Outcome.COMPLETED
    assert len(cache) == 0


# ---- browser.close on the profile layer (fake launcher) ------------------------------------------


def _profile_rig(tmp_path: Path) -> tuple[ToolRegistry, Any, FakeLauncher, Any]:
    session, launcher = make(tmp_path)
    layer = ProfileLayer(session, lambda url: url)
    registry = ToolRegistry()
    tools = register_browser_tools(registry, real_layer=layer)
    bind_mode(registry, "real")
    root = tmp_path / "root"
    root.mkdir()
    ctx = ToolContext(
        run_id="r",
        settings=Settings(allowed_roots=(root,)),
        path_policy=PathPolicy([root], settings_dir=tmp_path / "settings"),
        mode="real",
    )
    return registry, tools, launcher, (session, layer, ctx)


def test_risk_and_summary_never_start_a_browser(tmp_path: Path) -> None:
    registry, _, launcher, (session, layer, _) = _profile_rig(tmp_path)
    try:
        action = registry.build_action("r", "browser.close", {})
        assert action.risk_class is RiskClass.MODIFY and "no browser is open" in action.summary
        assert layer.tab_count() == 0 and session.shutdown() is True
        assert launcher.calls == []
    finally:
        session.close()


def test_closing_the_window_takes_hand_opened_tabs_and_a_later_open_restarts(
    tmp_path: Path,
) -> None:
    registry, tools, launcher, (session, layer, ctx) = _profile_rig(tmp_path)
    try:
        layer.goto("https://site.example/a", lambda url: url)
        session.submit(lambda _page: launcher.contexts[0].new_page())  # opened by hand
        assert layer.tab_count() == 2
        assert "2 open tabs" in registry.build_action("r", "browser.close", {}).summary
        result = tools.close_browser(NoArgs(), ctx)
        assert (result.was_open, result.tabs, result.closed) == (True, 2, True)
        assert launcher.contexts[0].closed >= 1 and layer.tab_count() == 0
        assert len(launcher.calls) == 1
        layer.goto("https://site.example/b", lambda url: url)  # same profile directory again
        assert len(launcher.calls) == 2 and launcher.calls[0][0] == launcher.calls[1][0]
        assert layer.tab_count() == 1
    finally:
        session.close()


def test_close_when_the_user_already_closed_the_window_is_nothing_to_do(tmp_path: Path) -> None:
    _, tools, launcher, (session, layer, ctx) = _profile_rig(tmp_path)
    try:
        layer.goto("https://site.example/a", lambda url: url)
        launcher.contexts[0].kill()
        assert layer.tab_count() == 0
        assert tools.close_browser(NoArgs(), ctx).was_open is False
    finally:
        session.close()


def test_managed_layer_closes_the_same_way_without_starting_anything() -> None:
    layer = PlaywrightLayer()
    assert layer.tab_count() == 0 and layer.close_browser() is True


# ---- session history ------------------------------------------------------------------------


def step(tool: str, args: dict[str, Any], *, verified: bool = True) -> Any:
    return SimpleNamespace(tool=tool, args=args, ok=True, tainted=False, verified=verified)


def result_of(*steps: Any) -> Any:
    return SimpleNamespace(
        outcome=Outcome.COMPLETED, stop_reason="finished", steps=list(steps), summary="done"
    )


OPEN = step("browser.navigate", {"url": "https://shop.example/x"})
CLOSE = step("browser.close", {})


def test_history_no_longer_says_a_page_is_open_after_close(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s.json")
    store.append(result_of(OPEN), "открой", browser_open=True)
    assert "has a page open (shop.example)" in store.history_text()
    store.append(result_of(CLOSE), "закрой браузер", browser_open=True)
    assert "DeskPilot browser has a page open" not in store.history_text()
    store.append(result_of(OPEN), "открой снова", browser_open=True)
    assert "has a page open (shop.example)" in store.history_text()


def test_history_after_close_and_reopen_in_one_run_says_open(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s.json")
    store.append(result_of(OPEN, CLOSE, OPEN), "g", browser_open=True)
    assert "has a page open (shop.example)" in store.history_text()
    store.clear()
    store.append(result_of(OPEN, CLOSE), "g", browser_open=True)
    assert "DeskPilot browser has a page open" not in store.history_text()


def test_history_keeps_saying_open_when_the_close_was_not_verified(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s.json")
    store.append(result_of(OPEN), "g", browser_open=True)
    store.append(result_of(step("browser.close", {}, verified=False)), "h", browser_open=True)
    assert "has a page open" in store.history_text()


# ---- prompt ----------------------------------------------------------------------------------


def test_prompt_mentions_close_and_checkboxes_within_the_limit(tmp_path: Path) -> None:
    root = tmp_path / "sandbox"
    root.mkdir()
    text = system_prompt("ru", Settings(allowed_roots=(root,)))
    assert "browser.close" in text and "checkboxes" in text and "radio" in text
    assert len(text) <= 4400


# ---- fill_form: checkboxes and radio buttons -------------------------------------------------


def fields(*pairs: tuple[str, str]) -> list[dict[str, str]]:
    return [{"ref": ref, "value": value} for ref, value in pairs]


def test_form_with_text_radio_and_checkboxes_takes_one_approval(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.open_pizza()
    out = rig.act(
        "browser.fill_form",
        fields=fields((NAME, "Ann"), (MEDIUM, "on"), (BACON, "on"), (CHEESE, "off")),
        submit_ref=SEND,
    )
    assert out.ok and len(rig.asked) == 1
    text = rig.asked[0].summary
    for part in ("«Bacon» = on", "«Medium» = on", "«Extra cheese» = off", '"Ann"'):
        assert part in text
    assert rig.layer.dom.submissions[-1].fields == {
        "custname": "Ann",
        "size": "medium",
        "bacon": "yes",
    }


def test_setting_a_radio_unsets_its_group_and_a_right_state_is_left_alone(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.open_pizza()
    assert rig.act("browser.fill_form", fields=fields((SMALL, "on"))).ok
    rig.act("browser.elements")
    assert rig.act("browser.fill_form", fields=fields(("s2e2", "on"), ("s2e4", "on"))).ok
    state = {e["label"]: e["state"] for e in rig.act("browser.elements").data["elements"]}
    assert "unchecked" in state["Small"] and state["Medium"] == "checked"
    assert state["Extra cheese"] == "checked"  # was checked: stays checked


@pytest.mark.parametrize(
    ("ref", "value"),
    [(SMALL, "off"), (MEDIUM, "yes"), (BACON, "true"), (BACON, ""), (CHEESE, "ON"), (BACON, "1")],
)
def test_other_values_are_invalid_args(tmp_path: Path, ref: str, value: str) -> None:
    rig = Rig(tmp_path)
    rig.open_pizza()
    assert refused(rig, fields=fields((ref, value))).kind == "invalid_args"


def test_a_custom_toggle_is_not_a_form_control(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.open_pizza()
    assert refused(rig, fields=fields((FAKE, "on"))).kind == "invalid_args"
    assert rig.act("browser.click", ref=FAKE).ok  # a click is the way (with approval)


def test_two_radios_of_one_group_are_refused(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.open_pizza()
    assert "one group" in refused(rig, fields=fields((SMALL, "on"), (MEDIUM, "on"))).message


def test_a_refused_control_refuses_the_whole_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import deskpilot.adapters.browser_actions as actions

    real = actions.classify_click

    def refuse(info: Any) -> Verdict:
        if info.type == "radio":
            return Verdict(RiskClass.FORBIDDEN, Reason.MALFORMED)
        return real(info)

    monkeypatch.setattr(actions, "classify_click", refuse)
    rig = Rig(tmp_path)
    rig.open_pizza()
    out = rig.act("browser.fill_form", fields=fields((NAME, "Ann"), (MEDIUM, "on")))
    assert out.verdict is GateVerdict.DENY and rig.asked == []
    assert rig.layer.dom.values == {}


def test_consent_wording_stays_visible_in_the_approval(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.open_pizza()
    assert rig.act("browser.fill_form", fields=fields((AGREE, "on"))).ok
    assert "«I agree to subscribe to the newsletter» = on" in rig.asked[0].summary


def test_a_list_too_long_for_the_approval_is_refused_not_cut(tmp_path: Path) -> None:
    html = "".join(
        f'<label><input type="checkbox" name="c{i}"> Topping number {i} with a long name</label>'
        for i in range(10)
    )
    rig = Rig(tmp_path)
    rig.layer.pages[PIZZA] = (200, f'<form action="/o" method="post">{html}</form>')
    rig.open_pizza()
    error = refused(rig, fields=fields(*((f"s1e{i}", "on") for i in range(10))))
    assert "too long to show in the approval" in error.message


def test_the_form_takes_the_maximum_risk_of_its_fields(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.open_pizza()
    action = rig.deps.registry.build_action(
        rig.deps.run_id, "browser.fill_form", {"fields": fields((BACON, "on"))}
    )
    assert action.risk_class is RiskClass.DANGEROUS


def test_pizza_form_in_the_graph_takes_exactly_one_approval(tmp_path: Path) -> None:
    script = [
        call("browser.navigate", url=PIZZA),
        call("browser.elements"),
        call(
            "browser.fill_form",
            fields=fields((NAME, "Ann"), (MEDIUM, "on"), (BACON, "on"), (AGREE, "off")),
            submit_ref=SEND,
        ),
    ]
    bed = Bed(tmp_path, script, lambda _r, _b: True, goal="заказ пиццы на shop.example")
    bed.layer.pages[PIZZA] = (200, PIZZA_HTML)
    result = bed.run()
    assert len(bed.asked) == 1 and result.outcome is Outcome.COMPLETED
    assert result.steps[-1].verified
    assert bed.submissions[-1].fields["size"] == "medium"


def test_a_browser_that_does_not_answer_is_never_reported_as_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(browser_session, "_CLOSE_CALL_S", 0.05)
    session = browser_session.ProfileSession(profile_dir=tmp_path / "profile", headless=True)
    release = threading.Event()
    session._thread = threading.Thread(target=release.wait, daemon=True)  # busy: takes no jobs
    session._thread.start()
    try:
        with pytest.raises(ToolError, match="does not answer"):
            session.tab_count()
    finally:
        release.set()
