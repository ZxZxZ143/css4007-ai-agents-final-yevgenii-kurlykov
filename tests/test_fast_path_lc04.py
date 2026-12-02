"""LC-04: router recognizes app close/focus; fast-path MODIFY is allowed only through approval."""

from pathlib import Path

import pytest

from deskpilot.policy import ProvenanceFlag, RiskClass
from deskpilot.router import RouteKind, route
from deskpilot.settings import Settings


def settings(tmp_path: Path) -> Settings:
    return Settings(allowed_roots=(tmp_path / "Documents",), sandbox_dir=tmp_path / "sandbox")


CLOSE = [
    ("закрой блокнот", "notepad"),
    ("Закрой пожалуйста блокнот", "notepad"),
    ("закройте калькулятор", "calc"),
    ("закрыть проводник", "explorer"),
    ("close notepad", "notepad"),
    ("close calculator", "calc"),
    ("DeskPilot закрой блокнот.", "notepad"),
]
FOCUS = [
    ("переключись на блокнот", "notepad"),
    ("переключиться на калькулятор", "calc"),
    ("перейди в блокнот", "notepad"),
    ("перейди на проводник", "explorer"),
    ("покажи блокнот", "notepad"),
    ("switch to notepad", "notepad"),
    ("focus notepad", "notepad"),
    ("focus on calculator", "calc"),
]


@pytest.mark.parametrize(("goal", "app"), CLOSE)
def test_close_recognized(tmp_path: Path, goal: str, app: str) -> None:
    decision = route(goal, settings(tmp_path), "r")
    assert decision.kind is RouteKind.FAST_PATH, goal
    assert decision.intent == "close_app"
    action = decision.action
    assert action is not None
    assert action.tool == "app.close"
    assert action.risk_class is RiskClass.MODIFY
    assert action.args == {"app": app}
    assert action.provenance == frozenset({ProvenanceFlag.FAST_PATH})


@pytest.mark.parametrize(("goal", "app"), FOCUS)
def test_focus_recognized(tmp_path: Path, goal: str, app: str) -> None:
    decision = route(goal, settings(tmp_path), "r")
    assert decision.kind is RouteKind.FAST_PATH, goal
    assert decision.intent == "focus_app"
    action = decision.action
    assert action is not None
    assert action.tool == "app.focus"
    assert action.risk_class is RiskClass.READ
    assert action.args == {"app": app}


@pytest.mark.parametrize(
    "goal",
    [
        "закрой chrome",
        "закрой папку загрузки",
        "закрой загрузки",
        "закрой C:\\x",
        "close C:\\x\\a.txt",
        "close https://example.com",
        "закрой cmd",
        "закрой блокнот и калькулятор",
        "закрой блокнот, калькулятор",
        "закрой блокнот\nи калькулятор",
        "закрой блокнот; calc",
        "закрой",
        "switch to chrome",
        "переключись на папку загрузки",
        "перейди в C:\\x",
        "покажи example.com",
        "покажи рабочий стол",
        "focus",
        "close all windows",
    ],
)
def test_not_fast_path(tmp_path: Path, goal: str) -> None:
    assert route(goal, settings(tmp_path), "r").kind is RouteKind.MODEL, goal
