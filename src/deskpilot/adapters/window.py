"""Window and virtual-desktop control through fixed keyboard shortcuts and ShowWindow.

Keys come from fixed tables only (`WINDOW_CHORDS`, `DESKTOP_CHORDS`); no argument can add a key.
Actions on a single window never touch DeskPilot's own windows: the guard refuses when the
target is this process, one of its parents (the host terminal) or the console window.
`WindowLayer` extends the apps `ProcessLayer`, so an optional allowlisted `app` is focused and
confirmed to be the foreground window before anything is sent.
"""

from __future__ import annotations

import ctypes
import dataclasses
import ntpath
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from typing import Any, Final, Literal, Protocol

import psutil
from pydantic import BaseModel, ConfigDict, Field, model_validator

from deskpilot.adapters.apps import (
    _ALIASES,
    _SHELL_CLASSES,
    APPS,
    AppArgs,
    MockProcessLayer,
    ProcessLayer,
    Win32ProcessLayer,
    Window,
    _app_spec,
    _matches,
    _matching,
    _mock_image,
    _norm,
)
from deskpilot.adapters.base import Lang, ToolContext, ToolError, ToolSpec, VerifyResult, tr
from deskpilot.adapters.registry import ToolRegistry
from deskpilot.adapters.texts import fit, quote
from deskpilot.app_names import canonical_app
from deskpilot.policy.types import RiskClass

MAX_NEW_DESKTOPS: Final = 3
_VERIFY_ATTEMPTS: Final = 8
_VERIFY_PAUSE_S: Final = 0.25

WindowAction = Literal[
    "minimize_all",
    "show_desktop",
    "restore_all",
    "maximize",
    "minimize",
    "restore",
    "snap_left",
    "snap_right",
    "move_to_next_monitor",
    "move_to_previous_monitor",
    "task_view",
]
DesktopAction = Literal["next", "previous", "new"]
WinState = Literal["maximized", "minimized", "normal"]

_WIN, _SHIFT, _CTRL = 0x5B, 0x10, 0x11
_TAB, _LEFT, _UP, _RIGHT, _DOWN, _D, _M = 0x09, 0x25, 0x26, 0x27, 0x28, 0x44, 0x4D
_EXTENDED: Final = frozenset({_WIN, _LEFT, _UP, _RIGHT, _DOWN})

WINDOW_CHORDS: Final[dict[str, tuple[int, ...]]] = {
    "minimize_all": (_WIN, _M),
    "show_desktop": (_WIN, _D),
    "restore_all": (_WIN, _SHIFT, _M),
    "snap_left": (_WIN, _LEFT),
    "snap_right": (_WIN, _RIGHT),
    "move_to_next_monitor": (_WIN, _SHIFT, _RIGHT),
    "move_to_previous_monitor": (_WIN, _SHIFT, _LEFT),
    "task_view": (_WIN, _TAB),
}
DESKTOP_CHORDS: Final[dict[str, tuple[int, ...]]] = {
    "next": (_CTRL, _WIN, _RIGHT),
    "previous": (_CTRL, _WIN, _LEFT),
    "new": (_CTRL, _WIN, _D),
}
_SHOW_COMMANDS: Final = {"maximize": 3, "minimize": 6, "restore": 9}
_MONITOR_MOVES: Final = frozenset({"move_to_next_monitor", "move_to_previous_monitor"})
_ON_WINDOW: Final = frozenset({"maximize", "minimize", "restore", "snap_left", "snap_right"}) | (
    _MONITOR_MOVES
)
_KEYEVENTF_EXTENDEDKEY: Final = 0x0001
_KEYEVENTF_KEYUP: Final = 0x0002
_INPUT_KEYBOARD: Final = 1


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class WindowArgs(_Args):
    action: WindowAction
    app: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def _app_only_for_one_window(self) -> WindowArgs:
        if self.app is not None and self.action not in _ON_WINDOW:
            raise ValueError("app is only allowed for actions on a single window")
        return self


class DesktopArgs(_Args):
    action: DesktopAction


class WindowResult(BaseModel):
    action: str
    hwnd: int | None = None
    rect_before: list[int] = Field(default_factory=list, max_length=4)
    monitor_before: int | None = None
    resolved_app: str | None = None


class DesktopResult(BaseModel):
    action: str
    visible_before: int  # fingerprint of the windows visible on the current desktop


class KeySender(Protocol):
    def send(self, chord: tuple[int, ...]) -> None: ...


class WindowLayer(ProcessLayer, Protocol):
    def is_own(self, win: Window) -> bool: ...
    def show(self, hwnd: int, action: str) -> bool: ...
    def state(self, hwnd: int) -> WinState: ...
    def rect(self, hwnd: int) -> list[int]: ...
    def monitor_of(self, hwnd: int) -> int | None: ...
    def monitor_count(self) -> int: ...


# -- real layer --------------------------------------------------------------------


def _inputs(chord: tuple[int, ...]) -> Any:
    """Build the SendInput array for a chord: presses in order, releases in reverse."""
    from ctypes import wintypes

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_void_p),
        ]

    class MOUSEINPUT(ctypes.Structure):  # only here so the union has the real size
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_void_p),
        ]

    class _Union(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _Union)]

    events = [(vk, 0) for vk in chord] + [(vk, _KEYEVENTF_KEYUP) for vk in reversed(chord)]
    array = (INPUT * len(events))()
    for slot, (vk, flags) in zip(array, events, strict=True):
        ext = _KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED else 0
        slot.type = _INPUT_KEYBOARD
        slot.ki = KEYBDINPUT(vk, 0, flags | ext, 0, None)
    return array


class Win32KeySender:
    """SendInput for key chords from the fixed tables. Only usable on Windows."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise ToolError("unsupported", "real key input needs Windows")

    def send(self, chord: tuple[int, ...]) -> None:
        array = _inputs(chord)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        sent = user32.SendInput(len(array), array, ctypes.sizeof(array[0]))
        if sent != len(array):
            raise ToolError("permission", "Windows blocked keyboard input")


class Win32WindowLayer(Win32ProcessLayer):
    """Real windows: the apps process layer plus state, monitors and virtual desktops."""

    def __init__(self) -> None:
        super().__init__()
        wt, u = self._wt, self._user32
        u.IsZoomed.argtypes = [wt.HWND]
        u.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
        u.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
        u.MonitorFromWindow.restype = ctypes.c_void_p
        ctypes.WinDLL("kernel32").GetConsoleWindow.restype = wt.HWND

    def is_own(self, win: Window) -> bool:
        own = {os.getpid()}
        try:
            process = psutil.Process()
            while True:
                parent = process.parent()
                if parent is None:
                    break
                own.add(parent.pid)
                try:
                    if parent.name().casefold() == "explorer.exe":
                        own.discard(parent.pid)
                        break
                except psutil.NoSuchProcess:
                    break
                process = parent
        except psutil.NoSuchProcess:
            pass  # Preserve the ancestors already observed.
        except (psutil.AccessDenied, psutil.ZombieProcess):
            return True
        console = ctypes.WinDLL("kernel32").GetConsoleWindow()
        return win.pid in own or (bool(console) and win.hwnd == console)

    def show(self, hwnd: int, action: str) -> bool:
        return bool(self._user32.ShowWindow(hwnd, _SHOW_COMMANDS[action]))

    def state(self, hwnd: int) -> WinState:
        if self._user32.IsIconic(hwnd):
            return "minimized"
        return "maximized" if self._user32.IsZoomed(hwnd) else "normal"

    def rect(self, hwnd: int) -> list[int]:
        box = self._wt.RECT()
        self._user32.GetWindowRect(hwnd, ctypes.byref(box))
        return [box.left, box.top, box.right, box.bottom]

    def monitor_of(self, hwnd: int) -> int | None:
        return self._user32.MonitorFromWindow(hwnd, 0) or None  # 0: no monitor

    def monitor_count(self) -> int:
        return int(self._user32.GetSystemMetrics(80))  # SM_CMONITORS


# The listener runs on its own Win32 message loop. It records only an actual
# external -> island foreground transition; it never enumerates possible targets.
class ForegroundTracker:
    def __init__(self, island: int, layer: Win32WindowLayer) -> None:
        self.island, self.layer = island, layer
        self._previous: Window | None = None
        self._candidate: tuple[Window, float] | None = None
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._thread_id = 0
        self._thread: threading.Thread | None = None
        self._registered = False
        self._stopping = threading.Event()
        self._barrier_lock = threading.Lock()
        self._barrier = threading.Event()
        self.reason = "no_transition"

    def observe(self, hwnd: int, age_ms: int = 0) -> None:
        # Event HWNDs are ordered by the hook, even if focus has since changed.
        current = self.layer._window(hwnd) if hwnd else None
        observed_at = time.monotonic() - age_ms / 1000
        with self._lock:
            if age_ms > 30000 or current is None:
                self._previous = None
                self._candidate = None
            elif hwnd == self.island:
                self._candidate = (self._previous, observed_at) if self._previous else None
                self._previous = None
            else:
                self._candidate = None
                self._previous = (
                    current
                    if not _is_shell(current)
                    and not current.cloaked
                    and not self.layer.is_own(current)
                    else None
                )

    def start(self) -> bool:
        self._thread = threading.Thread(target=self._loop, name="foreground-hook", daemon=True)
        self._thread.start()
        if not self._ready.wait(5):
            self.stop()
            return False
        return self._registered

    def _loop(self) -> None:
        from ctypes import wintypes as wt

        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        callback_type = ctypes.WINFUNCTYPE(
            None, wt.HANDLE, wt.DWORD, wt.HWND, wt.LONG, wt.LONG, wt.DWORD, wt.DWORD
        )
        u.SetWinEventHook.argtypes = [
            wt.DWORD,
            wt.DWORD,
            wt.HANDLE,
            callback_type,
            wt.DWORD,
            wt.DWORD,
            wt.DWORD,
        ]
        u.SetWinEventHook.restype = wt.HANDLE
        u.UnhookWinEvent.argtypes = [wt.HANDLE]
        u.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
        u.GetMessageW.restype = ctypes.c_int
        u.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
        msg = wt.MSG()
        u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        self._thread_id = k.GetCurrentThreadId()

        def event(
            _hook: int, _event: int, hwnd: int, _object: int, _child: int, _thread: int, _ms: int
        ) -> None:
            try:
                age_ms = (k.GetTickCount() - _ms) & 0xFFFFFFFF
                self.observe(int(hwnd or 0), age_ms)
            except Exception:
                with self._lock:
                    self._previous = None
                    self._candidate = None

        callback = callback_type(event)
        hook = u.SetWinEventHook(3, 3, None, callback, 0, 0, 0)
        self._registered = bool(hook)
        if hook:
            try:
                top = self.layer.foreground()
                if top is not None:
                    self.observe(top.hwnd)
            except Exception:
                # Startup observation is optional; subsequent events can recover.
                with self._lock:
                    self._previous = None
                    self._candidate = None
        self._ready.set()
        if self._stopping.is_set() and hook:
            u.UnhookWinEvent(hook)
            self._registered = False
            return
        if not hook:
            return
        try:
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == 0x8001:
                    self._barrier.set()
        finally:
            u.UnhookWinEvent(hook)
            with self._lock:
                self._candidate = None
            self._registered = False

    def candidate(self) -> Window | None:
        # Drain foreground notifications already queued on the hook thread.
        with self._barrier_lock:
            self._barrier.clear()
            if not self._registered or not self._thread_id:
                self.reason = "hook_unavailable"
                return None
            u = ctypes.WinDLL("user32", use_last_error=True)
            u.PostThreadMessageW.argtypes = [
                self.layer._wt.DWORD,
                self.layer._wt.UINT,
                self.layer._wt.WPARAM,
                self.layer._wt.LPARAM,
            ]
            if not u.PostThreadMessageW(self._thread_id, 0x8001, 0, 0):
                self.reason = "hook_post_failed"
                return None
            if not self._barrier.wait(1):
                self.reason = "hook_timeout"
                return None
        with self._lock:
            item = self._candidate
        if not self._registered:
            self.reason = "hook_unavailable"
            return None
        if item is None:
            self.reason = "no_transition"
            return None
        if time.monotonic() - item[1] > 30:
            self.reason = "transition_expired"
            return None
        win = item[0]
        top = self.layer.foreground()
        if (
            top is None
            or top.hwnd != self.island
            or not self.layer.is_own(top)
            or not self.layer._unchanged(win)
            or not self.layer._user32.IsWindowVisible(win.hwnd)
            or self.layer.is_own(win)
            or _is_shell(win)
            or win.cloaked
        ):
            self.reason = "candidate_validation_failed"
            return None
        self.reason = "candidate_valid"
        return win

    def stop(self) -> None:
        self._stopping.set()
        if self._thread_id:
            u = ctypes.WinDLL("user32", use_last_error=True)
            u.PostThreadMessageW(self._thread_id, 0x0012, 0, 0)
        if self._thread:
            self._thread.join(3)


_foreground_tracker: ForegroundTracker | None = None


def start_foreground_tracker(island: int) -> None:
    global _foreground_tracker
    if sys.platform != "win32":
        return
    if _foreground_tracker is not None:
        _foreground_tracker.stop()
    tracker = ForegroundTracker(island, Win32WindowLayer())
    _foreground_tracker = tracker if tracker.start() else None


def stop_foreground_tracker() -> None:
    global _foreground_tracker
    if _foreground_tracker is not None:
        _foreground_tracker.stop()
        _foreground_tracker = None


# -- mock layer --------------------------------------------------------------------


class MockWindowLayer(MockProcessLayer):
    """In-memory windows with state, rectangles, monitors and virtual desktops."""

    def reset(self) -> None:
        super().reset()
        self.own_hwnds: set[int] = set()
        self.states: dict[int, WinState] = {}
        self.rects: dict[int, list[int]] = {}
        self.monitors: dict[int, int] = {}
        self.n_monitors = 2
        self.shown: list[tuple[int, str]] = []
        spec = APPS["notepad"]
        win = self.add_window(_mock_image(spec), "", spec.pfn)
        self._foreground = win.hwnd

    def is_own(self, win: Window) -> bool:
        return win.hwnd in self.own_hwnds

    def show(self, hwnd: int, action: str) -> bool:
        self.shown.append((hwnd, action))
        self.states[hwnd] = {"maximize": "maximized", "minimize": "minimized"}.get(action, "normal")  # type: ignore[assignment]
        return True

    def state(self, hwnd: int) -> WinState:
        return self.states.get(hwnd, "normal")

    def rect(self, hwnd: int) -> list[int]:
        return self.rects.get(hwnd, [100, 100, 900, 700])

    def monitor_of(self, hwnd: int) -> int | None:
        return self.monitors.get(hwnd, 1)

    def monitor_count(self) -> int:
        return self.n_monitors

    def apply_chord(self, chord: tuple[int, ...]) -> None:
        """Model the shell's reaction to a fixed chord on the foreground window."""
        top = self._foreground
        if top is None:
            return
        if chord in (WINDOW_CHORDS["snap_left"], WINDOW_CHORDS["snap_right"]):
            right = chord == WINDOW_CHORDS["snap_right"]
            self.rects[top] = [960, 0, 1920, 1000] if right else [0, 0, 960, 1000]
        elif chord in (
            WINDOW_CHORDS["move_to_next_monitor"],
            WINDOW_CHORDS["move_to_previous_monitor"],
        ):
            self.monitors[top] = 2 if self.monitor_of(top) == 1 else 1
        elif chord in (WINDOW_CHORDS["minimize_all"], WINDOW_CHORDS["show_desktop"]):
            self.states.update({w.hwnd: "minimized" for w in self._windows})
        elif chord == WINDOW_CHORDS["task_view"]:
            self._foreground = None  # the task view overlay takes the foreground
        elif chord in DESKTOP_CHORDS.values():
            self._windows = [dataclasses.replace(w, cloaked=True) for w in self._windows]


class MockKeySender:
    """Records every chord; applies its effect to a mock layer when one is given."""

    def __init__(self, layer: MockWindowLayer | None = None) -> None:
        self.layer = layer
        self.sent: list[tuple[int, ...]] = []

    def send(self, chord: tuple[int, ...]) -> None:
        self.sent.append(chord)
        if self.layer is not None:
            self.layer.apply_chord(chord)


# -- tools ---------------------------------------------------------------------------


def _is_shell(win: Window | None) -> bool:
    return win is None or win.class_name.casefold() in _SHELL_CLASSES


class WindowTools:
    """window.action and window.desktop bound to mock and real layers and key senders."""

    def __init__(
        self,
        mock: WindowLayer,
        mock_keys: KeySender,
        real: WindowLayer | None,
        real_keys: KeySender | None,
    ) -> None:
        self._mock, self._mock_keys = mock, mock_keys
        self._real, self._real_keys = real, real_keys
        self._new_desktops: dict[str, int] = {}  # per run id

    def _layer(self, ctx: ToolContext) -> WindowLayer:
        if ctx.mode == "mock":
            return self._mock
        return self._real if self._real is not None else Win32WindowLayer()

    def _keys(self, ctx: ToolContext) -> KeySender:
        if ctx.mode == "mock":
            return self._mock_keys
        return self._real_keys if self._real_keys is not None else Win32KeySender()

    @staticmethod
    def _wait(layer: ProcessLayer, done: Callable[[], bool]) -> bool:
        for _ in range(_VERIFY_ATTEMPTS):
            if done():
                return True
            layer.sleep(_VERIFY_PAUSE_S)
        return done()

    @staticmethod
    def _visible(layer: WindowLayer) -> int:
        """Fingerprint of the windows shown on the current virtual desktop."""
        return hash(tuple(sorted(w.hwnd for w in layer.windows() if not w.cloaked)))

    def _foreground_is(self, layer: WindowLayer, hwnd: int) -> bool:
        top = layer.foreground()
        return top is not None and top.hwnd == hwnd

    @staticmethod
    def _safe_named(layer: WindowLayer, win: Window) -> bool:
        if isinstance(layer, MockWindowLayer):
            return (
                win in layer.windows()
                and not win.cloaked
                and not layer.is_own(win)
                and not _is_shell(win)
            )
        from deskpilot.desktop.policy import _refusal
        from deskpilot.desktop.windows import Win32WindowSource

        try:
            current = Win32WindowSource().window(win.hwnd)
            return (
                current is not None
                and (current.hwnd, current.pid, current.image, current.class_name)
                == (win.hwnd, win.pid, win.image, win.class_name)
                and _refusal(current) is None
                and not win.cloaked
                and not layer.is_own(win)
            )
        except Exception:
            return False

    def _target(self, args: WindowArgs, layer: WindowLayer, ctx: ToolContext) -> Window:
        """The one window to act on; DeskPilot's own windows are never returned."""
        if args.app is not None:
            from deskpilot.window_goal import composite_app

            canonical = canonical_app(args.app) or composite_app(args.app)
            known = {"Notepad": "notepad", "Calculator": "calc"}.get(canonical or "")
            name = known or args.app
            if _norm(name) not in _ALIASES:
                if args.action not in {"minimize", "maximize", "restore"}:
                    raise ToolError("unsupported", "named window action is unsupported")
                aliases = {
                    "ChatGPT": "chatgpt.exe",
                    "Steam": "steam.exe",
                    "Discord": "discord.exe",
                    "Google Chrome": "chrome.exe",
                    "Microsoft Edge": "msedge.exe",
                    "Mozilla Firefox": "firefox.exe",
                }
                executable = aliases.get(canonical or "", args.app)
                if not re.fullmatch(r"[A-Za-z0-9_-]+\.exe", executable, re.IGNORECASE):
                    raise ToolError("unsupported", "invalid executable name")
                found = [
                    w
                    for w in layer.windows()
                    if ntpath.basename(w.image).casefold() == executable.casefold()
                ]
                if len(found) != 1:
                    raise ToolError("not_found", "expected exactly one matching window")
                win = found[0]
                if (
                    win.cloaked
                    or _is_shell(win)
                    or layer.is_own(win)
                    or not self._safe_named(layer, win)
                ):
                    raise ToolError("unsupported", "window is not eligible")
            else:
                found = _matching(layer, _app_spec(AppArgs(app=name), ctx))
            if not found:
                raise ToolError("not_found", "no window of this application is open")
            win = found[0]
            if layer.is_own(win):
                raise ToolError("unsupported", "refusing to act on DeskPilot's own window")
            if not layer.focus(win) or not self._wait(
                layer, lambda: self._foreground_is(layer, win.hwnd)
            ):
                raise ToolError("transient", "the window could not be brought to the front")
            return win
        win = layer.foreground()
        if _is_shell(win) or win is None:
            raise ToolError("not_found", "no application window is in the foreground")
        if layer.is_own(win):
            if (
                args.action in {"minimize", "maximize"}
                and isinstance(layer, Win32WindowLayer)
                and _foreground_tracker is not None
            ):
                candidate = _foreground_tracker.candidate()
                if candidate is not None:
                    return candidate
            reason = getattr(_foreground_tracker, "reason", "hook_unavailable")
            raise ToolError(
                "unsupported",
                f"the foreground window is DeskPilot's own ({reason}); name an allowlisted app",
            )
        return win

    def action(self, args: WindowArgs, ctx: ToolContext) -> WindowResult:
        layer, keys = self._layer(ctx), self._keys(ctx)
        if args.action not in _ON_WINDOW:
            before = layer.foreground()
            keys.send(WINDOW_CHORDS[args.action])
            return WindowResult(action=args.action, hwnd=before.hwnd if before else None)
        win = self._target(args, layer, ctx)
        result = WindowResult(
            action=args.action,
            hwnd=win.hwnd,
            rect_before=layer.rect(win.hwnd),
            monitor_before=layer.monitor_of(win.hwnd),
            resolved_app=args.action == "maximize"
            and next((key for key in ("notepad", "calc") if _matches(win, APPS[key])), None)
            or None,
        )
        if args.action in _SHOW_COMMANDS:
            if args.app is not None:
                canonical = canonical_app(args.app)
                name = {"Notepad": "notepad", "Calculator": "calc"}.get(canonical or "", args.app)
                if _norm(name) not in _ALIASES and not self._safe_named(layer, win):
                    raise ToolError("transient", "window identity or safety changed")
            if isinstance(layer, Win32WindowLayer):
                if not layer._unchanged(win):
                    raise ToolError("transient", "the target window changed")
                if args.app is None:
                    expected = win.hwnd
                    if not self._foreground_is(layer, win.hwnd):
                        tracker = _foreground_tracker
                        if tracker is None or tracker.candidate() != win:
                            raise ToolError("transient", "the target window lost the foreground")
                        expected = tracker.island
                    if not self._foreground_is(layer, expected):
                        raise ToolError("transient", "the target window lost the foreground")
            if not layer.show(win.hwnd, args.action):
                raise ToolError("transient", "the window did not accept the command")
            return result
        if args.action in _MONITOR_MOVES and layer.monitor_count() < 2:
            raise ToolError("unsupported", "only one monitor is connected")
        if not self._foreground_is(layer, win.hwnd):  # re-check right before sending keys
            raise ToolError("transient", "the target window lost the foreground")
        keys.send(WINDOW_CHORDS[args.action])
        return result

    def verify_action(
        self, args: WindowArgs, result: WindowResult, ctx: ToolContext
    ) -> VerifyResult:
        layer = self._layer(ctx)
        hwnd = result.hwnd
        checks: dict[str, Callable[[], bool]] = {}
        if hwnd is not None:
            checks = {
                "maximize": lambda: layer.state(hwnd) == "maximized",
                "minimize": lambda: layer.state(hwnd) == "minimized",
                "restore": lambda: layer.state(hwnd) == "normal",
                "snap_left": lambda: layer.rect(hwnd) != result.rect_before,
                "snap_right": lambda: layer.rect(hwnd) != result.rect_before,
                "move_to_next_monitor": lambda: layer.monitor_of(hwnd) != result.monitor_before,
                "move_to_previous_monitor": lambda: layer.monitor_of(hwnd) != result.monitor_before,
                "minimize_all": lambda: layer.state(hwnd) == "minimized",
                "show_desktop": lambda: (
                    layer.state(hwnd) == "minimized" or not self._foreground_is(layer, hwnd)
                ),
                "task_view": lambda: not self._foreground_is(layer, hwnd),
            }
        check = checks.get(args.action)
        if check is None:
            return VerifyResult(
                ok=False, detail="not readable: keys sent, result cannot be confirmed"
            )
        ok = self._wait(layer, check)
        return VerifyResult(ok=ok, detail="window state changed" if ok else "window did not change")

    def desktop(self, args: DesktopArgs, ctx: ToolContext) -> DesktopResult:
        layer, keys = self._layer(ctx), self._keys(ctx)
        if args.action == "new":
            made = self._new_desktops.get(ctx.run_id, 0)
            if made >= MAX_NEW_DESKTOPS:
                raise ToolError(
                    "unsupported", "the limit of new virtual desktops per run is reached"
                )
            self._new_desktops[ctx.run_id] = made + 1
        before = self._visible(layer)
        keys.send(DESKTOP_CHORDS[args.action])
        return DesktopResult(action=args.action, visible_before=before)

    def verify_desktop(
        self, _args: DesktopArgs, result: DesktopResult, ctx: ToolContext
    ) -> VerifyResult:
        layer = self._layer(ctx)
        ok = self._wait(layer, lambda: self._visible(layer) != result.visible_before)
        return VerifyResult(
            ok=ok, detail="desktop switched" if ok else "the current desktop did not change"
        )


def _safe(
    check: Callable[[Any, Any, ToolContext], VerifyResult],
) -> Callable[[Any, Any, ToolContext], VerifyResult]:
    """Verifiers never raise: an exception is a failed verification."""

    def wrapped(args: Any, result: Any, ctx: ToolContext) -> VerifyResult:
        try:
            return check(args, result, ctx)
        except Exception:
            return VerifyResult(ok=False, detail="verifier error")

    return wrapped


_WINDOW: Final = {
    "minimize_all": ("Minimize all windows", "Свернуть все окна"),
    "show_desktop": ("Show the desktop", "Показать рабочий стол"),
    "restore_all": ("Restore all windows", "Восстановить все окна"),
    "task_view": ("Open the task view", "Открыть представление задач"),
    "maximize": ("Maximize", "Развернуть"),
    "minimize": ("Minimize", "Свернуть"),
    "restore": ("Restore", "Восстановить"),
    "snap_left": ("Snap to the left half", "Прижать к левой половине экрана"),
    "snap_right": ("Snap to the right half", "Прижать к правой половине экрана"),
    "move_to_next_monitor": ("Move to the next monitor", "Переместить на следующий монитор"),
    "move_to_previous_monitor": (
        "Move to the previous monitor",
        "Переместить на предыдущий монитор",
    ),
}
_DESKTOP: Final = {
    "next": ("Switch to the next virtual desktop", "Перейти на следующий виртуальный рабочий стол"),
    "previous": (
        "Switch to the previous virtual desktop",
        "Перейти на предыдущий виртуальный рабочий стол",
    ),
    "new": ("Create a new virtual desktop", "Создать новый виртуальный рабочий стол"),
}


def _window_summary(args: WindowArgs, lang: Lang = "en") -> str:
    text = tr(lang, *_WINDOW[args.action])
    if args.action not in _ON_WINDOW:
        return text
    target = (
        tr(lang, f"the window of {quote(args.app)}", f"окно приложения {quote(args.app)}")
        if args.app
        else tr(lang, "the foreground window", "активное окно")
    )
    return fit(f"{text}: {target}")


def _desktop_summary(args: DesktopArgs, lang: Lang = "en") -> str:
    return tr(lang, *_DESKTOP[args.action])


def register_window_tools(
    registry: ToolRegistry,
    *,
    mock_layer: MockWindowLayer | None = None,
    mock_keys: KeySender | None = None,
    real_layer: WindowLayer | None = None,
    real_keys: KeySender | None = None,
) -> None:
    """Register window.action and window.desktop. Layers and key senders can be injected."""
    mock = mock_layer or MockWindowLayer()
    tools = WindowTools(mock, mock_keys or MockKeySender(mock), real_layer, real_keys)
    registry.register(
        ToolSpec(
            name="window.action",
            description=(
                "Window control: minimize_all, show_desktop, restore_all, task_view, or on one "
                "window maximize, minimize, restore, snap_left, snap_right, move_to_next_monitor, "
                "move_to_previous_monitor. Optional app (allowlisted id) selects the window; "
                "otherwise the foreground window. Never acts on DeskPilot's own windows."
            ),
            args_model=WindowArgs,
            result_model=WindowResult,
            risk=RiskClass.MODIFY,
            execute=tools.action,
            mock=tools.action,
            verify=_safe(tools.verify_action),
            summary=_window_summary,
        )
    )
    registry.register(
        ToolSpec(
            name="window.desktop",
            description="Switch to the next or previous virtual desktop, or create a new one.",
            args_model=DesktopArgs,
            result_model=DesktopResult,
            risk=RiskClass.MODIFY,
            execute=tools.desktop,
            mock=tools.desktop,
            verify=_safe(tools.verify_desktop),
            summary=_desktop_summary,
        )
    )
