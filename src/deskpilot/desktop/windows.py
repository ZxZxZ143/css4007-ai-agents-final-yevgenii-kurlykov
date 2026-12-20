"""Top-level windows for desktop control: the real Win32 source and an in-memory mock.

`Win32WindowSource` reuses the apps/window process layer (cloaked windows, UWP frames reported
with the real app's pid and image, DeskPilot's own process tree and console). It adds what the
desktop layers need: title, exact rectangle, state and integrity level.

Rectangles are physical pixels whatever the DPI awareness of this process: every call runs with
the *thread* DPI context set to per-monitor v2 and restored afterwards (`physical_pixels`). The
process-wide awareness is never changed, so the pywebview window of DeskPilot stays as it was.

`MockWindowSource` is the in-memory twin for tests (see its docstring).
"""

from __future__ import annotations

import contextlib
import ctypes
import functools
import ntpath
import os
import sys
import time
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any, Final

import psutil

from deskpilot.adapters.apps import _SHELL_CLASSES, Window
from deskpilot.adapters.window import Win32WindowLayer
from deskpilot.desktop.types import AppWindow, DesktopError, Rect

MAX_TITLE_CHARS: Final = 200
ACTIVATE_WAIT_S: Final = 1.0
_ACTIVATE_STEP_S: Final = 0.05
_FIRST_TRY_S: Final = 0.25  # after this, the foreground lock workaround is used once
_DWMWA_EXTENDED_FRAME_BOUNDS: Final = 9
_PER_MONITOR_V2: Final = -4
_SW_RESTORE: Final = 9
_PROCESS_QUERY_LIMITED_INFORMATION: Final = 0x1000
_TOKEN_QUERY: Final = 0x0008
_TOKEN_INTEGRITY_LEVEL: Final = 25
_MEDIUM_RID: Final = 0x2000
_SWP_NOSIZE: Final = 0x0001
_SWP_NOZORDER: Final = 0x0004
_SWP_NOACTIVATE: Final = 0x0010
_MONITOR_NEAREST: Final = 2
_GAP: Final = 8  # pixels kept between a moved own window and the rectangle it makes room for


def _overlap(a: Rect, b: Rect) -> bool:
    return a.left < b.right and b.left < a.right and a.top < b.bottom and b.top < a.bottom


def plan_move(own: Rect, avoid: Rect, work: Rect) -> tuple[int, int] | None:
    """Top-left corner for a window of `own`'s size inside `work` that keeps clear of `avoid`.

    The nearest free spot wins: above, below, left or right of `avoid`, then the corners. None
    when the window is larger than the work area or no spot is free.
    """
    w, h = own.width, own.height
    if w > work.width or h > work.height:
        return None
    wanted = [
        (own.left, avoid.top - _GAP - h),
        (own.left, avoid.bottom + _GAP),
        (avoid.left - _GAP - w, own.top),
        (avoid.right + _GAP, own.top),
        (work.left, work.top),
        (work.right - w, work.top),
        (work.left, work.bottom - h),
        (work.right - w, work.bottom - h),
    ]
    spots = [
        (min(max(x, work.left), work.right - w), min(max(y, work.top), work.bottom - h))
        for x, y in wanted
    ]
    free = [(x, y) for x, y in spots if not _overlap(Rect(x, y, x + w, y + h), avoid)]
    free.sort(key=lambda spot: abs(spot[0] - own.left) + abs(spot[1] - own.top))
    return free[0] if free else None


def clean_text(text: str, limit: int, *, collapse: bool = True) -> str:
    """Untrusted text made safe: no control or format characters, one line, at most `limit`."""
    kept: list[str] = []
    for ch in unicodedata.normalize("NFC", text):
        if ch.isspace():
            kept.append(" ")
        elif unicodedata.category(ch)[0] != "C":
            kept.append(ch)
    out = "".join(kept)
    if collapse:
        out = " ".join(out.split())
    out = out.strip()
    return out if len(out) <= limit else out[: limit - 1].rstrip() + "\u2026"


@functools.cache
def _thread_dpi_setter() -> Callable[[Any], Any] | None:
    if sys.platform != "win32":
        return None
    try:
        fn = ctypes.WinDLL("user32").SetThreadDpiAwarenessContext
    except AttributeError:  # before Windows 10 1703
        return None
    fn.argtypes = [ctypes.c_void_p]
    fn.restype = ctypes.c_void_p
    return fn  # type: ignore[no-any-return]


@contextlib.contextmanager
def physical_pixels() -> Iterator[None]:
    """Per-monitor v2 DPI context for this thread inside the block, then the previous one."""
    setter = _thread_dpi_setter()
    if setter is None:
        yield
        return
    old = setter(ctypes.c_void_p(_PER_MONITOR_V2))
    try:
        yield
    finally:
        if old:
            setter(ctypes.c_void_p(old))


def _exe_name(image: str) -> str:
    return ntpath.basename(image).casefold()


class _Layer(Win32WindowLayer):
    """The existing Win32 layer plus the few calls the window source needs."""

    def __init__(self) -> None:
        super().__init__()
        wt, u, k = self._wt, self._user32, self._kernel32
        self._advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        a = self._advapi
        u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        u.IsWindow.argtypes = [wt.HWND]
        u.BringWindowToTop.argtypes = [wt.HWND]
        u.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
        k.GetCurrentThreadId.restype = wt.DWORD
        k.GetConsoleWindow.restype = wt.HWND
        k.GetCurrentProcess.restype = wt.HANDLE
        a.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
        a.GetTokenInformation.argtypes = [
            wt.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wt.DWORD,
            ctypes.POINTER(wt.DWORD),
        ]
        a.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        a.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
        a.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wt.DWORD]
        a.GetSidSubAuthority.restype = ctypes.POINTER(wt.DWORD)
        self._own_integrity = self._integrity(k.GetCurrentProcess(), close=False)
        self._own_pids: frozenset[int] | None = None

    def is_own(self, win: Window) -> bool:
        """As the base layer, but the process tree is walked once (psutil is slow on Windows)."""
        if self._own_pids is None:
            own = {os.getpid()}
            for parent in psutil.Process().parents():
                if parent.name().casefold() == "explorer.exe":  # the shell is not DeskPilot
                    break
                own.add(parent.pid)
            self._own_pids = frozenset(own)
        console = self._kernel32.GetConsoleWindow()
        return win.pid in self._own_pids or (bool(console) and win.hwnd == console)

    def _integrity(self, process: Any, *, close: bool = True) -> int | None:
        """Integrity RID of a process handle; None when it cannot be read."""
        wt, k, a = self._wt, self._kernel32, self._advapi
        token = wt.HANDLE()
        try:
            if not a.OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)):
                return None
            try:
                buf = ctypes.create_string_buffer(256)
                size = wt.DWORD()
                if not a.GetTokenInformation(
                    token, _TOKEN_INTEGRITY_LEVEL, buf, len(buf), ctypes.byref(size)
                ):
                    return None
                sid = ctypes.c_void_p.from_buffer(buf).value  # TOKEN_MANDATORY_LABEL.Label.Sid
                if not sid:
                    return None
                count = a.GetSidSubAuthorityCount(sid)[0]
                return int(a.GetSidSubAuthority(sid, count - 1)[0]) if count else None
            finally:
                k.CloseHandle(token)
        finally:
            if close:
                k.CloseHandle(process)

    def elevated(self, pid: int) -> bool:
        """Higher integrity than this process, or unknown (fail closed)."""
        handle = self._kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return True
        try:
            owner = self._integrity(handle, close=False)
        finally:
            self._kernel32.CloseHandle(handle)
        return owner is None or self._own_integrity is None or owner > self._own_integrity

    def front_hwnd(self) -> int:
        return int(self._user32.GetForegroundWindow() or 0)

    def exists(self, hwnd: int) -> bool:
        return bool(self._user32.IsWindow(hwnd)) and bool(self._user32.IsWindowVisible(hwnd))

    def title(self, hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(512)
        self._user32.GetWindowTextW(hwnd, buf, len(buf))
        return buf.value

    def frame(self, hwnd: int) -> Rect:
        box = self._wt.RECT()
        hr = self._dwm.DwmGetWindowAttribute(
            hwnd, _DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(box), ctypes.sizeof(box)
        )
        if hr != 0:
            self._user32.GetWindowRect(hwnd, ctypes.byref(box))
        return Rect(box.left, box.top, box.right, box.bottom)

    def raw_occluders(self) -> list[tuple[int, Rect]]:
        """All visible top-level windows in z-order, regardless of identity or title."""
        found: list[tuple[int, Rect]] = []
        failed = []

        def visit(hwnd: int, _param: int) -> bool:
            try:
                if (
                    self._user32.IsWindowVisible(hwnd)
                    and not self._user32.IsIconic(hwnd)
                    and not self._cloaked(hwnd)
                ):
                    box = self._wt.RECT()
                    if not self._user32.GetWindowRect(hwnd, ctypes.byref(box)):
                        failed.append(True)
                        return False
                    found.append((int(hwnd), Rect(box.left, box.top, box.right, box.bottom)))
                return True
            except Exception:
                failed.append(True)
                return False

        callback_type = ctypes.WINFUNCTYPE(self._wt.BOOL, self._wt.HWND, self._wt.LPARAM)
        callback = callback_type(visit)
        if not self._user32.EnumWindows(callback, self._wt.LPARAM(0)) or failed:
            raise DesktopError("transient", "Could not check window occlusion")
        return found

    def work_area(self, near: Rect) -> Rect:
        """The work area (no taskbar) of the monitor nearest to `near`."""
        wt, u = self._wt, self._user32

        class _MonitorInfo(ctypes.Structure):
            _fields_ = [
                ("cbSize", wt.DWORD),
                ("rcMonitor", wt.RECT),
                ("rcWork", wt.RECT),
                ("dwFlags", wt.DWORD),
            ]

        u.MonitorFromRect.argtypes = [ctypes.POINTER(wt.RECT), wt.DWORD]
        u.MonitorFromRect.restype = wt.HMONITOR
        u.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(_MonitorInfo)]
        box = wt.RECT(near.left, near.top, near.right, near.bottom)
        info = _MonitorInfo()
        info.cbSize = ctypes.sizeof(info)
        monitor = u.MonitorFromRect(ctypes.byref(box), _MONITOR_NEAREST)
        if not monitor or not u.GetMonitorInfoW(monitor, ctypes.byref(info)):
            raise DesktopError("unsupported", "the work area of the monitor is unknown")
        work = info.rcWork
        return Rect(work.left, work.top, work.right, work.bottom)

    def shift(self, hwnd: int, dx: int, dy: int) -> None:
        """Move a window by (dx, dy): no size change, no z-order change, no activation."""
        u = self._user32
        box = self._wt.RECT()
        u.GetWindowRect.argtypes = [self._wt.HWND, ctypes.POINTER(self._wt.RECT)]
        u.SetWindowPos.argtypes = [
            self._wt.HWND,
            self._wt.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        if not u.GetWindowRect(hwnd, ctypes.byref(box)):
            raise DesktopError("not_found", "the window is gone")
        flags = _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE
        if not u.SetWindowPos(hwnd, None, box.left + dx, box.top + dy, 0, 0, flags):
            raise DesktopError("permission", "the window could not be moved")

    def force_front(self, hwnd: int) -> None:
        """SetForegroundWindow through a briefly attached input queue (foreground lock)."""
        u = self._user32
        top = u.GetForegroundWindow()
        mine = self._kernel32.GetCurrentThreadId()
        theirs = u.GetWindowThreadProcessId(top, None) if top else 0
        attached = bool(theirs and theirs != mine and u.AttachThreadInput(mine, theirs, True))
        try:
            u.BringWindowToTop(hwnd)
            u.SetForegroundWindow(hwnd)
        finally:
            if attached:
                u.AttachThreadInput(mine, theirs, False)


class Win32WindowSource:
    """Real windows. Only usable on Windows; every method returns physical-pixel rectangles."""

    def __init__(
        self,
        *,
        layer: _Layer | None = None,  # tests pass a fake with the same methods
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if layer is None and sys.platform != "win32":
            raise DesktopError("unsupported", "window control needs Windows")
        self._layer = layer or _Layer()
        self._sleep, self._clock = sleep, clock
        self._moved: dict[int, tuple[Rect, Rect]] = {}  # own window -> (before, after)

    def _build(self, win: Window, front: int = 0) -> AppWindow | None:
        layer = self._layer
        hwnd = win.hwnd
        if not layer.exists(hwnd):
            return None
        minimized = layer.state(hwnd) == "minimized"
        return AppWindow(
            hwnd=hwnd,
            pid=win.pid,
            exe=_exe_name(win.image),
            image=win.image,
            class_name=win.class_name,
            title=clean_text(layer.title(hwnd), MAX_TITLE_CHARS),
            rect=Rect(0, 0, 0, 0) if minimized else layer.frame(hwnd),
            minimized=minimized,
            foreground=hwnd == front,
            elevated=layer.elevated(win.pid),
            own=layer.is_own(win),
        )

    def windows(self) -> list[AppWindow]:
        with physical_pixels():
            found: list[AppWindow] = []
            front = self._layer.front_hwnd()
            for win in self._layer.windows():
                if win.cloaked or win.class_name.casefold() in _SHELL_CLASSES:
                    continue
                app = self._build(win, front)
                if app and app.title and (app.minimized or app.rect.width * app.rect.height > 0):
                    found.append(app)
            return found

    def stroke_blocker(
        self, hwnd: int, area: Rect, *, ignored: frozenset[int] = frozenset()
    ) -> int | None:
        """First overlapping HWND, 0 if target is absent, None if clear."""
        with physical_pixels():
            for other, rect in self._layer.raw_occluders():
                if other == hwnd:
                    return None
                if other not in ignored and _overlap(rect, area):
                    return other
        return 0

    def stroke_clear(self, hwnd: int, area: Rect) -> bool:
        return self.stroke_blocker(hwnd, area) is None

    def window(self, hwnd: int) -> AppWindow | None:
        with physical_pixels():
            win = self._layer._window(hwnd) if self._layer.exists(hwnd) else None
            if win is None or win.class_name.casefold() in _SHELL_CLASSES:
                return None
            if win.cloaked and self._layer.state(hwnd) != "minimized":
                return None  # on another virtual desktop (or hidden by the system)
            return self._build(win, self._layer.front_hwnd())

    def foreground(self) -> AppWindow | None:
        top = self._layer.foreground()
        return self.window(top.hwnd) if top else None

    def activate(self, win: AppWindow) -> bool:
        """Restore and raise the window; True only when this very window is in front."""
        current = self.window(win.hwnd)
        if current is None or not current.same_window(win):
            return False
        with physical_pixels():
            process_win = self._layer._window(win.hwnd)
            if process_win is None:
                return False
            self._layer.focus(process_win)  # restores when minimized, then SetForegroundWindow
            started, forced = self._clock(), False
            while True:
                now = self.window(win.hwnd)
                if now is None or not now.same_window(win):
                    return False
                if now.foreground and not now.minimized:
                    return True
                waited = self._clock() - started
                if waited >= ACTIVATE_WAIT_S:
                    return False
                if waited >= _FIRST_TRY_S and not forced:
                    forced = True
                    self._layer.force_front(win.hwnd)
                self._sleep(_ACTIVATE_STEP_S)

    def move_own_away(self, avoid: Rect, *, only_hwnd: int | None = None) -> bool:
        """Move DeskPilot's OWN windows (this process, by pid) off `avoid`; never anyone else's.

        Each moved window is remembered so `restore_own` can put it back. True when no window of
        this process overlaps `avoid` afterwards.
        """
        clear = True
        for win in self.windows():
            if (
                (only_hwnd is not None and win.hwnd != only_hwnd)
                or not win.own
                or win.pid != os.getpid()
                or not _overlap(win.rect, avoid)
            ):
                continue
            with physical_pixels():
                spot = plan_move(win.rect, avoid, self._layer.work_area(avoid))
                if spot is None:
                    clear = False
                    continue
                self._layer.shift(win.hwnd, spot[0] - win.rect.left, spot[1] - win.rect.top)
                now = self._layer.frame(win.hwnd)
            first = self._moved.get(win.hwnd, (win.rect, now))[0]
            self._moved[win.hwnd] = (first, now)
        return clear

    def restore_own(self) -> None:
        """Put moved own windows back, but only those nobody has moved since."""
        moved, self._moved = self._moved, {}
        with physical_pixels():
            for hwnd, (before, after) in moved.items():
                if not self._layer.exists(hwnd):
                    continue
                here = self._layer.frame(hwnd)
                if (here.left, here.top) == (after.left, after.top):
                    self._layer.shift(hwnd, before.left - here.left, before.top - here.top)


class MockWindowSource:
    """In-memory windows for tests of anything that uses a `WindowSource`.

    Usage::

        src = MockWindowSource()
        notepad = src.add("Untitled - Notepad", exe="notepad.exe")   # front-most by default
        dlg = src.add("Save as", exe="notepad.exe", pid=notepad.pid)
        src.update(notepad.hwnd, title="a.txt - Notepad")  # same hwnd, new title
        src.close(dlg.hwnd)                                # the window is gone
        src.refuse_activation.add(notepad.hwnd)            # activate() will return False

    `windows()` lists everything except minimized-and-hidden ones in z-order, front first; the
    last added window is in front. `activate` restores and fronts a window. `calls` records
    `(method, hwnd)` for every call, so a test can prove which windows were touched.
    """

    def __init__(self) -> None:
        self._order: list[AppWindow] = []  # front first
        self._next_hwnd = 0x1000
        self._next_pid = 5000
        self.calls: list[tuple[str, int]] = []
        self.refuse_activation: set[int] = set()
        self.work_area = Rect(0, 0, 1920, 1080)
        self.moved: dict[int, tuple[Rect, Rect]] = {}  # own windows moved: (before, after)

    def move_own_away(self, avoid: Rect, *, only_hwnd: int | None = None) -> bool:
        """Like the real source: only own windows move; they can be put back by `restore_own`."""
        clear = True
        for win in list(self._order):
            if (
                (only_hwnd is not None and win.hwnd != only_hwnd)
                or not win.own
                or not _overlap(win.rect, avoid)
            ):
                continue
            spot = plan_move(win.rect, avoid, self.work_area)
            self.calls.append(("move_own", win.hwnd))
            if spot is None:
                clear = False
                continue
            now = Rect(spot[0], spot[1], spot[0] + win.rect.width, spot[1] + win.rect.height)
            first = self.moved.get(win.hwnd, (win.rect, now))[0]
            self.moved[win.hwnd] = (first, now)
            self.update(win.hwnd, rect=now)
        return clear

    def restore_own(self) -> None:
        moved, self.moved = self.moved, {}
        for hwnd, (before, after) in moved.items():
            here = self.window(hwnd)
            if here is not None and here.rect == after:
                self.update(hwnd, rect=before)

    def add(
        self,
        title: str,
        *,
        exe: str = "app.exe",
        pid: int | None = None,
        hwnd: int | None = None,
        class_name: str = "MockWindow",
        rect: Rect | None = None,
        minimized: bool = False,
        elevated: bool = False,
        own: bool = False,
        front: bool = True,
    ) -> AppWindow:
        self._next_hwnd += 1
        self._next_pid += 1
        win = AppWindow(
            hwnd=hwnd if hwnd is not None else self._next_hwnd,
            pid=pid if pid is not None else self._next_pid,
            exe=exe.casefold(),
            image=rf"C:\Mock\{exe}",
            class_name=class_name,
            title=title,
            rect=rect or Rect(100, 100, 900, 700),
            minimized=minimized,
            elevated=elevated,
            own=own,
        )
        if front:
            self._order.insert(0, win)
        else:
            self._order.append(win)
        return self._refresh(win.hwnd) or win

    def update(self, hwnd: int, **changes: Any) -> AppWindow:
        """Change fields of a window (title, rect, minimized, pid, ...) keeping its handle."""
        for i, win in enumerate(self._order):
            if win.hwnd == hwnd:
                self._order[i] = replace(win, **changes)
                return self._refresh(hwnd) or self._order[i]
        raise KeyError(hwnd)

    def close(self, hwnd: int) -> None:
        self._order = [w for w in self._order if w.hwnd != hwnd]

    def _refresh(self, hwnd: int) -> AppWindow | None:
        """Foreground flags follow the z-order: the first non-minimized window is in front."""
        top = next((w.hwnd for w in self._order if not w.minimized), None)
        self._order = [replace(w, foreground=w.hwnd == top) for w in self._order]
        return next((w for w in self._order if w.hwnd == hwnd), None)

    def windows(self) -> list[AppWindow]:
        self.calls.append(("windows", 0))
        return list(self._order)

    def stroke_blocker(
        self, hwnd: int, area: Rect, *, ignored: frozenset[int] = frozenset()
    ) -> int | None:
        for win in self._order:
            if win.hwnd == hwnd:
                return None
            if win.hwnd not in ignored and not win.minimized and _overlap(win.rect, area):
                return win.hwnd
        return 0

    def stroke_clear(self, hwnd: int, area: Rect) -> bool:
        return self.stroke_blocker(hwnd, area) is None

    def window(self, hwnd: int) -> AppWindow | None:
        self.calls.append(("window", hwnd))
        return next((w for w in self._order if w.hwnd == hwnd), None)

    def foreground(self) -> AppWindow | None:
        self.calls.append(("foreground", 0))
        return next((w for w in self._order if w.foreground), None)

    def activate(self, win: AppWindow) -> bool:
        self.calls.append(("activate", win.hwnd))
        current = next((w for w in self._order if w.hwnd == win.hwnd), None)
        if current is None or not current.same_window(win) or win.hwnd in self.refuse_activation:
            return False
        self._order = [replace(current, minimized=False)] + [
            w for w in self._order if w.hwnd != win.hwnd
        ]
        self._refresh(win.hwnd)
        return True
