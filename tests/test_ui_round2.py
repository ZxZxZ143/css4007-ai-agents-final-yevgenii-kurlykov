"""FX-06/07 round 2: what a card shows is what is saved, honest outcomes, real new dialog."""

from __future__ import annotations

import sys
from typing import Any

import pytest
from test_ui_grants import PHRASE, Env, models_called
from test_ui_session import GOAL

from deskpilot.policy.grant_phrases import PhraseAnalysis
from deskpilot.policy.grants import GrantOffer
from deskpilot.ui import protocol, session
from deskpilot.ui.protocol import (
    ApprovalAsk,
    GrantConfirm,
    GrantDone,
    GrantSave,
    NewDialog,
    NewSession,
    RunOutcome,
    SubmitGoal,
    UiError,
)

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")


def many(monkeypatch: pytest.MonkeyPatch, count: int, remainder: str = "") -> None:
    offers = tuple(GrantOffer(tool="app.close", app=f"app{i}") for i in range(count))
    analysis = PhraseAnalysis(offers=offers, remainder=remainder)
    monkeypatch.setattr(session, "analyze_grant_phrase", lambda goal, settings: analysis)


def test_the_card_shows_every_rule_and_save_stores_exactly_those(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    many(monkeypatch, 42)
    env = Env(tmp_path)
    env.session.handle(SubmitGoal(text=PHRASE))
    confirm = env.sink.wait(GrantConfirm)
    assert len(confirm.rules) == 42 and len(set(confirm.rules)) == 42
    env.session.handle(GrantSave(confirm_id=confirm.confirm_id))
    assert env.sink.wait(GrantDone).count == 42
    env.sink.wait(RunOutcome)
    env.session.close()
    assert len(env.store().list()) == 42


def test_more_rules_than_the_store_holds_save_nothing_and_ask_for_a_narrower_phrase(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    many(monkeypatch, protocol.GRANT_ITEMS_MAX + 1, remainder="make a note n1.txt")
    env = Env(tmp_path)
    env.session.handle(SubmitGoal(text=PHRASE))
    outcome = env.sink.wait(RunOutcome)
    env.session.close()
    assert not env.sink.of(GrantConfirm) and not env.grants_file.exists()
    assert "одну папку" in outcome.report or "one folder" in outcome.report
    assert outcome.stop_reason == "grant_too_broad" and models_called(env) == []
    assert "не выполнялась" in outcome.report or "not run" in outcome.report


def test_a_rule_text_that_does_not_fit_is_never_cut(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    many(monkeypatch, 2)
    monkeypatch.setattr(session, "GRANT_TEXT_MAX", 20)
    env = Env(tmp_path)
    env.session.handle(SubmitGoal(text=PHRASE))
    outcome = env.sink.wait(RunOutcome)
    env.session.close()
    assert not env.sink.of(GrantConfirm) and not env.grants_file.exists()
    assert outcome.stop_reason == "grant_too_broad"


def test_the_approval_card_has_no_always_button_when_the_rule_does_not_fit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr(session, "GRANT_TEXT_MAX", 20)
    env = Env(tmp_path)
    env.session.handle(SubmitGoal(text="make a note"))
    ask = env.sink.wait(ApprovalAsk)
    env.session.close()
    assert ask.grant_offer == ""


def test_the_settings_list_and_the_card_hold_everything_the_store_can_hold() -> None:
    from deskpilot.limits import MAX_GRANTS

    assert protocol.GRANT_ITEMS_MAX >= MAX_GRANTS
    assert protocol.SettingsState.model_fields["grants"].metadata[0].max_length >= MAX_GRANTS


def test_a_timed_out_card_says_the_rest_was_not_run_and_is_not_stopped_by_user(
    tmp_path: Any,
) -> None:
    env = Env(tmp_path, grant_timeout_s=0.2)
    env.session.handle(SubmitGoal(text=f"{PHRASE}. Then make a note n1.txt"))
    outcome = env.sink.wait(RunOutcome)
    env.session.close()
    assert outcome.stop_reason == "grant_timeout" and "not run" in outcome.report.lower()
    (tmp_path / "b").mkdir()
    plain = Env(tmp_path / "b", grant_timeout_s=0.2)
    plain.session.handle(SubmitGoal(text=PHRASE))
    again = plain.sink.wait(RunOutcome)
    plain.session.close()
    assert again.stop_reason == "grant_timeout" and "not run" not in again.report.lower()


# ---- new dialog ----


def test_new_dialog_is_announced_only_when_the_history_was_cleared(tmp_path: Any) -> None:
    env = Env(tmp_path)
    env.session.handle(NewSession())
    assert env.sink.of(NewDialog) == [NewDialog()]
    env.session.handle(SubmitGoal(text=GOAL))
    env.sink.wait(ApprovalAsk)
    before = len(env.sink.of(NewDialog))
    env.session.handle(NewSession())  # busy: nothing is cleared
    assert env.sink.wait(UiError).message and len(env.sink.of(NewDialog)) == before
    env.session.close()


# ---- texts: exact quotes ----


def test_quote_keeps_unusual_spaces_and_runs_distinguishable() -> None:
    from deskpilot.adapters.texts import one_line, quote

    names = ["a b", "a  b", "a\u00a0b", "a\u2003b", " a b", "a b ", "a\tb", "a\u202eb"]
    shown = [quote(n) for n in names]
    assert len(set(shown)) == len(names)
    assert (
        quote("a\u00a0b") == "\u00aba\\u00a0b\u00bb"
        and quote("a  b") == "\u00aba\u2423\u2423b\u00bb"
    )
    assert quote("a b") == "\u00aba b\u00bb"
    assert one_line("a\u00a0 b", 50) == "a b"  # page labels keep their behaviour


def test_the_page_clears_the_dialog_only_on_the_new_dialog_event() -> None:
    import json

    from deskpilot.ui import app

    js = (app.UI_DIR / "app.js").read_text(encoding="utf-8")
    click = js.split('$("#new-session").onclick')[1].split("\n")[0]
    assert "replaceChildren" not in click and "new_session" in click
    assert "new_dialog() {" in js and "replaceChildren" in js.split("new_dialog() {")[1][:200]
    for event in (protocol.NewDialog(), protocol.GrantsState(grants=())):
        assert protocol.EVENTS.validate_python(json.loads(protocol.event_json(event))) == event
