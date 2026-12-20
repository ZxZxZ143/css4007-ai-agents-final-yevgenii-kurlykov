import pytest
from test_adapters_window import Env
from test_router import make_settings

from deskpilot.router import RouteKind, route
from deskpilot.window_goal import composite_app, maximize_target


@pytest.mark.parametrize(
    "goal",
    [
        "Разверни Блокнот на весь экран.",
        "Разверни окно Блокнота.",
        "Maximize the Notepad window.",
        "Maximize Notepad to full screen.",
    ],
)
def test_single_goal_routes_to_named_maximize(tmp_path, goal):
    decision = route(goal, make_settings(tmp_path), "run")
    assert decision.kind is RouteKind.FAST_PATH
    assert decision.action.tool == "window.action"
    assert decision.action.args == {"action": "maximize", "app": "Notepad"}
    assert maximize_target(goal) == "Notepad"


@pytest.mark.parametrize(
    "goal",
    [
        "Maximize Notepad and close it",
        "Разверни Блокнот и закрой его",
        "Maximize the secret Notepad window",
    ],
)
def test_compound_and_titles_are_not_single_goals(goal):
    assert maximize_target(goal) is None


def test_composite_alias_selects_only_same_app(tmp_path):
    env = Env(tmp_path)
    env.layer.add_window(r"C:\Windows\notepad.exe", "Notepad")
    result = env.run("window.action", action="maximize", app="notepad - Блокнот")
    assert result.ok and result.verify and result.verify.ok
    for name in ("notepad - calculator", "secret - Блокнот", "notepad - Блокнот - x"):
        assert composite_app(name) is None
        assert not env.run("window.action", action="maximize", app=name).ok
