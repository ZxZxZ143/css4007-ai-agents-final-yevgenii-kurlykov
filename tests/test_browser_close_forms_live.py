"""BR-08 on real headless Chromium: closing the browser, and checkboxes and radios in fill_form.

Skipped when Chromium is not installed. Loopback sites only, a temporary profile directory or a
fresh managed context, no visible window, no real profile, no network.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from browser_site import Site, serve_pair
from test_browser_live import Rig, _chromium_available, _error, ok, posts

from deskpilot.adapters.browser import PlaywrightLayer
from deskpilot.adapters.browser_session import (
    ProfileLayer,
    ProfileSession,
    launch_playwright,
    profile_locked,
)
from deskpilot.adapters.system import checked_http_url

pytestmark = pytest.mark.skipif(not _chromium_available(), reason="Chromium is not installed")


def _loopback(url: str) -> str:
    return checked_http_url(url, allow_loopback=True)


@pytest.fixture(scope="module")
def sites() -> Iterator[tuple[Site, Site]]:
    with serve_pair() as pair:
        yield pair


@pytest.fixture
def layer() -> Iterator[PlaywrightLayer]:
    managed = PlaywrightLayer(headless=True, allow_loopback=True)
    yield managed
    managed.close()


# ---- browser.close -----------------------------------------------------------------------------


def test_managed_browser_closes_and_a_later_navigation_starts_it_again(
    sites: Any, layer: PlaywrightLayer, tmp_path: Path
) -> None:
    site, _ = sites
    rig = Rig(tmp_path, layer, site)
    rig.go("/search.html")
    assert layer.tab_count() == 1
    out = ok(rig.act("browser.close"))
    assert out.data["closed"] is True and out.verify is not None and out.verify.ok
    assert "1 open tab" in rig.asked[0].summary and layer.tab_count() == 0
    assert layer._pw is None and layer._page is None
    again = ok(rig.act("browser.close"))  # nothing is open: nothing happens, nothing starts
    assert again.data["was_open"] is False and layer._pw is None
    rig.go("/search.html")
    assert layer.tab_count() == 1


def test_profile_window_closes_with_hand_opened_tabs_and_keeps_the_sign_in(
    sites: Any, tmp_path: Path
) -> None:
    site, _ = sites
    profile = tmp_path / "temporary-profile"
    session = ProfileSession(
        profile_dir=profile,
        channel="chromium",
        headless=True,
        allow_loopback=True,
        launcher=launch_playwright,
    )
    layer = ProfileLayer(session, _loopback)
    try:
        rig = Rig(tmp_path, layer, site)  # type: ignore[arg-type]
        rig.go("/search.html")
        session.submit(
            lambda page: page.evaluate("document.cookie = 'login=yes; max-age=3600; path=/'"), 30
        )
        session.submit(lambda page: page.context.new_page(), 30)  # a tab opened by hand
        assert layer.tab_count() == 2
        out = ok(rig.act("browser.close"))
        assert out.data["tabs"] == 2 and out.data["closed"] is True
        assert out.verify is not None and out.verify.ok
        assert "2 open tabs" in rig.asked[0].summary
        assert layer.tab_count() == 0 and session._thread is None
        assert not profile_locked(profile)
        rig.go("/search.html")  # the same profile starts again
        assert session.submit(lambda page: page.evaluate("document.cookie"), 30) == "login=yes"
        assert layer.tab_count() == 1
    finally:
        session.close()


# ---- fill_form: checkboxes and radio buttons ---------------------------------------------------


def pizza(rig: Rig) -> dict[str, str]:
    rig.go("/formpizza.html")
    return rig.elements()


def test_pizza_form_sets_radio_and_checkboxes_under_one_approval(
    sites: Any, layer: PlaywrightLayer, tmp_path: Path
) -> None:
    site, _ = sites
    rig = Rig(tmp_path, layer, site, goal_path="/formpizza.html")
    refs = pizza(rig)
    before = len(posts(site))
    out = ok(
        rig.act(
            "browser.fill_form",
            fields=[
                {"ref": refs["Customer name"], "value": "Ann"},
                {"ref": refs["Medium"], "value": "on"},
                {"ref": refs["Bacon"], "value": "on"},
                {"ref": refs["Extra cheese"], "value": "on"},  # already checked: not toggled
            ],
            submit_ref=refs["Submit order"],
        )
    )
    assert len(rig.asked) == 1 and out.data["navigated"] is True
    summary = rig.asked[0].summary
    assert "«Bacon» = on" in summary and "«Medium» = on" in summary
    assert posts(site)[before:] == [
        ("POST", "/order", "custname=Ann&size=medium&topping=bacon&topping=cheese")
    ]


def test_a_checked_state_that_is_right_is_not_toggled_and_a_radio_unsets_its_group(
    sites: Any, layer: PlaywrightLayer, tmp_path: Path
) -> None:
    site, _ = sites
    rig = Rig(tmp_path, layer, site, goal_path="/formpizza.html")
    refs = pizza(rig)
    ok(rig.act("browser.fill_form", fields=[{"ref": refs["Small"], "value": "on"}]))
    refs = rig.elements()
    ok(
        rig.act(
            "browser.fill_form",
            fields=[
                {"ref": refs["Medium"], "value": "on"},
                {"ref": refs["Extra cheese"], "value": "on"},
                {"ref": refs["Bacon"], "value": "off"},
            ],
        )
    )
    page = layer._page
    assert page.is_checked("input[value=medium]") and not page.is_checked("input[value=small]")
    assert page.is_checked("#cheese") and not page.is_checked("#bacon")
    assert page.inner_text("#log") == ""  # no change event: nothing was toggled needlessly


def test_two_radios_of_one_group_are_refused_before_any_approval(
    sites: Any, layer: PlaywrightLayer, tmp_path: Path
) -> None:
    from deskpilot.adapters import ToolError

    site, _ = sites
    rig = Rig(tmp_path, layer, site, goal_path="/formpizza.html")
    refs = pizza(rig)
    with pytest.raises(ToolError):
        rig.act(
            "browser.fill_form",
            fields=[{"ref": refs["Small"], "value": "on"}, {"ref": refs["Medium"], "value": "on"}],
        )
    assert rig.asked == []


@pytest.mark.parametrize(
    ("mode", "fields"),
    [
        ("flip", [("Option B", "off"), ("Option A", "on")]),  # A's handler checks B
        ("text", [("Option A", "on"), ("Customer name", "Ann")]),  # typing unchecks A
        ("action", [("Option A", "on")]),  # A's handler points the form at another site
        ("label", [("Option A", "on")]),  # A's handler relabels the submit button
    ],
)
def test_a_page_handler_that_changes_the_form_stops_the_submit(
    sites: Any, layer: PlaywrightLayer, tmp_path: Path, mode: str, fields: list[tuple[str, str]]
) -> None:
    site, other = sites
    path = f"/formflip.html?mode={mode}"
    rig = Rig(tmp_path, layer, site, goal_path=path)
    rig.go(path)
    refs = rig.elements()
    before, elsewhere = len(posts(site)), len(other.requests)
    out = rig.act(
        "browser.fill_form",
        fields=[{"ref": refs[label], "value": value} for label, value in fields],
        submit_ref=refs["Submit order"],
    )
    assert "filled but nothing was sent" in _error(out)
    assert len(posts(site)) == before and len(other.requests) == elsewhere
