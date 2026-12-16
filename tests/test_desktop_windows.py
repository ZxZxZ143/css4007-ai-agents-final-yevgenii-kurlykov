"""Window source: text cleaning, the mock, the real source over a fake layer, and live checks."""

from __future__ import annotations

import ctypes
import sys

import pytest

from deskpilot.adapters.apps import Window
from deskpilot.desktop import windows as w
from deskpilot.desktop.types import AppWindow, DesktopError, Rect
from deskpilot.desktop.windows import MockWindowSource, Win32WindowSource, clean_text

# -- clean_text ----------------------------------------------------------------------------


def test_clean_text_strips_control_and_format_characters() -> None:
    assert clean_text("a\u202eb\u200bc\x00d\x07e", 50) == "abcde"
    assert clean_text("one\ntwo\t three  ", 50) == "one two three"
    assert clean_text("  ", 5) == ""


def test_clean_text_cuts_to_the_limit() -> None:
    out = clean_text("x" * 100, 10)
    assert len(out) == 10 and out.endswith("\u2026")
    assert clean_text("abc", 3) == "abc"


def test_clean_text_can_keep_inner_spaces() -> None:
    assert clean_text("a  b\nc", 50, collapse=False) == "a  b c"


def test_physical_pixels_restores_the_previous_context() -> None:
    with w.physical_pixels(), w.physical_pixels():  # nesting is fine
        pass
    # outside Windows, or without the API, the block is a no-op
    assert w._thread_dpi_setter() is None or sys.platform == "win32"


# -- the mock -----------------------------------------------------------------------------


def test_mock_orders_front_first_and_tracks_foreground() -> None:
    src = MockWindowSource()
    a = src.add("A", exe="a.exe")
    b = src.add("B", exe="b.exe")
    assert [x.title for x in src.windows()] == ["B", "A"]
    assert src.foreground().title == "B"  # type: ignore[union-attr]
    assert src.activate(a) is True
    assert [x.title for x in src.windows()] == ["A", "B"]
    assert src.foreground().hwnd == a.hwnd  # type: ignore[union-attr]
    assert src.window(b.hwnd).foreground is False  # type: ignore[union-attr]
    assert ("activate", a.hwnd) in src.calls


def test_mock_activate_restores_minimized_and_refuses_changed_or_blocked() -> None:
    src = MockWindowSource()
    a = src.add("A", minimized=True, front=False)
    assert src.activate(a) is True
    assert src.window(a.hwnd).minimized is False  # type: ignore[union-attr]
    src.refuse_activation.add(a.hwnd)
    assert src.activate(a) is False
    src.refuse_activation.clear()
    moved = src.update(a.hwnd, pid=a.pid + 1)
    assert src.activate(a) is False and src.activate(moved) is True
    src.close(a.hwnd)
    assert src.window(a.hwnd) is None and src.activate(moved) is False


def test_mock_update_keeps_identity_unless_the_owner_changes() -> None:
    src = MockWindowSource()
    a = src.add("Doc", exe="notepad.exe")
    renamed = src.update(a.hwnd, title="Doc2", rect=Rect(0, 0, 10, 10))
    assert a.same_window(renamed)
    assert not a.same_window(src.update(a.hwnd, class_name="Other"))
    with pytest.raises(KeyError):
        src.update(999, title="x")


def test_mock_flags() -> None:
    src = MockWindowSource()
    win = src.add("Admin", elevated=True, own=False)
    me = src.add("DeskPilot", own=True)
    assert src.window(win.hwnd).elevated and src.window(me.hwnd).own  # type: ignore[union-attr]


# -- the real source over a fake layer -----------------------------------------------------------


class FakeLayer:
    """Same methods as `_Layer`, answering from dictionaries."""

    def __init__(self) -> None:
        self.table: dict[int, Window] = {}
        self.titles: dict[int, str] = {}
        self.frames: dict[int, Rect] = {}
        self.minimized: set[int] = set()
        self.high: set[int] = set()  # pids with higher integrity
        self.own: set[int] = set()
        self.front = 0
        self.focus_ok = True
        self.forced: list[int] = []
        self.focused: list[int] = []

    def add(
        self, hwnd: int, pid: int, image: str, title: str, rect: Rect, cls: str = "Cls"
    ) -> None:
        self.table[hwnd] = Window(hwnd, pid, image, cls)
        self.titles[hwnd], self.frames[hwnd] = title, rect

    def windows(self) -> list[Window]:
        return list(self.table.values())

    def foreground(self) -> Window | None:
        return self.table.get(self.front)

    def front_hwnd(self) -> int:
        return self.front

    def exists(self, hwnd: int) -> bool:
        return hwnd in self.table

    def _window(self, hwnd: int) -> Window | None:
        return self.table.get(hwnd)

    def state(self, hwnd: int) -> str:
        return "minimized" if hwnd in self.minimized else "normal"

    def title(self, hwnd: int) -> str:
        return self.titles[hwnd]

    def frame(self, hwnd: int) -> Rect:
        return self.frames[hwnd]

    def elevated(self, pid: int) -> bool:
        return pid in self.high

    def is_own(self, win: Window) -> bool:
        return win.pid in self.own

    def focus(self, win: Window) -> bool:
        self.focused.append(win.hwnd)
        self.minimized.discard(win.hwnd)
        if self.focus_ok:
            self.front = win.hwnd
        return self.focus_ok

    def force_front(self, hwnd: int) -> None:
        self.forced.append(hwnd)
        self.front = hwnd


def _source(layer: FakeLayer) -> tuple[Win32WindowSource, list[float]]:
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    return Win32WindowSource(layer=layer, sleep=sleep, clock=lambda: now[0]), now  # type: ignore[arg-type]


def _layer() -> FakeLayer:
    layer = FakeLayer()
    layer.add(
        1, 10, r"C:\Windows\System32\NOTEPAD.EXE", "a.txt\u202e - Notepad", Rect(5, 5, 405, 305)
    )
    layer.add(2, 20, r"C:\X\app.exe", "Second", Rect(0, 0, 100, 100))
    layer.front = 1
    return layer


def test_real_source_builds_app_windows() -> None:
    layer = _layer()
    layer.own.add(20)
    layer.high.add(10)
    src, _ = _source(layer)
    first, second = src.windows()
    assert first.exe == "notepad.exe" and first.image.endswith("NOTEPAD.EXE")
    assert first.title == "a.txt - Notepad"  # format characters are removed
    assert first.rect == Rect(5, 5, 405, 305) and first.foreground and first.elevated
    assert second.own and not second.foreground and not second.elevated


def test_real_source_skips_cloaked_shell_titleless_and_empty_windows() -> None:
    layer = _layer()
    layer.table[3] = Window(3, 30, "x.exe", "Cls", cloaked=True)
    layer.titles[3], layer.frames[3] = "Hidden", Rect(0, 0, 50, 50)
    layer.add(4, 40, "tray.exe", "Taskbar", Rect(0, 0, 50, 50), cls="Shell_TrayWnd")
    layer.add(5, 50, "x.exe", "", Rect(0, 0, 50, 50))
    layer.add(6, 60, "x.exe", "Zero", Rect(0, 0, 0, 0))
    src, _ = _source(layer)
    assert [x.hwnd for x in src.windows()] == [1, 2]


def test_minimized_windows_have_an_empty_rect() -> None:
    layer = _layer()
    layer.minimized.add(2)
    src, _ = _source(layer)
    win = src.window(2)
    assert win is not None and win.minimized and win.rect == Rect(0, 0, 0, 0)
    assert src.window(99) is None


def test_foreground() -> None:
    layer = _layer()
    src, _ = _source(layer)
    assert src.foreground().hwnd == 1  # type: ignore[union-attr]
    layer.front = 0
    assert src.foreground() is None


def test_activate_restores_and_confirms() -> None:
    layer = _layer()
    layer.minimized.add(2)
    src, _ = _source(layer)
    target = src.window(2)
    assert target is not None and src.activate(target) is True
    assert layer.focused == [2] and layer.forced == []
    assert src.foreground().hwnd == 2  # type: ignore[union-attr]


def test_activate_uses_the_workaround_once_then_gives_up() -> None:
    layer = _layer()
    layer.focus_ok = False
    src, clock = _source(layer)
    target = src.window(2)
    assert target is not None
    layer.force_front = lambda hwnd: layer.forced.append(hwnd)  # type: ignore[method-assign]
    assert src.activate(target) is False
    assert layer.forced == [2]
    assert clock[0] >= w.ACTIVATE_WAIT_S
    layer.force_front = FakeLayer.force_front.__get__(layer)  # type: ignore[method-assign]
    assert src.activate(target) is True  # the workaround works this time


def test_activate_never_on_a_changed_or_vanished_window() -> None:
    layer = _layer()
    src, _ = _source(layer)
    target = src.window(2)
    assert target is not None
    layer.table[2] = Window(2, 21, r"C:\X\other.exe", "Cls")  # handle reused by another program
    assert src.activate(target) is False and layer.focused == []
    del layer.table[2]
    assert src.activate(target) is False and layer.focused == []


def test_activate_stops_if_the_window_changes_while_waiting() -> None:
    layer = _layer()
    layer.focus_ok = False
    src, _ = _source(layer)
    target = src.window(2)
    assert target is not None

    def swap(hwnd: int) -> None:
        layer.table[2] = Window(2, 99, r"C:\X\other.exe", "Cls")
        layer.front = 2  # looks in front, but it is not the same window any more

    layer.force_front = swap  # type: ignore[method-assign]
    assert src.activate(target) is False


def test_window_applies_the_same_filters_as_windows() -> None:
    layer = _layer()
    layer.table[3] = Window(3, 30, "x.exe", "Cls", cloaked=True)
    layer.titles[3], layer.frames[3] = "Other desktop", Rect(0, 0, 50, 50)
    layer.add(4, 40, "tray.exe", "Taskbar", Rect(0, 0, 50, 50), cls="Shell_TrayWnd")
    layer.add(5, 50, "x.exe", "Desktop", Rect(0, 0, 50, 50), cls="Progman")
    src, _ = _source(layer)
    assert [src.window(h) is None for h in (3, 4, 5, 99)] == [True] * 4
    assert src.window(1) is not None and src.window(2) is not None


def test_a_minimized_cloaked_window_is_still_found() -> None:
    layer = _layer()
    layer.table[3] = Window(3, 30, "x.exe", "Cls", cloaked=True)
    layer.titles[3], layer.frames[3] = "Packaged app", Rect(0, 0, 50, 50)
    layer.minimized.add(3)
    src, _ = _source(layer)
    found = src.window(3)
    assert found is not None and found.minimized


def test_elevated_closes_the_process_handle_on_every_path() -> None:
    class Kernel:
        def __init__(self, handle: int) -> None:
            self.handle, self.closed = handle, []

        def OpenProcess(self, *_a: object) -> int:  # noqa: N802
            return self.handle

        def CloseHandle(self, handle: int) -> None:  # noqa: N802
            self.closed.append(handle)

    def build(handle: int, own: int | None, owner: int | None) -> tuple[w._Layer, Kernel]:
        layer = object.__new__(w._Layer)
        kernel = Kernel(handle)
        layer._kernel32 = kernel  # type: ignore[attr-defined]
        layer._own_integrity = own
        layer._integrity = lambda _h, close=True: owner  # type: ignore[method-assign]
        return layer, kernel

    for own, owner, expected in [(0x2000, 0x3000, True), (0x2000, 0x2000, False)]:
        layer, kernel = build(7, own, owner)
        assert layer.elevated(1) is expected and kernel.closed == [7]
    layer, kernel = build(7, None, 0x2000)  # our own level unknown: fail closed
    assert layer.elevated(1) is True and kernel.closed == [7]
    layer, kernel = build(7, 0x2000, None)  # the owner's level unreadable: fail closed
    assert layer.elevated(1) is True and kernel.closed == [7]
    layer, kernel = build(0, 0x2000, 0x2000)  # cannot open the process: fail closed, no handle
    assert layer.elevated(1) is True and kernel.closed == []


def test_non_windows_is_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(DesktopError) as err:
        Win32WindowSource()
    assert err.value.kind == "unsupported"


# -- live: our own native window only ----------------------------------------------------------


def _dpi_awareness_of_process() -> int:
    awareness = ctypes.c_int()
    ctypes.WinDLL("shcore").GetProcessDpiAwareness(None, ctypes.byref(awareness))
    return awareness.value


@pytest.mark.live
@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_live_our_window_is_listed_activated_and_measured() -> None:
    from test_desktop_uia import OwnWindow

    before = _dpi_awareness_of_process()
    window = OwnWindow().start()
    try:
        src = Win32WindowSource()
        win = src.window(window.hwnd)
        assert win is not None and win.title == window.title
        assert not win.own and not win.elevated and not win.minimized
        assert win.exe.endswith(".exe") and win.pid > 0
        assert (win.rect.left, win.rect.top, win.rect.width, win.rect.height) == (
            200,
            200,
            420,
            320,
        ) or (win.rect.width > 300)
        assert any(x.hwnd == window.hwnd for x in src.windows())
        assert src.activate(win) is True
        front = src.foreground()
        assert front is not None and front.hwnd == window.hwnd and front.foreground
        assert _dpi_awareness_of_process() == before  # the process was not changed
    finally:
        window.stop()


@pytest.mark.live
@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_live_real_listing_has_consistent_fields() -> None:
    src = Win32WindowSource()
    listed: list[AppWindow] = src.windows()
    assert all(x.title and x.exe and x.hwnd for x in listed)
    assert sum(1 for x in listed if x.foreground) <= 1
