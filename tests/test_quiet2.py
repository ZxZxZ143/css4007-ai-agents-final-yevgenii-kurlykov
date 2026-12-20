from dataclasses import replace
from types import SimpleNamespace

import pytest

from deskpilot.adapters import window as wn
from deskpilot.adapters.apps import Window


class Layer:
    def __init__(self):
        self.external = Window(11, 100, "app.exe", "App")
        self.own = Window(22, 200, "deskpilot.exe", "Island")
        self.current = self.external
        self.live = self.external
        self._user32 = SimpleNamespace(IsWindowVisible=lambda _hwnd: True)
        self._wt = SimpleNamespace(DWORD=int, UINT=int, WPARAM=int, LPARAM=int)

    def _window(self, hwnd):
        return {11: self.external, 22: self.own, 33: self.current}.get(hwnd)

    def foreground(self):
        return self.current

    def is_own(self, win):
        return win.pid == 200

    def _unchanged(self, win):
        return self.live == win


@pytest.fixture
def tracker(monkeypatch):
    layer = Layer()
    tracker = wn.ForegroundTracker(22, layer)
    tracker._registered = True
    tracker._thread_id = 1

    class Post:
        argtypes = None

        def __call__(self, *_args):
            tracker._barrier.set()
            return 1

    monkeypatch.setattr(
        wn.ctypes,
        "WinDLL",
        lambda *_a, **_kw: SimpleNamespace(PostThreadMessageW=Post()),
        raising=False,
    )
    return tracker, layer


def activate(tracker, layer):
    tracker.observe(11)
    layer.current = layer.own
    tracker.observe(22)


def test_external_to_island(tracker):
    hook, layer = tracker
    activate(hook, layer)
    assert hook.candidate() == layer.external


def test_changed_identity_and_expiry_fail_closed(tracker, monkeypatch):
    hook, layer = tracker
    activate(hook, layer)
    layer.live = replace(layer.external, pid=101)
    assert hook.candidate() is None
    layer.live = layer.external
    monkeypatch.setattr(wn.time, "monotonic", lambda: hook._candidate[1] + 31)
    assert hook.candidate() is None


def test_external_change_invalidates(tracker):
    hook, layer = tracker
    activate(hook, layer)
    layer.current = replace(layer.external, hwnd=33)
    hook.observe(33)
    assert hook.candidate() is None
    layer.current = layer.own
    hook.observe(22)
    assert hook.candidate() is None  # stale HWND cannot pass identity validation


def test_delayed_event_records_order(tracker):
    hook, layer = tracker
    layer.current = layer.own
    hook.observe(11, 20)
    hook.observe(22, 10)
    assert hook.candidate() == layer.external


def test_expired_event_invalidates(tracker):
    hook, layer = tracker
    activate(hook, layer)
    hook.observe(11, 30001)
    assert hook.candidate() is None


def test_hidden_window_rejected(tracker):
    hook, layer = tracker
    activate(hook, layer)
    layer._user32.IsWindowVisible = lambda _hwnd: False
    assert hook.candidate() is None


def test_shell_or_own_never_saved(tracker):
    hook, layer = tracker
    layer.current = Window(33, 300, "explorer.exe", "Progman")
    hook.observe(33)
    layer.current = layer.own
    hook.observe(22)
    assert hook.candidate() is None


def test_fallback_limited_to_minimize_and_maximize(monkeypatch):
    layer = object.__new__(wn.Win32WindowLayer)
    own = Window(22, 200, "deskpilot.exe", "Island")
    external = Window(11, 100, "app.exe", "App")
    monkeypatch.setattr(layer, "foreground", lambda: own)
    monkeypatch.setattr(layer, "is_own", lambda win: win == own)
    monkeypatch.setattr(wn, "_foreground_tracker", SimpleNamespace(candidate=lambda: external))
    mock = wn.MockWindowLayer()
    tools = wn.WindowTools(mock, wn.MockKeySender(mock), layer, None)
    for action in ("minimize", "maximize"):
        assert tools._target(wn.WindowArgs(action=action), layer, None) == external
    with pytest.raises(wn.ToolError):
        tools._target(wn.WindowArgs(action="restore"), layer, None)


def test_window_tools_action_uses_tracked_window_and_rechecks_foreground(monkeypatch):
    layer = object.__new__(wn.Win32WindowLayer)
    own = Window(22, 200, "deskpilot.exe", "Island")
    external = Window(11, 100, "app.exe", "App")
    current = [own]
    shown = []
    monkeypatch.setattr(layer, "foreground", lambda: current[0])
    monkeypatch.setattr(layer, "is_own", lambda win: win == own)
    monkeypatch.setattr(layer, "_unchanged", lambda win: win == external)
    monkeypatch.setattr(layer, "rect", lambda _hwnd: [0, 0, 100, 100])
    monkeypatch.setattr(layer, "monitor_of", lambda _hwnd: 1)
    monkeypatch.setattr(layer, "show", lambda hwnd, action: shown.append((hwnd, action)) or True)
    tracker = SimpleNamespace(island=22, candidate=lambda: external)
    monkeypatch.setattr(wn, "_foreground_tracker", tracker)
    mock = wn.MockWindowLayer()
    tools = wn.WindowTools(mock, wn.MockKeySender(mock), layer, wn.MockKeySender())
    ctx = SimpleNamespace(mode="real")
    result = tools.action(wn.WindowArgs(action="minimize"), ctx)
    assert result.hwnd == 11 and shown == [(11, "minimize")]

    def changed():
        current[0] = Window(33, 300, "other.exe", "Other")
        return external

    tracker.candidate = changed
    current[0] = own
    with pytest.raises(wn.ToolError):
        tools.action(wn.WindowArgs(action="maximize"), ctx)
    assert shown == [(11, "minimize")]
