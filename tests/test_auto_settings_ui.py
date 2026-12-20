from pathlib import Path

import pytest


def test_auto_mode_can_be_selected_and_saved():
    sync = pytest.importorskip("playwright.sync_api")
    with sync.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception:
            pytest.skip("no headless chromium")
        page = browser.new_page(viewport={"width": 500, "height": 660})
        page.add_init_script(
            """window.sent=[]; window.pywebview={api:{send:c=>{window.sent.push(c);
            return Promise.resolve('')},
            page_ready:()=>Promise.resolve('')}}"""
        )
        page.goto((Path(__file__).resolve().parents[1] / "ui/app/settings.html").as_uri())
        page.evaluate(
            """() => window.deskpilot.onEvent({type:'settings_state', values:{language:'ru',
            model_id:'x',
            strong_model_id:'x',approvals_modify:'text',approvals_dangerous:'text',
            hotkey:'x',stop_hotkey:'x',wake_phrase:'x',command_timeout_s:30},grants:[],allowed_roots:[],timeout_max_s:120})"""
        )
        page.locator("#approvals_modify").select_option("auto")
        page.locator("#save").click()
        assert (
            page.evaluate(
                "window.sent.find(c => c.type === 'save_settings').values.approvals_modify"
            )
            == "auto"
        )
        assert page.locator("#approvals_dangerous option[value=auto]").count() == 0
        page.evaluate(
            """window.deskpilot.onEvent({type:'settings_state', values:{language:'ru',
            model_id:'x',
            strong_model_id:'x',approvals_modify:'none',approvals_dangerous:'text',
            hotkey:'x',stop_hotkey:'x',wake_phrase:'x',command_timeout_s:30},grants:[],allowed_roots:[],timeout_max_s:120})"""
        )
        assert page.locator("#approvals_modify").input_value() == "none"
        assert page.locator("#approvals_modify option[value=none]").get_attribute("hidden") is None
        page.locator("#save").click()
        assert (
            page.evaluate(
                "window.sent.filter(c => c.type === 'save_settings').at(-1).values.approvals_modify"
            )
            == "none"
        )
        page.locator("#approvals_modify").select_option("text")
        page.locator("#save").click()
        assert (
            page.evaluate(
                "window.sent.filter(c => c.type === 'save_settings').at(-1).values.approvals_modify"
            )
            == "text"
        )
        hint = page.locator("label:has(#approvals_modify) .note")
        assert hint.evaluate("e => e.getBoundingClientRect().right <= innerWidth")
        browser.close()
