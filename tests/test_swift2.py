from types import SimpleNamespace

import pytest

from deskpilot.adapters import window as wn
from deskpilot.adapters.base import ToolError
from deskpilot.router import RouteKind, route
from deskpilot.settings import Settings


def test_recorded_named_window_phrase(tmp_path):
    settings = Settings(allowed_roots=(tmp_path,))
    result = route(
        "\u0440\u0430\u0437\u0432\u0435\u0440\u043d\u0438 \
        \u043e\u043a\u043d\u043e \
        \u0447\u0430\u0442\u0430 \u0434\u0436\u0438\u043f\u0438 \u0442\u0438",
        settings,
        "run",
    )
    assert result.kind == RouteKind.FAST_PATH
    assert result.action.args == {"action": "maximize", "app": "ChatGPT"}


def test_unknown_window_requires_unique_match(monkeypatch):
    layer = wn.MockWindowLayer()
    layer.add_window(r"C:\\apps\\chatgpt.exe", "", None)
    layer.add_window(r"C:\\other\\chatgpt.exe", "", None)
    tools = wn.WindowTools(layer, wn.MockKeySender(layer), None, None)
    ctx = SimpleNamespace(settings=Settings())
    with pytest.raises(ToolError, match="exactly one"):
        tools._target(wn.WindowArgs(action="maximize", app="ChatGPT"), layer, ctx)


def test_unknown_revalidated_before_show(monkeypatch):
    layer = wn.MockWindowLayer()
    layer.add_window(r"C:\\apps\\chatgpt.exe", "", None)
    tools = wn.WindowTools(layer, wn.MockKeySender(layer), None, None)
    checks = iter([True, False])
    monkeypatch.setattr(tools, "_safe_named", lambda *_: next(checks))
    ctx = SimpleNamespace(mode="mock", settings=Settings())
    with pytest.raises(ToolError, match="safety changed"):
        tools.action(wn.WindowArgs(action="maximize", app="ChatGPT"), ctx)
    assert not layer.shown
