from types import SimpleNamespace

import psutil

from deskpilot.adapters import window as wn
from deskpilot.adapters.apps import Window


def test_lost_ancestry_keeps_proven_parent(monkeypatch):
    class Parent:
        pid = 99

        def name(self):
            return "terminal.exe"

        def parent(self):
            raise psutil.NoSuchProcess(123)

    monkeypatch.setattr(wn.psutil, "Process", lambda: SimpleNamespace(parent=lambda: Parent()))
    monkeypatch.setattr(
        wn.ctypes, "WinDLL", lambda *_a: SimpleNamespace(GetConsoleWindow=lambda: 0), raising=False
    )
    layer = object.__new__(wn.Win32WindowLayer)
    assert layer.is_own(Window(11, 99, "terminal.exe", "App"))
    assert not layer.is_own(Window(12, 100, "app.exe", "App"))


def test_access_denied_fails_closed(monkeypatch):
    def denied():
        raise psutil.AccessDenied(123)

    monkeypatch.setattr(wn.psutil, "Process", denied)
    layer = object.__new__(wn.Win32WindowLayer)
    assert layer.is_own(Window(11, 100, "app.exe", "App"))


def test_missing_hook_has_safe_diagnostic():
    tracker = wn.ForegroundTracker(22, SimpleNamespace())
    assert tracker.candidate() is None
    assert tracker.reason == "hook_unavailable"
