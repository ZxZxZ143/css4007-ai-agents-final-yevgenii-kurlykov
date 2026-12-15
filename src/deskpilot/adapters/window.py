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
import os
import sys
from collections.abc import Callable
from typing import Any, Final, Literal, Protocol

import psutil
from pydantic import BaseModel, ConfigDict, Field, model_validator

from deskpilot.adapters.apps import (
    _SHELL_CLASSES,
    APPS,
    AppArgs,
    MockProcessLayer,
    ProcessLayer,
    Win32ProcessLayer,
    Window,
    _app_spec,
    _matching,
    _mock_image,
)
from deskpilot.adapters.base import Lang, ToolContext, ToolError, ToolSpec, VerifyResult, tr
from deskpilot.adapters.registry import ToolRegistry
from deskpilot.adapters.texts import fit, quote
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
        for parent in psutil.Process().parents():
            if parent.name().casefold() == "explorer.exe":  # the shell is not DeskPilot
                break
            own.add(parent.pid)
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

    def _target(self, args: WindowArgs, layer: WindowLayer, ctx: ToolContext) -> Window:
        """The one window to act on; DeskPilot's own windows are never returned."""
        if args.app is not None:
            found = _matching(layer, _app_spec(AppArgs(app=args.app), ctx))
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
            raise ToolError(
                "unsupported",
                "the foreground window is DeskPilot's own; name an allowlisted app to act on",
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
        )
        if args.action in _SHOW_COMMANDS:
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
