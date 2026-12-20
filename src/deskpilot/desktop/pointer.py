"""Mouse and keyboard through SendInput, with detection of the person taking over.

Input rules: coordinates are physical pixels, converted to absolute virtual-desktop units (right
for negative monitors and mixed DPI; the thread runs per-monitor DPI aware only while it reads
the screen size and sends). Every action is split into batches and `still_ok` is asked before
each one; when it says no, nothing more is sent, every key or button still held is released and
`DesktopError("transient", ...)` is raised. Keys come only from the fixed table `CHORDS`
(no Windows key, Alt+F4, Alt+Tab, Ctrl+W, Ctrl+V, Ctrl+Alt+*, or DeskPilot's own hotkeys).
Typed text is sent as Unicode packets in small chunks, surrogate pairs together; control
characters (including newline) are refused, the caller uses `key("enter")`. If the person
physically holds Shift, Ctrl, Alt or Win, the action is refused instead of becoming a chord.

Takeover detection uses low-level mouse and keyboard hooks on one helper thread, not
GetLastInputInfo. GetLastInputInfo changes for our own SendInput events too and for sensor
jitter, so telling a person from us would need timing guesses that fail when both act at once.
Our events carry a random per-process cookie in dwExtraInfo; only injected events with that
cookie are ours. During prompts, physical events directed to DeskPilot windows are excluded;
other events count as
the person, including events injected by other
programs (on-screen keyboard, AutoHotkey, remote tools). A button, wheel step or key press
always counts (releases alone never do: they may end the approval click); mouse movement counts
only beyond JITTER_PX from the anchor (the cursor position at `mark_idle()`, then wherever we or
the person settled). The hooks read only flags, the cookie and the cursor point: no key code or
character is read, stored or logged. The hooks must not fail open: after each batch the hook
must have seen our own cookie event, otherwise the action stops with a DesktopError; a dead or
failed watcher means no input. `_run` also stops before every batch when the tracker is active,
whatever `still_ok` says. Before acting, a mouse button or any key physically held by the
person (GetAsyncKeyState reports physical buttons, so swapped buttons need no special case)
is waited for briefly and then refused. `close()` stops the thread and removes the hooks.
"""

from __future__ import annotations

import ctypes
import math
import os
import secrets
import sys
import threading
import time
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final, Literal, Protocol

from deskpilot.desktop.screen import per_monitor_dpi
from deskpilot.desktop.types import (
    MAX_TYPE_CHARS,
    ClickKind,
    DesktopError,
    ScrollDirection,
    StillOk,
)

JITTER_PX: Final = 4
MAX_NOTCHES: Final = 30
_CHUNK_UNITS: Final = 8  # UTF-16 code units per batch
_WHEEL_BATCH: Final = 5
_PAUSE_S: Final = 0.02  # the target translates packets lazily; unpaced input is garbled
_NOTCH: Final = 120
_HANDS_POLLS: Final = 15  # waits of 20 ms for the person to let go of keys and buttons
_OWN_POLLS: Final = 100  # waits of 5 ms for the hook to report our own event
_COOKIE: Final = secrets.randbits(31) | 1  # survives 32-bit dwExtraInfo paths

# chord -> virtual keys, modifiers first. The only keys DeskPilot ever presses.
_VK: Final = {
    "enter": 0x0D,
    "tab": 0x09,
    "escape": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "f2": 0x71,
    "f5": 0x74,
}
_SHIFT, _CTRL = 0x10, 0x11
_EXTENDED: Final = frozenset({0x2E, 0x25, 0x26, 0x27, 0x28, 0x24, 0x23, 0x21, 0x22})
CHORDS: Final[dict[str, tuple[int, ...]]] = {
    **{name: (vk,) for name, vk in _VK.items()},
    "shift+tab": (_SHIFT, _VK["tab"]),
    **{f"shift+{d}": (_SHIFT, _VK[d]) for d in ("left", "up", "right", "down")},
    "ctrl+home": (_CTRL, _VK["home"]),
    "ctrl+end": (_CTRL, _VK["end"]),
    "ctrl+tab": (_CTRL, _VK["tab"]),
    **{f"ctrl+{k}": (_CTRL, ord(k.upper())) for k in "acxzyfsnt"},
}


@dataclass(frozen=True)
class KeyEvent:
    vk: int = 0
    up: bool = False
    unit: int = 0  # UTF-16 code unit of a Unicode packet (then `vk` is 0)


@dataclass(frozen=True)
class MouseEvent:
    kind: Literal["move", "down", "up", "wheel", "hwheel"]
    button: Literal["left", "right"] = "left"
    x: int = 0
    y: int = 0
    delta: int = 0


Event = KeyEvent | MouseEvent


# -- pure logic ----------------------------------------------------------------


def _validate_drag(points: Sequence[tuple[int, int]]) -> None:
    if not 2 <= len(points) <= 64:
        raise DesktopError("unsupported", "drag requires 2..64 points")
    for point in points:
        if len(point) != 2 or any(type(value) is not int for value in point):
            raise DesktopError("unsupported", "drag coordinates must be integers")


def parse_chord(chord: str) -> tuple[int, ...]:
    """Virtual keys of a chord from the fixed table, or a DesktopError("unsupported")."""
    keys = CHORDS.get(chord.strip().lower())
    if keys is None:
        raise DesktopError("unsupported", f"key combination '{chord[:40]}' is not allowed")
    return keys


def plan_text(text: str) -> list[str]:
    """Chunks of at most 8 UTF-16 units; a surrogate pair is never split."""
    if len(text) > MAX_TYPE_CHARS:
        raise DesktopError("unsupported", f"text is longer than {MAX_TYPE_CHARS} characters")
    for ch in text:
        if unicodedata.category(ch) in ("Cc", "Cf", "Cs"):
            raise DesktopError(
                "unsupported",
                f"character U+{ord(ch):04X} cannot be typed; use key() for Enter or Tab",
            )
    chunks: list[str] = []
    current, units = "", 0
    for ch in text:
        width = 2 if ord(ch) > 0xFFFF else 1
        if units + width > _CHUNK_UNITS:
            chunks.append(current)
            current, units = "", 0
        current, units = current + ch, units + width
    return [*chunks, current] if current else chunks


def to_absolute(x: int, y: int, virtual: tuple[int, int, int, int]) -> tuple[int, int]:
    """Pixel -> SendInput absolute units (0..65535 over the virtual desktop), aimed at the
    pixel's centre so both rounding conventions of Windows land on the same pixel."""
    left, top, width, height = virtual
    if not (left <= x < left + width and top <= y < top + height):
        raise DesktopError("unsupported", "the point is outside the screen")
    return (
        min(65535, ((x - left) * 65536 + 32768) // width),
        min(65535, ((y - top) * 65536 + 32768) // height),
    )


def _text_events(chunk: str) -> list[Event]:
    raw = chunk.encode("utf-16-le")
    units = [int.from_bytes(raw[i : i + 2], "little") for i in range(0, len(raw), 2)]
    return [e for u in units for e in (KeyEvent(unit=u), KeyEvent(unit=u, up=True))]


def _track(held: list[Event], batch: Sequence[Event]) -> None:
    """Remember keys and buttons that are down after `batch` (ups cancel the matching down)."""
    for event in batch:
        if isinstance(event, KeyEvent) and event.vk:
            down = KeyEvent(event.vk)
            if event.up and down in held:
                held.remove(down)
            elif not event.up:
                held.append(down)
        elif isinstance(event, MouseEvent) and event.kind in ("down", "up"):
            down = MouseEvent("down", event.button)
            if event.kind == "up" and down in held:
                held.remove(down)
            elif event.kind == "down":
                held.append(down)


def _releases(held: Sequence[Event]) -> list[Event]:
    return [
        KeyEvent(e.vk, up=True) if isinstance(e, KeyEvent) else MouseEvent("up", e.button)
        for e in reversed(held)
    ]


class WatcherTimeout(DesktopError):
    """The input hook did not report our injected event."""


class TakeoverTracker:
    """Decides from hook events whether the person (not us) is using mouse or keyboard.

    `ours` is True only for events carrying our cookie; the identity of keys is never passed in.
    """

    def __init__(self, jitter_px: int = JITTER_PX) -> None:
        self._jitter = jitter_px
        self._lock = threading.Lock()
        self._active = False
        self._reason: str | None = None
        self._anchor: tuple[int, int] | None = None
        self._last: tuple[int, int] | None = None
        self._own_seen = 0
        self._seq = 0
        self._ui_prompt = False

    def on_move(
        self, x: int, y: int, ours: bool, *, ui: bool = False, injected: bool = False
    ) -> None:
        with self._lock:
            self._last = (x, y)
            if ours:
                self._own_seen += 1
            if ours or (ui and self._ui_prompt) or self._anchor is None:
                self._anchor = (x, y)
            elif math.dist(self._anchor, (x, y)) > self._jitter:
                self._active = True
                self._seq += 1
                self._reason = self._reason or ("injected_movement" if injected else "movement")

    def on_press(
        self,
        ours: bool,
        up: bool = False,
        reason: str = "press",
        *,
        ui: bool = False,
        injected: bool = False,
    ) -> None:
        """A button, wheel step or key event. Releases alone never count as a takeover."""
        with self._lock:
            if ours:
                self._own_seen += 1
            elif not up and not (ui and self._ui_prompt):
                self._seq += 1
                self._active = True
                self._reason = self._reason or ("injected_press" if injected else reason)

    def mark_idle(self, position: tuple[int, int] | None = None) -> None:
        with self._lock:
            self._active = False
            self._reason = None
            self._anchor = position if position is not None else self._last

    def snapshot(self) -> tuple[bool, int]:
        with self._lock:
            return self._active, self._seq

    def acknowledge(self, seq: int) -> None:
        with self._lock:
            if self._seq == seq:
                self._active = False
                self._reason = None
                self._anchor = self._last

    def set_ui_prompt(self, enabled: bool) -> None:
        with self._lock:
            self._ui_prompt = enabled

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    @property
    def reason(self) -> str | None:
        with self._lock:
            return self._reason

    @property
    def own_seen(self) -> int:
        """How many of our own events the hooks have reported so far."""
        with self._lock:
            return self._own_seen


# -- system layer --------------------------------------------------------------


class InputSystem(Protocol):
    """What `Win32Input` needs from the OS; tests inject a fake."""

    def send(self, events: Sequence[Event]) -> None: ...

    def person_holding(self) -> bool:
        """A mouse button or any key is physically down."""
        ...

    def cursor_pos(self) -> tuple[int, int] | None: ...

    def watch(self, tracker: TakeoverTracker) -> None:
        """Start feeding the tracker (idempotent). A dead watcher is restarted and the tracker
        is left active, so nothing is sent until `mark_idle()`."""
        ...

    def close(self) -> None: ...


class _KeybdInput(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_uint16),
        ("wScan", ctypes.c_uint16),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _MouseInputStruct(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _InputUnion(ctypes.Union):
    _fields_ = [("ki", _KeybdInput), ("mi", _MouseInputStruct)]


class _Input(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("u", _InputUnion)]


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _MouseHook(ctypes.Structure):
    _fields_ = [
        ("pt", _Point),
        ("mouseData", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KeyHook(ctypes.Structure):
    """Only `flags` is ever read; the key code and scan code are named so they stay unused."""

    _fields_ = [
        ("_unused_key_code", ctypes.c_uint32),
        ("_unused_scan_code", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


_KEYEVENTF_EXTENDEDKEY, _KEYEVENTF_KEYUP, _KEYEVENTF_UNICODE = 0x1, 0x2, 0x4
_MOUSE_FLAGS: Final = {
    ("down", "left"): 0x2,
    ("up", "left"): 0x4,
    ("down", "right"): 0x8,
    ("up", "right"): 0x10,
}
_MOUSEEVENTF_MOVE, _MOUSEEVENTF_WHEEL, _MOUSEEVENTF_HWHEEL = 0x1, 0x800, 0x1000
_MOUSEEVENTF_ABSOLUTE, _MOUSEEVENTF_VIRTUALDESK = 0x8000, 0x4000
_WH_KEYBOARD_LL, _WH_MOUSE_LL = 13, 14
_WM_MOUSEMOVE, _WM_QUIT = 0x0200, 0x0012
_SM_SWAPBUTTON: Final = 23
_MOUSE_UPS: Final = frozenset({0x0202, 0x0205, 0x0208, 0x020C})  # button-up messages
_KEY_UPS: Final = frozenset({0x0101, 0x0105})  # WM_KEYUP, WM_SYSKEYUP
_INJECTED_MOUSE, _INJECTED_KEY = 0x03, 0x12  # LLMHF_(LOWER_IL_)INJECTED, LLKHF_*


class Win32InputSystem:
    """SendInput, GetAsyncKeyState and the two hooks. Only usable on Windows."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise DesktopError("unsupported", "mouse and keyboard input need Windows")
        vp, wp, lp = ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ssize_t
        self._u = ctypes.WinDLL("user32", use_last_error=True)
        self._k = ctypes.WinDLL("kernel32", use_last_error=True)
        u = self._u
        u.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(_Input), ctypes.c_int]
        u.SendInput.restype = ctypes.c_uint
        u.GetAsyncKeyState.argtypes = [ctypes.c_int]
        u.GetAsyncKeyState.restype = ctypes.c_short
        u.GetSystemMetrics.argtypes = [ctypes.c_int]
        u.GetCursorPos.argtypes = [ctypes.POINTER(_Point)]
        u.WindowFromPoint.argtypes = [_Point]
        u.WindowFromPoint.restype = vp
        u.GetForegroundWindow.restype = vp
        u.GetWindowThreadProcessId.argtypes = [vp, ctypes.POINTER(ctypes.c_uint32)]
        self._hook_proc = ctypes.WINFUNCTYPE(lp, ctypes.c_int, wp, lp)
        u.SetWindowsHookExW.argtypes = [ctypes.c_int, self._hook_proc, vp, ctypes.c_uint32]
        u.SetWindowsHookExW.restype = vp
        u.UnhookWindowsHookEx.argtypes = [vp]
        u.CallNextHookEx.argtypes = [vp, ctypes.c_int, wp, lp]
        u.CallNextHookEx.restype = lp
        u.GetMessageW.argtypes = [vp, vp, ctypes.c_uint, ctypes.c_uint]
        u.PeekMessageW.argtypes = [vp, vp, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint]
        u.PostThreadMessageW.argtypes = [ctypes.c_uint32, ctypes.c_uint, wp, lp]
        self._k.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        self._k.GetModuleHandleW.restype = vp
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._tracker: TakeoverTracker | None = None
        self._ready = threading.Event()
        self._hooked = False

    # -- sending ---

    def _virtual_screen(self) -> tuple[int, int, int, int]:
        m = self._u.GetSystemMetrics
        return m(76), m(77), m(78), m(79)  # SM_X/Y/CX/CYVIRTUALSCREEN

    def _build(self, event: Event, virtual: tuple[int, int, int, int]) -> _Input:
        item = _Input()
        if isinstance(event, KeyEvent):
            item.type = 1
            flags = _KEYEVENTF_KEYUP if event.up else 0
            if event.unit:
                item.u.ki = _KeybdInput(0, event.unit, flags | _KEYEVENTF_UNICODE, 0, _COOKIE)
            else:
                if event.vk in _EXTENDED:
                    flags |= _KEYEVENTF_EXTENDEDKEY
                item.u.ki = _KeybdInput(event.vk, 0, flags, 0, _COOKIE)
            return item
        item.type = 0
        mouse = item.u.mi
        mouse.dwExtraInfo = _COOKIE
        if event.kind == "move":
            mouse.dx, mouse.dy = to_absolute(event.x, event.y, virtual)
            mouse.dwFlags = _MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK
        elif event.kind in ("down", "up"):
            button = event.button
            if self._u.GetSystemMetrics(_SM_SWAPBUTTON):  # SendInput means the physical button
                button = "left" if button == "right" else "right"
            mouse.dwFlags = _MOUSE_FLAGS[(event.kind, button)]
        else:
            mouse.mouseData = event.delta & 0xFFFFFFFF
            mouse.dwFlags = _MOUSEEVENTF_WHEEL if event.kind == "wheel" else _MOUSEEVENTF_HWHEEL
        return item

    def send(self, events: Sequence[Event]) -> None:
        with per_monitor_dpi():
            virtual = self._virtual_screen()
            batch = (_Input * len(events))(*(self._build(e, virtual) for e in events))
            sent = self._u.SendInput(len(events), batch, ctypes.sizeof(_Input))
        if sent != len(events):
            raise DesktopError("transient", "input was blocked by the system")
        time.sleep(_PAUSE_S)

    def person_holding(self) -> bool:
        return any(self._u.GetAsyncKeyState(vk) & 0x8000 for vk in range(1, 255))

    def cursor_pos(self) -> tuple[int, int] | None:
        point = _Point()
        with per_monitor_dpi():
            ok = self._u.GetCursorPos(ctypes.byref(point))
        return (point.x, point.y) if ok else None

    # -- hooks ---

    def _own_window(self, hwnd: int) -> bool:
        if not hwnd:
            return False
        pid = ctypes.c_uint32()
        self._u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value == os.getpid()

    def _ui_mouse(self, point: _Point) -> bool:
        try:
            return self._own_window(self._u.WindowFromPoint(point))
        except Exception:
            return False

    def _ui_key(self) -> bool:
        try:
            return self._own_window(self._u.GetForegroundWindow())
        except Exception:
            return False

    def _on_mouse(self, code: int, wparam: int, lparam: int) -> int:
        tracker = self._tracker
        if code >= 0 and tracker is not None:
            try:
                info = ctypes.cast(ctypes.c_void_p(lparam), ctypes.POINTER(_MouseHook)).contents
                ours = bool(info.flags & _INJECTED_MOUSE) and info.dwExtraInfo == _COOKIE
                ui = not (info.flags & _INJECTED_MOUSE) and self._ui_mouse(info.pt)
                if wparam == _WM_MOUSEMOVE:
                    tracker.on_move(
                        info.pt.x,
                        info.pt.y,
                        ours,
                        ui=ui,
                        injected=bool(info.flags & _INJECTED_MOUSE),
                    )
                else:
                    tracker.on_press(
                        ours,
                        wparam in _MOUSE_UPS,
                        "mouse",
                        ui=ui,
                        injected=bool(info.flags & _INJECTED_MOUSE),
                    )
            except Exception:  # a hook must never raise into the OS
                pass
        return self._u.CallNextHookEx(None, code, wparam, lparam)

    def _on_key(self, code: int, wparam: int, lparam: int) -> int:
        tracker = self._tracker
        if code >= 0 and tracker is not None:
            try:
                info = ctypes.cast(ctypes.c_void_p(lparam), ctypes.POINTER(_KeyHook)).contents
                ours = bool(info.flags & _INJECTED_KEY) and info.dwExtraInfo == _COOKIE
                ui = not (info.flags & _INJECTED_KEY) and self._ui_key()
                tracker.on_press(
                    ours,
                    wparam in _KEY_UPS,
                    "keyboard",
                    ui=ui,
                    injected=bool(info.flags & _INJECTED_KEY),
                )
            except Exception:
                pass
        return self._u.CallNextHookEx(None, code, wparam, lparam)

    def _pump(self) -> None:
        u = self._u
        mouse_cb, key_cb = self._hook_proc(self._on_mouse), self._hook_proc(self._on_key)
        with per_monitor_dpi():  # hook points are then physical, like GetCursorPos
            module = self._k.GetModuleHandleW(None)
            handles = [
                u.SetWindowsHookExW(_WH_MOUSE_LL, mouse_cb, module, 0),
                u.SetWindowsHookExW(_WH_KEYBOARD_LL, key_cb, module, 0),
            ]
            self._hooked = all(handles)
            self._thread_id = self._k.GetCurrentThreadId()
            message = ctypes.create_string_buffer(64)  # MSG is 48 bytes on 64-bit
            u.PeekMessageW(ctypes.byref(message), None, 0x400, 0x400, 0)  # creates the queue
            self._ready.set()
            if self._hooked:
                while u.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                    pass
            for handle in handles:
                if handle:
                    u.UnhookWindowsHookEx(handle)

    def watch(self, tracker: TakeoverTracker) -> None:
        if self._thread is not None:
            if self._thread.is_alive() and self._hooked:
                return
            self.close()
            # Events were missed; require acknowledgement before input.
            tracker.on_press(False, reason="watcher_restart")
        self._ready.clear()
        self._hooked = False
        self._thread_id = 0
        self._tracker = tracker
        self._thread = threading.Thread(
            target=self._pump, name="deskpilot-input-watch", daemon=True
        )
        self._thread.start()
        if not self._ready.wait(3) or not self._hooked:
            self.close()
            raise DesktopError("unsupported", "the mouse and keyboard watcher could not start")

    def close(self) -> None:
        thread, self._thread = self._thread, None
        if thread is not None:
            if self._thread_id:
                self._u.PostThreadMessageW(self._thread_id, _WM_QUIT, 0, 0)
            thread.join(3)
        self._tracker = None
        self._ready.clear()
        self._hooked = False
        self._thread_id = 0


# -- layers --------------------------------------------------------------------


def _press(kind: ClickKind) -> list[Event]:
    button = "right" if kind == "right" else "left"
    tap: list[Event] = [MouseEvent("down", button), MouseEvent("up", button)]
    return tap * 2 if kind == "double" else tap


class Win32Input:
    """`InputLayer` on SendInput. Create one per run and `close()` it at the end."""

    def __init__(
        self,
        system: InputSystem | None = None,
        tracker: TakeoverTracker | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._system = system if system is not None else Win32InputSystem()
        self._tracker = tracker if tracker is not None else TakeoverTracker()
        self._sleep = sleep
        self._detected_seq: int | None = None

    def _hands_off(self) -> None:
        for _ in range(_HANDS_POLLS):
            if not self._system.person_holding():
                return
            self._sleep(0.02)
        raise DesktopError(
            "transient", "a key or mouse button is held down by the person; input was not sent"
        )

    def _await_own(self, seen: int) -> None:
        """The hooks must report our event, otherwise they cannot be trusted: stop."""
        for _ in range(_OWN_POLLS):
            if self._tracker.own_seen > seen:
                return
            self._sleep(0.005)
        raise WatcherTimeout("transient", "the input watcher did not see our input; input stopped")

    def _run(self, batches: Sequence[Sequence[Event]], still_ok: StillOk) -> None:
        self._system.watch(self._tracker)
        self._hands_off()
        held: list[Event] = []
        try:
            for batch in batches:
                target_ok = still_ok()
                if self._tracker.active:  # asked last: the person may act while still_ok runs
                    raise DesktopError("transient", "the person is using the mouse or keyboard")
                if not target_ok:
                    raise DesktopError(
                        "transient", "the target changed or the person took over; input stopped"
                    )
                seen = self._tracker.own_seen
                _track(held, batch)
                self._system.send(batch)
                self._await_own(seen)
        finally:
            if held:
                self._system.send(_releases(held))

    def click(self, x: int, y: int, kind: ClickKind, still_ok: StillOk) -> None:
        move: list[Event] = [MouseEvent("move", x=x, y=y)]
        if kind not in ("left", "double", "right", "hover"):
            raise DesktopError("unsupported", f"unknown click kind '{kind}'")
        self._run([move] if kind == "hover" else [move, _press(kind)], still_ok)

    def drag(self, points: Sequence[tuple[int, int]], still_ok: StillOk) -> None:
        """Move along a bounded path with the left button held; abort between events."""
        _validate_drag(points)
        batches: list[list[Event]] = [
            [MouseEvent("move", x=points[0][0], y=points[0][1])],
            [MouseEvent("down")],
        ]
        batches.extend([[MouseEvent("move", x=x, y=y)] for x, y in points[1:]])
        batches.append([MouseEvent("up")])
        self._run(batches, still_ok)

    def wheel(
        self, x: int, y: int, direction: ScrollDirection, notches: int, still_ok: StillOk
    ) -> None:
        if not 1 <= notches <= MAX_NOTCHES:
            raise DesktopError("unsupported", f"notches must be 1..{MAX_NOTCHES}")
        vertical = direction in ("up", "down")
        sign = 1 if direction in ("up", "right") else -1
        step = MouseEvent("wheel" if vertical else "hwheel", delta=sign * _NOTCH)
        steps: list[Event] = [step] * notches
        batches = [steps[i : i + _WHEEL_BATCH] for i in range(0, notches, _WHEEL_BATCH)]
        self._run([[MouseEvent("move", x=x, y=y)], *batches], still_ok)

    def type_text(self, text: str, still_ok: StillOk) -> None:
        self._run([_text_events(chunk) for chunk in plan_text(text)], still_ok)

    def key(self, chord: str, still_ok: StillOk) -> None:
        *modifiers, main = parse_chord(chord)
        batches: list[list[Event]] = [[KeyEvent(m) for m in modifiers]] if modifiers else []
        batches.append([KeyEvent(main), KeyEvent(main, up=True)])
        self._run(batches, still_ok)

    def user_active(self) -> bool:
        self._system.watch(self._tracker)
        active, seq = self._tracker.snapshot()
        if active and self._detected_seq is None:
            self._detected_seq = seq
        elif not active:
            self._detected_seq = None
        return active

    def acknowledge_takeover(self) -> None:
        if self._detected_seq is not None:
            self._tracker.acknowledge(self._detected_seq)
            self._detected_seq = None

    def set_ui_prompt(self, enabled: bool) -> None:
        self._tracker.set_ui_prompt(enabled)

    def takeover_reason(self) -> str | None:
        return self._tracker.reason

    def mark_idle(self) -> None:
        self._system.watch(self._tracker)
        self._tracker.mark_idle(self._system.cursor_pos())

    def close(self) -> None:
        self._system.close()


class MockInput:
    """In-memory `InputLayer`. Every action that gets through is recorded in `events`, e.g.
    `("click", x, y, kind)`, `("wheel", x, y, direction, notches)`, `("type", chunk)`,
    `("key", chord)`. Like the real layer it refuses bad kinds, points, chords and text, asks
    `still_ok` before each batch (click: move then press; wheel: move then steps of 5; key:
    modifiers then tap; type: one per chunk) and stops while the person is active. A refusal
    after the first batch of a click or wheel records `("move", x, y)`, as the real cursor
    would have moved. `fail_after` is the number of batches allowed before a simulated
    still_ok failure; `simulate_takeover()` makes `user_active()` true (and input refused)
    until `mark_idle()`.
    """

    def __init__(self) -> None:
        self.events: list[tuple[object, ...]] = []
        self.fail_after: int | None = None
        self._active = False
        self._batches = 0
        self._seq = 0
        self._detected_seq: int | None = None

    def _batch(self, still_ok: StillOk) -> None:
        if (
            self._active
            or (self.fail_after is not None and self._batches >= self.fail_after)
            or not still_ok()
        ):
            raise DesktopError(
                "transient", "the target changed or the person took over; input stopped"
            )
        self._batches += 1

    def _batches_for(self, still_ok: StillOk, count: int, x: int, y: int) -> None:
        for index in range(count):
            try:
                self._batch(still_ok)
            except DesktopError:
                if index:
                    self.events.append(("move", x, y))
                raise

    @staticmethod
    def _point(x: int, y: int) -> None:
        for value in (x, y):
            if isinstance(value, bool) or not isinstance(value, int):
                raise DesktopError("unsupported", "coordinates must be integers")

    def click(self, x: int, y: int, kind: ClickKind, still_ok: StillOk) -> None:
        if kind not in ("left", "double", "right", "hover"):
            raise DesktopError("unsupported", f"unknown click kind '{kind}'")
        self._point(x, y)
        self._batches_for(still_ok, 1 if kind == "hover" else 2, x, y)
        self.events.append(("click", x, y, kind))

    def drag(self, points: Sequence[tuple[int, int]], still_ok: StillOk) -> None:
        _validate_drag(points)
        self._batch(still_ok)
        self.events.append(("move", *points[0]))
        self._batch(still_ok)
        self.events.append(("down",))
        try:
            for point in points[1:]:
                self._batch(still_ok)
                self.events.append(("move", *point))
            self._batch(still_ok)
        finally:
            self.events.append(("up",))

    def wheel(
        self, x: int, y: int, direction: ScrollDirection, notches: int, still_ok: StillOk
    ) -> None:
        if direction not in ("up", "down", "left", "right"):
            raise DesktopError("unsupported", f"unknown direction '{direction}'")
        if not 1 <= notches <= MAX_NOTCHES:
            raise DesktopError("unsupported", f"notches must be 1..{MAX_NOTCHES}")
        self._point(x, y)
        self._batches_for(still_ok, 1 + -(-notches // _WHEEL_BATCH), x, y)
        self.events.append(("wheel", x, y, direction, notches))

    def type_text(self, text: str, still_ok: StillOk) -> None:
        for chunk in plan_text(text):
            self._batch(still_ok)
            self.events.append(("type", chunk))

    def key(self, chord: str, still_ok: StillOk) -> None:
        for _ in range(len(parse_chord(chord))):
            self._batch(still_ok)
        self.events.append(("key", chord.strip().lower()))

    def simulate_takeover(self) -> None:
        self._seq += 1
        self._active = True

    def user_active(self) -> bool:
        if self._active and self._detected_seq is None:
            self._detected_seq = self._seq
        elif not self._active:
            self._detected_seq = None
        return self._active

    def acknowledge_takeover(self) -> None:
        if self._detected_seq == self._seq:
            self._active = False
        self._detected_seq = None

    def set_ui_prompt(self, enabled: bool) -> None:
        pass

    def mark_idle(self) -> None:
        self._active = False

    @property
    def typed(self) -> str:
        return "".join(str(e[1]) for e in self.events if e[0] == "type")
