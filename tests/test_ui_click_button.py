from __future__ import annotations

import pytest
from test_ui_hands_free_page import FAR, Page, start_run
from test_ui_hands_free_page import web as web


def ask(web: Page, *, voice: bool = False, offer: bool = True, ident: str = "a") -> None:
    web.ev(
        {
            "type": "approval_request",
            "approval_id": ident,
            "tool": "desktop.use",
            "summary": "click",
            "expires_at": FAR,
            "channel": "voice" if voice else "text",
            "voice_only": voice,
            "prompt": "1234",
            "click_only_offer": offer,
        }
    )


@pytest.mark.parametrize("language", ["ru", "en"])
@pytest.mark.parametrize("voice", [False, True])
def test_scoped_click_option(web: Page, language: str, voice: bool) -> None:
    start_run(web, language)
    web.page.set_viewport_size({"width": 320, "height": 600})
    ask(web, voice=voice)
    button = web.page.locator(".ap-click-only")
    assert button.count() == 1
    assert button.evaluate("e => e.getBoundingClientRect().right <= innerWidth")
    button.evaluate("e => e.click()")
    assert not any(c["type"] == "select_click_only" for c in web.sent())
    button.click()
    assert web.sent()[-1] == {"type": "select_click_only", "approval_id": "a"}
    web.ev({"type": "click_only_selected", "approval_id": "a"})
    assert button.is_disabled()
    if voice:
        assert web.page.locator(".ap-code").inner_text() == "1234"
        assert web.page.locator(".deny").count() == 1
        assert web.page.locator(".allow").count() == 0


def test_absent_offer_and_stale_card(web: Page) -> None:
    start_run(web)
    ask(web, offer=False)
    assert web.page.locator(".ap-click-only").count() == 0
    ask(web, ident="b")
    ask(web, ident="c")
    web.page.locator(".ap-click-only").first.click()
    assert not any(c["type"] == "select_click_only" for c in web.sent())
    web.ev({"type": "click_only_selected", "approval_id": "b"})
    assert not web.page.locator(".ap-click-only").last.is_disabled()
