"""Policy facts added in review round 1: own form attributes, inline handlers, action wording,
same-document links. Pure functions, no browser."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from deskpilot.adapters.browser_policy import (
    ElementInfo,
    WebTaint,
    classify_click,
    classify_select,
    classify_type,
    is_same_document,
)
from deskpilot.policy.types import RiskClass

READ, DANGEROUS = RiskClass.READ, RiskClass.DANGEROUS
PAGE = "https://shop.example.com/catalog"


def el(**kw: object) -> ElementInfo:
    kw.setdefault("page_url", PAGE)
    return ElementInfo(**kw)  # type: ignore[arg-type]


def search(**kw: object) -> ElementInfo:
    base: dict[str, object] = {
        "tag": "input",
        "type": "search",
        "name_attr": "q",
        "in_form": True,
        "form_method": "get",
        "form_action": "https://shop.example.com/search",
    }
    return el(**{**base, **kw})


def clean() -> WebTaint:
    return WebTaint()


def test_plain_search_form_is_still_free() -> None:
    assert classify_type(search(), "tea", True, clean()).risk is READ


@pytest.mark.parametrize("name", ["text", "s", "q", "query", "search", "k"])
def test_text_and_s_stay_search_names(name: str) -> None:
    assert classify_type(search(name_attr=name), "tea", True, clean()).risk is READ


@pytest.mark.parametrize(
    "action",
    [
        "https://shop.example.com/account/delete",
        "https://shop.example.com/checkout/pay",
        "https://shop.example.com/logout",
    ],
)
def test_typing_into_a_form_with_a_destructive_action_is_dangerous(action: str) -> None:
    assert classify_type(search(form_action=action), "tea", True, clean()).risk is DANGEROUS
    own = search(default_button_formaction=action)
    assert classify_type(own, "tea", True, clean()).risk is DANGEROUS


def test_a_select_in_a_form_with_a_destructive_action_is_dangerous() -> None:
    free = el(tag="select", in_form=True, form_method="get", form_action=PAGE, label="Sort")
    assert classify_select(free).risk is READ
    bad = el(
        tag="select", in_form=True, form_method="get", label="Sort",
        form_action="https://shop.example.com/account/delete",
    )  # fmt: skip
    assert classify_select(bad).risk is DANGEROUS


def test_the_elements_own_form_attributes_count() -> None:
    assert classify_type(search(formmethod="post"), "tea", True, clean()).risk is DANGEROUS
    assert classify_type(search(formtarget="_blank"), "tea", True, clean()).risk is DANGEROUS
    other = search(formaction="https://evil.example.net/collect")
    assert classify_type(other, "tea", True, clean()).risk is DANGEROUS
    assert classify_type(search(formtarget="_self"), "tea", True, clean()).risk is READ


@pytest.mark.parametrize(
    "info",
    [
        el(tag="button", aria_expanded="false", text="Menu"),
        el(tag="summary", text="More details"),
        el(tag="div", role="tab", text="Tab one"),
    ],
)
def test_inline_handler_makes_toggles_tabs_and_summaries_dangerous(info: ElementInfo) -> None:
    assert classify_click(info).risk is READ
    handled = replace(info, inline_handler=True)
    assert classify_click(handled).risk is DANGEROUS


def test_inline_handler_makes_a_select_dangerous() -> None:
    base = el(tag="select", in_form=True, form_method="get", form_action=PAGE, label="Sort")
    assert classify_select(base).risk is READ
    assert classify_select(replace(base, inline_handler=True)).risk is DANGEROUS


@pytest.mark.parametrize(
    ("href", "same"),
    [
        ("", False),  # an empty value is not a URL at all
        (PAGE, True),
        (PAGE + "#", True),
        (PAGE + "#section", True),
        ("https://shop.example.com/catalog?x=1", False),
        ("https://shop.example.com/other", False),
        ("javascript:void(0)", False),
        ("data:text/html,x", False),
    ],
)
def test_same_document_hrefs(href: str, same: bool) -> None:
    assert is_same_document(href, PAGE) is same


def test_a_toggle_link_to_the_same_document_is_still_a_toggle() -> None:
    info = el(tag="a", href=PAGE + "#", aria_expanded="false", text="Menu")
    assert classify_click(info).risk is READ
    away = el(tag="a", href="https://shop.example.com/x", aria_expanded="false", text="Menu")
    assert classify_click(away).risk is DANGEROUS


def test_open_url_in_a_run_shares_the_runs_egress_state(tmp_path: Path) -> None:  # item 1
    from test_agent_graph import make_settings, sandbox

    from deskpilot.agent import build_deps

    deps = build_deps(
        make_settings(sandbox(tmp_path)),
        "open https://example.com/docs for me",
        chat_factory=lambda _id: None,  # type: ignore[arg-type,return-value]
        trace_path=tmp_path / "trace.jsonl",
    )

    def risk(url: str) -> RiskClass:
        return deps.registry.build_action(deps.run_id, "browser.open_url", {"url": url}).risk_class

    assert risk("https://example.com/docs") is READ  # the fast path: the user typed this URL
    deps.taint.note_page("https://news.example.org/")  # a page was read in this run
    assert risk("https://collector.example.net/?q=secret") is DANGEROUS
    assert risk("https://example.com/docs") is READ
    deps.taint.note_private()
    assert risk("https://example.com/other") is DANGEROUS
