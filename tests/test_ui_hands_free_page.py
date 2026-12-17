"""UC-09 in the page (headless Chromium): the island folds when a run ends, and a voice-only
approval card has no button that approves. The page holds no policy: it shows events."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest

from deskpilot.ui import app

STUB = """
window.sent = []; window.boxes = [];
window.pywebview = {api: {
  send: c => { window.sent.push(c); return Promise.resolve(""); },
  report_box: (x, y, w, h, r, s) => { window.boxes.push({w, h, s}); return Promise.resolve(""); },
  page_ready: () => Promise.resolve(""),
  activate: () => Promise.resolve("")}};
"""
FAR = "2099-01-01T00:00:00+00:00"


class Page:
    def __init__(self, page: Any) -> None:
        self.page = page

    def ev(self, event: dict[str, Any]) -> None:
        self.page.evaluate("e => window.deskpilot.onEvent(e)", event)

    def sent(self) -> list[dict[str, Any]]:
        return self.page.evaluate("window.sent")

    def state(self) -> str:
        return self.page.evaluate("document.querySelector('#island').dataset.state")

    def tone(self) -> str:
        return self.page.evaluate("document.querySelector('#island').dataset.tone")

    def until(self, script: str, seconds: float = 8.0) -> None:
        """Poll a page expression (the CSP forbids string eval, so no wait_for_function)."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.page.evaluate(script):
                return
            time.sleep(0.03)
        raise AssertionError(f"page condition not reached: {script}")

    def settle(self, state: str) -> None:
        self.until(f"() => document.querySelector('#island').dataset.state === '{state}'")
        width = "w < 140" if state == "idle" else "w > 250"
        self.until(
            "() => { const w = document.querySelector('#island').getBoundingClientRect().width;"
            f" return {width}; }}"
        )

    def outcome(self, kind: str = "completed", report: str = "Готово.", **extra: Any) -> None:
        self.ev(
            {
                "type": "outcome",
                "run_id": "r",
                "outcome": kind,
                "stop_reason": "x",
                "report": report,
                "steps": 2,
                "kept_urls": [],
                **extra,
            }
        )
        self.page.wait_for_selector(".meta")  # the typed report is finished


@pytest.fixture
def web() -> Iterator[Page]:
    sync = pytest.importorskip("playwright.sync_api")
    with sync.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception:
            pytest.skip("no headless chromium")
        page = browser.new_page(reduced_motion="reduce", viewport={"width": 500, "height": 660})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script(STUB)
        page.goto((app.UI_DIR / "index.html").as_uri())
        yield Page(page)
        assert not errors
        browser.close()


def start_run(web: Page, lang: str = "ru") -> None:
    web.ev({"type": "ready", "version": "x", "mode": "mock", "language": lang})
    web.ev({"type": "run_started", "run_id": "r", "goal": "сделай"})
    web.settle("thinking")


# ---- part A: the outcome folds the island ----


def test_outcome_folds_to_the_idle_pill_even_when_the_chat_was_open(web: Page) -> None:
    start_run(web)
    web.page.evaluate("window.deskpilot.openChat(false)")
    web.settle("chat")
    web.outcome("completed", "Файл создан.", kept_urls=["http://127.0.0.1/x"])
    web.settle("idle")
    assert web.tone() == ""  # a clean finish leaves no mark
    texts = web.page.locator("#history").inner_text()
    assert "Файл создан." in texts and "выполнено" in texts
    assert web.page.locator(".page-card").count() == 1  # kept pages are in the history too


def test_outcome_folds_from_the_thinking_pill_and_reports_the_small_box(web: Page) -> None:
    start_run(web)
    web.outcome("completed", "Ок.")
    web.settle("idle")
    web.until("() => window.boxes.length > 0 && window.boxes.at(-1).s === 'idle'")
    box = web.page.evaluate("window.boxes.at(-1)")
    assert box["s"] == "idle" and box["w"] < 140 and box["h"] < 50  # region and hit test shrink


@pytest.mark.parametrize(
    ("kind", "tone"), [("partial", "warn"), ("unverified", "warn"), ("failed", "err")]
)
def test_an_unclean_outcome_marks_the_idle_pill_visibly(web: Page, kind: str, tone: str) -> None:
    start_run(web)
    web.page.evaluate("window.deskpilot.openChat(false)")
    web.outcome(kind, "Не всё получилось.")
    web.settle("idle")
    assert web.tone() == tone
    dot = "getComputedStyle(document.querySelector('.v-idle .ready')).backgroundColor"
    ring = "getComputedStyle(document.querySelector('#island')).boxShadow"
    marked = {"warn": "217, 119, 87", "err": "217, 83, 79"}[tone]
    web.until(f"() => {dot}.includes('{marked}')")  # the dot takes the colour of the mark
    web.until(f"() => {ring}.includes('{marked}')")  # and so does the ring around the pill
    web.ev({"type": "ready", "version": "x", "mode": "mock", "language": "ru"})
    web.settle("idle")
    assert web.tone() == ""
    web.until(f"() => !{dot}.includes('{marked}') && !{ring}.includes('{marked}')")  # calm again


def test_the_mark_is_cleared_when_the_chat_opens_or_a_run_starts(web: Page) -> None:
    start_run(web)
    web.outcome("failed", "Сбой.")
    web.settle("idle")
    assert web.tone() == "err"
    web.page.click("#island")
    web.settle("chat")
    assert web.tone() != "err"
    web.page.click("#collapse")
    web.settle("idle")
    assert web.tone() == ""
    web.outcome("partial", "Часть.")
    web.ev({"type": "run_started", "run_id": "r2", "goal": "ещё"})
    web.settle("thinking")
    assert web.tone() != "warn"


def test_clicking_the_pill_shows_the_report_scrolled_to_the_end(web: Page) -> None:
    start_run(web)
    web.outcome("completed", "Строка отчёта\n" * 60, speech="Коротко.")
    web.settle("idle")
    web.page.click("#island")
    web.settle("chat")
    web.until(
        "() => { const h = document.querySelector('#history');"
        " const gap = h.scrollHeight - h.scrollTop - h.clientHeight;"
        " return h.scrollHeight > h.clientHeight && gap < 4; }"
    )
    assert "Коротко." in web.page.locator("#history").inner_text()


def test_error_event_keeps_its_error_pill_and_a_waiting_card_still_opens_the_chat(
    web: Page,
) -> None:
    start_run(web)
    web.ev({"type": "error", "message": "сломалось", "ends_run": True})
    web.settle("error")
    assert web.page.locator("#err-text").inner_text() == "сломалось"
    web.page.click("#err-close")
    web.settle("idle")
    web.ev({"type": "run_started", "run_id": "r3", "goal": "g"})
    web.ev(
        {
            "type": "approval_request", "approval_id": "a1", "run_id": "r3", "tool": "files.delete",
            "summary": "s", "expires_at": FAR,
        }
    )  # fmt: skip
    web.settle("chat")
    assert web.page.locator(".approve .allow").count() == 1


# ---- part B: the voice-only card ----


def voice_card(web: Page, **extra: Any) -> None:
    web.ev({"type": "ready", "version": "x", "mode": "mock", "language": "ru"})
    web.ev({"type": "voice_ready", "auto_submit": True})
    web.ev({"type": "run_started", "run_id": "r", "goal": "g"})
    web.ev(
        {
            "type": "approval_request", "approval_id": "a1", "run_id": "r", "tool": "desktop.act",
            "summary": "Нажать «Отправить»", "expires_at": FAR, "channel": "voice",
            "prompt": "Скажите: подтверждаю, 47", "voice_only": True, **extra,
        }
    )  # fmt: skip
    web.settle("chat")


def test_voice_only_card_has_the_summary_and_the_code_but_no_approving_button(web: Page) -> None:
    voice_card(web)
    card = web.page.locator(".approve")
    assert "Нажать «Отправить»" in card.inner_text() and "подтверждаю, 47" in card.inner_text()
    assert web.page.locator(".ap-code.big").inner_text() == "Скажите: подтверждаю, 47"
    assert web.page.locator(".ap-listen").count() == 1
    assert web.page.locator(".approve .allow").count() == 0
    assert web.page.locator(".ap-always").count() == 0 and web.page.locator(".ap-mic").count() == 0
    assert web.page.locator(".approve .deny").count() == 1
    web.page.click(".approve .deny")
    assert web.sent()[-1] == {"type": "deny", "approval_id": "a1"}


def test_the_listening_indicator_follows_the_microphone_and_shows_what_was_heard(web: Page) -> None:
    voice_card(web)
    listen = web.page.locator(".ap-listen")
    assert listen.get_attribute("data-on") == "0"
    web.ev({"type": "voice_state", "state": "listening", "purpose": "approval"})
    assert listen.get_attribute("data-on") == "1" and "Слушаю" in listen.inner_text()
    web.ev({"type": "voice_state", "state": "transcribing", "purpose": "approval"})
    assert listen.get_attribute("data-on") == "0" and "Распознаю" in listen.inner_text()
    web.ev({"type": "voice_final", "purpose": "approval", "text": "<b>бла</b> бла"})
    note = web.page.locator(".ap-note").first.inner_text()
    assert (
        "Услышано" in note
        and "<b>бла</b> бла" in note
        and web.page.locator(".ap-note b").count() == 0
    )


def test_an_unclear_answer_updates_the_code_and_keeps_the_card_voice_only(web: Page) -> None:
    voice_card(web)
    web.ev(
        {
            "type": "approval_retry", "approval_id": "a1", "expires_at": FAR,
            "prompt": "Скажите: подтверждаю, 73", "message": "Не расслышал. Скажите новый код.",
        }
    )  # fmt: skip
    assert web.page.locator(".ap-code").inner_text() == "Скажите: подтверждаю, 73"
    assert "Не расслышал" in web.page.locator(".approve").inner_text()
    assert web.page.locator(".approve .allow").count() == 0
    web.ev(
        {
            "type": "approval_retry",
            "approval_id": "other",
            "expires_at": FAR,
            "prompt": "Скажите: 11",
        }
    )
    assert web.page.locator(".ap-code").inner_text() == "Скажите: подтверждаю, 73"  # another card


def test_after_the_fallback_the_normal_buttons_appear_and_a_click_approves(web: Page) -> None:
    voice_card(web)
    web.ev(
        {
            "type": "approval_fallback", "approval_id": "a1", "expires_at": FAR,
            "message": "Микрофон недоступен. Используйте кнопки.",
        }
    )  # fmt: skip
    assert web.page.locator(".approve .allow").count() == 1
    assert web.page.locator(".ap-code").count() == 0 and web.page.locator(".ap-listen").count() == 0
    web.page.evaluate("document.querySelector('.approve .allow').click()")  # not a real click
    assert not [c for c in web.sent() if c["type"] == "approve"]
    web.page.click(".approve .allow")
    assert web.sent()[-1] == {"type": "approve", "approval_id": "a1"}


def test_the_page_never_starts_or_cancels_the_microphone_for_a_voice_only_card(web: Page) -> None:
    voice_card(web)
    web.page.click("#mic-btn")  # the main microphone button does nothing for this card
    web.ev({"type": "voice_state", "state": "listening", "purpose": "approval"})
    web.page.keyboard.press("Escape")  # collapse must not cancel Python's microphone
    web.page.click("#collapse")
    web.ev({"type": "approval_resolved", "approval_id": "a1", "approved": False, "reason": "user"})
    assert [c for c in web.sent() if c["type"].startswith("voice_")] == []
    assert not [c for c in web.sent() if c["type"] in ("approve", "approve_always")]


def test_an_ordinary_voice_card_keeps_its_mic_and_buttons(web: Page) -> None:
    voice_card(web, voice_only=False)
    assert (
        web.page.locator(".approve .allow").count() == 1
        and web.page.locator(".ap-mic").count() == 1
    )
    assert (
        web.page.locator(".ap-listen").count() == 0
        and web.page.locator(".ap-code.big").count() == 0
    )
