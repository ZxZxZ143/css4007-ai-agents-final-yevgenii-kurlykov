from dataclasses import replace
from types import SimpleNamespace

import pytest

from deskpilot.desktop import caption
from deskpilot.desktop.types import AppWindow, Rect, UiElement


def test_native_caption(monkeypatch):
    win = AppWindow(
        1,
        2,
        "example.exe",
        r"C:\example.exe",
        "Example",
        "Example",
        Rect(0, 0, 300, 200),
        foreground=True,
    )
    el = UiElement("1", "button", "Minimize", Rect(210, 0, 240, 30), actions=frozenset({"invoke"}))
    state = {"window": win, "flags": (0,) * 6}

    class Source:
        def window(self, hwnd):
            return state["window"]

    calls = []

    def show(hwnd, command):
        calls.append((hwnd, command))
        state["window"] = replace(win, minimized=True, foreground=False)

    monkeypatch.setattr(caption, "Win32WindowSource", Source)
    monkeypatch.setattr(caption, "_user32", lambda: SimpleNamespace(ShowWindow=show))
    monkeypatch.setattr(
        caption,
        "_native",
        lambda hwnd: (
            0x00C30000,
            False,
            state["flags"],
            (Rect(0, 0, 0, 0),) * 2 + (el.rect,) * 3 + (Rect(270, 0, 300, 30),),
            Rect(210, 0, 300, 30),
        ),
    )
    assert caption.caption_action(win, el) == "minimize"
    assert caption.caption_action(win, replace(el, rect=Rect(212, 0, 240, 30))) is None
    assert caption.caption_action(win, replace(el, name="Close")) is None
    assert caption.caption_action(replace(win, pid=3), el) is None
    assert caption.caption_action(win, replace(el, password=True)) is None
    state["flags"] = (0, 0, 1, 0, 0, 0)
    assert caption.caption_action(win, el) is None
    state["flags"] = (0,) * 6
    assert caption.perform_caption(win, el, "minimize")
    assert calls == [(1, 6)]
    assert not caption.perform_caption(win, el, "minimize")


@pytest.mark.parametrize("action,initial,command", [("maximize", False, 3), ("restore", True, 9)])
@pytest.mark.parametrize("outcome", ["expected", "wrong_state", "changed_identity"])
def test_native_maximize_restore(monkeypatch, action, initial, command, outcome):
    win = AppWindow(
        1,
        2,
        "example.exe",
        r"C:\example.exe",
        "Example",
        "Example",
        Rect(0, 0, 300, 200),
        foreground=True,
    )
    rect = Rect(240, 0, 270, 30)
    el = UiElement("1", "button", action, rect, actions=frozenset({"invoke"}))
    state = {"window": win, "zoomed": initial, "calls": []}

    class Source:
        def window(self, hwnd):
            return state["window"]

    def show(hwnd, cmd):
        state["calls"].append((hwnd, cmd))
        if outcome == "expected":
            state["zoomed"] = not initial
        elif outcome == "changed_identity":
            state["window"] = replace(win, pid=3)

    monkeypatch.setattr(caption, "Win32WindowSource", Source)
    monkeypatch.setattr(
        caption,
        "_user32",
        lambda: SimpleNamespace(ShowWindow=show, IsZoomed=lambda hwnd: state["zoomed"]),
    )
    monkeypatch.setattr(
        caption,
        "_native",
        lambda hwnd: (
            0x00C30000,
            initial,
            (0,) * 6,
            (Rect(0, 0, 0, 0),) * 3 + (rect,) * 2 + (Rect(270, 0, 300, 30),),
            Rect(210, 0, 300, 30),
        ),
    )
    assert caption.perform_caption(win, el, action) is (outcome == "expected")
    assert state["calls"] == [(1, command)]


def test_reject_forged_bounds_overlap_and_disabled(monkeypatch):
    win = AppWindow(
        1,
        2,
        "example.exe",
        r"C:\example.exe",
        "Example",
        "Example",
        Rect(0, 0, 300, 200),
        foreground=True,
    )
    rect = Rect(210, 0, 240, 30)
    el = UiElement("1", "button", "minimize", rect, actions=frozenset({"invoke"}))
    state = {"window": win, "bounds": Rect(210, 0, 300, 30), "close": Rect(270, 0, 300, 30)}

    class Source:
        def window(self, hwnd):
            return state["window"]

    monkeypatch.setattr(caption, "Win32WindowSource", Source)
    monkeypatch.setattr(
        caption,
        "_native",
        lambda hwnd: (
            0x00C30000,
            False,
            (0,) * 6,
            (Rect(0, 0, 0, 0),) * 2 + (rect,) * 3 + (state["close"],),
            state["bounds"],
        ),
    )
    assert caption.caption_action(win, replace(el, enabled=False)) is None
    state["bounds"] = Rect(211, 0, 300, 30)
    assert caption.caption_action(win, el) is None
    state["bounds"] = Rect(210, 0, 300, 30)
    state["close"] = Rect(239, 0, 270, 30)
    assert caption.caption_action(win, el) is None
    state["close"] = Rect(270, 0, 300, 30)
    state["window"] = replace(win, pid=3)
    assert not caption.perform_caption(win, el, "minimize")
