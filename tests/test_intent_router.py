"""Router-level behaviour of the learned app-intent fallback (LC-14)."""

from pathlib import Path

import pytest

from deskpilot import router
from deskpilot.intent import classifier as intent_classifier
from deskpilot.policy.types import ProvenanceFlag, RiskClass
from deskpilot.router import RouteKind, route
from deskpilot.settings import Settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    roots = tuple(tmp_path / n for n in ("Desktop", "Documents", "Downloads"))
    return Settings(allowed_roots=roots, sandbox_dir=tmp_path / "sandbox")


OPEN, FOCUS, CLOSE = "app.open", "app.focus", "app.close"


@pytest.mark.parametrize(
    ("goal", "tool", "app", "intent"),
    [
        ("переключись  блокнот", FOCUS, "notepad", "focus_app"),
        ("переключи на калькулятор", FOCUS, "calc", "focus_app"),
        ("блокнот закрой", CLOSE, "notepad", "close_app"),
        ("закрой-ка калькулятор пожалуйста", CLOSE, "calc", "close_app"),
        ("покажи мне блокнот", FOCUS, "notepad", "focus_app"),
        ("switch notepad", FOCUS, "notepad", "focus_app"),
        ("открой калькулятор пж", OPEN, "calc", "open_app"),
        ("deskpilot, закрой блокнота", CLOSE, "notepad", "close_app"),
        ("переключись на проводник", FOCUS, "explorer", "focus_app"),
    ],
)
def test_near_miss_commands_take_the_fast_path(
    settings: Settings, goal: str, tool: str, app: str, intent: str
) -> None:
    decision = route(goal, settings, "r1")
    assert decision.kind is RouteKind.FAST_PATH
    assert decision.intent == intent
    # Some goals are caught by the deterministic LC-04 rules first; both paths must agree.
    assert decision.reason.startswith((f"intent:{intent} p=", f"matched {intent}:"))
    assert len(decision.reason) <= 100
    action = decision.action
    assert action is not None and action.tool == tool and dict(action.args) == {"app": app}
    assert action.provenance == frozenset({ProvenanceFlag.FAST_PATH})
    assert action.risk_class is (RiskClass.MODIFY if tool == CLOSE else RiskClass.READ)
    assert action.paths == ()


@pytest.mark.parametrize(
    "goal",
    [
        "не закрывай блокнот",
        "удали блокнот",
        "напиши в блокноте привет",
        "что такое калькулятор",
        "закрой блокнот и калькулятор",
        "если блокнот открыт закрой его",
        "закрой папку загрузки",
        "закрой chrome",
        "закрой блокнот потом открой калькулятор",
        "сверни блокнот",
        "убери блокнот",
        "перезапусти блокнот",
        "как закрыть блокнот",
        "открой блокнот в загрузках",
        "закрой блокнот 3 раза",
        "закрой C:\\блокнот",
        "закрой блокнот без сохранения",
        "запусти блокнот от имени администратора",
        "закрой окно",
        "блокнот",
        "закрой проводка",
        "закрой проводники",
        "закрой калькулято",
        "закрой блокнот ладно",
        "закрой нотepad",
    ],
)
def test_everything_doubtful_goes_to_the_model(settings: Settings, goal: str) -> None:
    decision = route(goal, settings, "r1")
    assert decision.kind is RouteKind.MODEL and decision.action is None


def test_deterministic_open_is_unchanged(settings: Settings) -> None:
    decision = route("открой блокнот", settings, "r1")
    assert decision.reason == "matched open_app:notepad"


def test_app_outside_the_allowlist_goes_to_the_model(tmp_path: Path) -> None:
    settings = Settings(
        allowed_roots=(tmp_path / "Desktop",),
        sandbox_dir=tmp_path / "sandbox",
        app_allowlist=("notepad",),
    )
    assert route("закрой калькулятор", settings, "r1").kind is RouteKind.MODEL
    assert route("закрой блокнот", settings, "r1").kind is RouteKind.FAST_PATH


def test_denied_app_in_the_allowlist_goes_to_the_model(tmp_path: Path) -> None:
    settings = Settings(
        allowed_roots=(tmp_path / "Desktop",),
        sandbox_dir=tmp_path / "sandbox",
        app_allowlist=("notepad", "cmd"),
    )
    assert route("закрой cmd", settings, "r1").kind is RouteKind.MODEL


def test_missing_model_disables_the_fallback(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(router, "load_default", lambda: None)
    # A near-miss goal only the classifier can route ("закрой блокнот" is deterministic since LC-04).
    decision = route("блокнот закрой", settings, "r1")
    assert decision.kind is RouteKind.MODEL
    assert decision.reason == "intent classifier unavailable"


def test_broken_packaged_model_never_crashes(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> bytes:
        return b"{not json"

    monkeypatch.setattr(intent_classifier.resources, "files", lambda _pkg: _Fake(broken))
    intent_classifier.load_default.cache_clear()
    try:
        assert intent_classifier.load_default() is None
        assert route("блокнот закрой", settings, "r1").kind is RouteKind.MODEL
    finally:
        monkeypatch.undo()
        intent_classifier.load_default.cache_clear()


class _Fake:
    def __init__(self, reader: object) -> None:
        self._reader = reader

    def __truediv__(self, _name: str) -> "_Fake":
        return self

    def read_bytes(self) -> bytes:
        return self._reader()  # type: ignore[operator]
