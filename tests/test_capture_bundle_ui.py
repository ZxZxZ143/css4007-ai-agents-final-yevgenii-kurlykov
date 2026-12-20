import pytest
from test_ui_click_button import ask
from test_ui_hands_free_page import Page, start_run
from test_ui_hands_free_page import web as web


@pytest.mark.parametrize("language", ["ru", "en"])
@pytest.mark.parametrize("voice", [False, True])
def test_bundle_choice_is_explicit_and_fits(web: Page, language, voice):
    start_run(web, language)
    web.page.set_viewport_size({"width": 320, "height": 600})
    ask(web, voice=voice)
    button = web.page.locator(".ap-capture-bundle")
    assert button.evaluate("e => e.getBoundingClientRect().right <= innerWidth")
    assert "OpenAI" in button.inner_text()
    button.evaluate("e => e.click()")
    assert not any(c["type"] == "select_capture_bundle" for c in web.sent())
    button.click()
    assert web.sent()[-1] == {"type": "select_capture_bundle", "approval_id": "a"}
    web.ev({"type": "capture_bundle_selected", "approval_id": "a"})
    assert button.is_disabled() and web.page.locator(".ap-click-only").is_disabled()
    if voice:
        assert "OpenAI" in button.inner_text()
        assert web.page.locator(".ap-code").inner_text() == "1234"


def test_bundle_stale_and_absent(web: Page):
    start_run(web)
    ask(web, offer=False)
    assert web.page.locator(".ap-capture-bundle").count() == 0
    ask(web, ident="b")
    ask(web, ident="c")
    web.page.locator(".ap-capture-bundle").first.click()
    assert not any(c["type"] == "select_capture_bundle" for c in web.sent())
