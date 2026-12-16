"""Win32 helpers for the island window (ctypes only, no shell, no registry).

Pure geometry (`region_rect`, `top_centre`, `parse_hotkey`) works everywhere. Everything that
touches a window raises `Win32Unavailable` on other platforms.
"""

from __future__ import annotations

import ctypes
import math
import sys
import threading
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

IS_WINDOWS = sys.platform == "win32"

GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000
EX_STYLE_NAMES = {
    WS_EX_TOPMOST: "WS_EX_TOPMOST",
    WS_EX_TOOLWINDOW: "WS_EX_TOOLWINDOW",
    WS_EX_APPWINDOW: "WS_EX_APPWINDOW",
    WS_EX_NOACTIVATE: "WS_EX_NOACTIVATE",
}

_HWND_TOPMOST = -1
_SWP_NOSIZE, _SWP_NOMOVE, _SWP_NOZORDER = 0x1, 0x2, 0x4
_SWP_NOACTIVATE, _SWP_FRAMECHANGED, _SWP_SHOWWINDOW = 0x10, 0x20, 0x40
_SW_HIDE, _SW_SHOWNOACTIVATE = 0, 4
_SPI_GETWORKAREA = 0x30
_GA_ROOT = 2
_DWMWA_SYSTEMBACKDROP_TYPE, _DWMSBT_NONE = 38, 1
_WM_HOTKEY, _WM_QUIT = 0x0312, 0x0012
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, _MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000

_MODIFIERS = {"ctrl": MOD_CONTROL, "alt": MOD_ALT, "shift": MOD_SHIFT, "win": MOD_WIN}
_NAMED_KEYS = {"space": 0x20, "esc": 0x1B, "enter": 0x0D, "backspace": 0x08}


class Win32Unavailable(RuntimeError):
    """Raised by window helpers on a platform without Win32."""


# ---- pure geometry ----


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top


@dataclass(frozen=True)
class IslandBox:
    """Island bounding box and corner radius in CSS px, relative to the window client area."""

    x: float
    y: float
    w: float
    h: float
    radius: float


def region_rect(
    box: IslandBox, scale: float, width_px: int, height_px: int, pad_css: float = 1.0
) -> tuple[Rect, int] | None:
    """Device-pixel rounded rect (rect, radius) for SetWindowRgn, clamped to the window.

    `pad_css` keeps the 1px outline of the island inside the region. None means: no valid region.
    """
    values = (box.x, box.y, box.w, box.h, box.radius, scale)
    if not all(math.isfinite(v) for v in values) or scale <= 0 or box.w <= 0 or box.h <= 0:
        return None
    left = max(0, math.floor((box.x - pad_css) * scale))
    top = max(0, math.floor((box.y - pad_css) * scale))
    right = min(width_px, math.ceil((box.x + box.w + pad_css) * scale))
    bottom = min(height_px, math.ceil((box.y + box.h + pad_css) * scale))
    if right <= left or bottom <= top:
        return None
    radius = round((max(0.0, box.radius) + pad_css) * scale)
    return Rect(left, top, right, bottom), min(radius, (right - left) // 2, (bottom - top) // 2)


def top_centre(work: Rect, width_px: int, margin_px: int) -> tuple[int, int]:
    """Top-left corner that centres a window of `width_px` under the top edge of `work`."""
    return work.left + (work.width - width_px) // 2, work.top + margin_px


def parse_hotkey(spec: str) -> tuple[int, int]:
    """'ctrl+alt+space' -> (modifier mask, virtual-key code)."""
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    if len(parts) < 2:
        raise ValueError(f"hotkey needs a modifier and a key: {spec!r}")
    *mods, key = parts
    if not mods or any(m not in _MODIFIERS for m in mods):
        raise ValueError(f"unknown modifier in hotkey: {spec!r}")
    mask = 0
    for m in mods:
        mask |= _MODIFIERS[m]
    if key in _NAMED_KEYS:
        return mask, _NAMED_KEYS[key]
    if len(key) == 1 and key.isascii() and key.isalnum():
        return mask, ord(key.upper())
    if key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 12:
        return mask, 0x70 + int(key[1:]) - 1
    raise ValueError(f"unknown key in hotkey: {spec!r}")


def style_names(ex_style: int) -> list[str]:
    return [name for flag, name in EX_STYLE_NAMES.items() if ex_style & flag]


# ---- Win32 calls ----


class _Rect(ctypes.Structure):
    _fields_ = [(n, wintypes.LONG) for n in ("left", "top", "right", "bottom")]

    def to_rect(self) -> Rect:
        return Rect(self.left, self.top, self.right, self.bottom)


class _Libs:
    user32: Any
    gdi32: Any
    dwmapi: Any


_libs: _Libs | None = None


def _load() -> _Libs:
    global _libs
    if not IS_WINDOWS:
        raise Win32Unavailable("Win32 helpers are available on Windows only")
    if _libs is None:
        libs = _Libs()
        u = libs.user32 = ctypes.WinDLL("user32", use_last_error=True)
        g = libs.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        libs.dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        libs.dwmapi.DwmSetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        h, i, b, ptr = wintypes.HWND, ctypes.c_int, wintypes.BOOL, ctypes.c_void_p
        sig: list[tuple[Any, Any, list[Any]]] = [
            (u.FindWindowW, h, [wintypes.LPCWSTR, wintypes.LPCWSTR]),
            (u.GetWindowLongPtrW, ctypes.c_ssize_t, [h, i]),
            (u.SetWindowLongPtrW, ctypes.c_ssize_t, [h, i, ctypes.c_ssize_t]),
            (u.SetWindowPos, b, [h, h, i, i, i, i, wintypes.UINT]),
            (u.GetWindowRect, b, [h, ctypes.POINTER(_Rect)]),
            (u.SetWindowRgn, i, [h, ptr, b]),
            (u.GetWindowRgnBox, i, [h, ctypes.POINTER(_Rect)]),
            (u.GetDpiForWindow, wintypes.UINT, [h]),
            (u.SystemParametersInfoW, b, [wintypes.UINT, wintypes.UINT, ptr, wintypes.UINT]),
            (u.ShowWindow, b, [h, i]),
            (u.IsWindowVisible, b, [h]),
            (u.SetForegroundWindow, b, [h]),
            (u.WindowFromPoint, h, [wintypes.POINT]),
            (u.GetAncestor, h, [h, wintypes.UINT]),
            (u.GetClassNameW, i, [h, wintypes.LPWSTR, i]),
            (u.RegisterHotKey, b, [h, i, wintypes.UINT, wintypes.UINT]),
            (u.UnregisterHotKey, b, [h, i]),
            (u.GetMessageW, i, [ctypes.POINTER(wintypes.MSG), h, wintypes.UINT, wintypes.UINT]),
            (
                u.PeekMessageW,
                b,
                [ctypes.POINTER(wintypes.MSG), h, wintypes.UINT, wintypes.UINT, wintypes.UINT],
            ),
            (
                u.PostThreadMessageW,
                b,
                [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM],
            ),
            (g.CreateRoundRectRgn, ptr, [i, i, i, i, i, i]),
            (g.DeleteObject, b, [ptr]),
        ]
        for func, restype, argtypes in sig:
            func.restype, func.argtypes = restype, argtypes
        _libs = libs
    return _libs


def _hwnd(value: int) -> wintypes.HWND:
    return wintypes.HWND(value)


def find_window(title: str) -> int | None:
    handle = _load().user32.FindWindowW(None, title)
    return int(handle) if handle else None


def get_ex_style(hwnd: int) -> int:
    return int(_load().user32.GetWindowLongPtrW(_hwnd(hwnd), GWL_EXSTYLE)) & 0xFFFFFFFF


def _set_ex_style(hwnd: int, style: int) -> None:
    user32 = _load().user32
    user32.SetWindowLongPtrW(_hwnd(hwnd), GWL_EXSTYLE, style)
    user32.SetWindowPos(
        _hwnd(hwnd),
        None,
        0,
        0,
        0,
        0,
        _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED,
    )


def make_tool_window(hwnd: int) -> None:
    """No taskbar button and no Alt+Tab entry."""
    _set_ex_style(hwnd, (get_ex_style(hwnd) | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW)


def disable_backdrop(hwnd: int) -> bool:
    """Win 11: no system backdrop (Mica/Acrylic) behind the window; the region is the shape."""
    value = ctypes.c_int(_DWMSBT_NONE)
    result = _load().dwmapi.DwmSetWindowAttribute(
        _hwnd(hwnd), _DWMWA_SYSTEMBACKDROP_TYPE, ctypes.byref(value), ctypes.sizeof(value)
    )
    return result == 0


def set_no_activate(hwnd: int, enabled: bool) -> None:
    """With the flag set, clicking the window never takes the keyboard focus away."""
    style = get_ex_style(hwnd)
    wanted = style | WS_EX_NOACTIVATE if enabled else style & ~WS_EX_NOACTIVATE
    if wanted != style:
        _set_ex_style(hwnd, wanted)


def place_window(hwnd: int, x: int, y: int, width: int, height: int, *, topmost: bool) -> None:
    flags = _SWP_NOACTIVATE | _SWP_SHOWWINDOW
    _load().user32.SetWindowPos(
        _hwnd(hwnd), _hwnd(_HWND_TOPMOST) if topmost else None, x, y, width, height, flags
    )


def bring_to_front(hwnd: int) -> None:
    user32 = _load().user32
    user32.ShowWindow(_hwnd(hwnd), _SW_SHOWNOACTIVATE)
    place_window_topmost(hwnd)
    user32.SetForegroundWindow(_hwnd(hwnd))


def is_visible(hwnd: int) -> bool:
    return bool(_load().user32.IsWindowVisible(_hwnd(hwnd)))


def hide_window(hwnd: int) -> None:
    _load().user32.ShowWindow(_hwnd(hwnd), _SW_HIDE)


def place_window_topmost(hwnd: int) -> None:
    _load().user32.SetWindowPos(
        _hwnd(hwnd),
        _hwnd(_HWND_TOPMOST),
        0,
        0,
        0,
        0,
        _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE,
    )


def window_rect(hwnd: int) -> Rect:
    rect = _Rect()
    _load().user32.GetWindowRect(_hwnd(hwnd), ctypes.byref(rect))
    return rect.to_rect()


def dpi_scale(hwnd: int) -> float:
    dpi = _load().user32.GetDpiForWindow(_hwnd(hwnd))
    return dpi / 96 if dpi else 1.0


def work_area() -> Rect:
    """Primary monitor work area (screen minus taskbar), device pixels."""
    rect = _Rect()
    if not _load().user32.SystemParametersInfoW(_SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        raise OSError("SystemParametersInfoW(SPI_GETWORKAREA) failed")
    return rect.to_rect()


def set_round_region(hwnd: int, rect: Rect, radius: int) -> bool:
    """Clip the window to a rounded rectangle; clicks outside it reach the windows beneath."""
    libs = _load()
    region = libs.gdi32.CreateRoundRectRgn(
        rect.left, rect.top, rect.right + 1, rect.bottom + 1, radius * 2, radius * 2
    )
    if not region:
        return False
    if not libs.user32.SetWindowRgn(_hwnd(hwnd), region, True):
        libs.gdi32.DeleteObject(region)  # the system owns the region only on success
        return False
    return True


def region_box(hwnd: int) -> Rect:
    rect = _Rect()
    _load().user32.GetWindowRgnBox(_hwnd(hwnd), ctypes.byref(rect))
    return rect.to_rect()


def window_at(x: int, y: int) -> tuple[int, str, int]:
    """(hwnd, class name, top-level hwnd) of the window under a screen point."""
    user32 = _load().user32
    handle = user32.WindowFromPoint(wintypes.POINT(x, y))
    if not handle:
        return 0, "", 0
    name = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(handle, name, 256)
    return int(handle), name.value, int(user32.GetAncestor(handle, _GA_ROOT) or 0)


# ---- global hotkey ----


class HotkeyListener:
    """RegisterHotKey in its own thread (it needs its own message loop). `stop` unregisters."""

    def __init__(self, spec: str, callback: Callable[[], None], hotkey_id: int = 0x4450) -> None:
        self._mods, self._vk = parse_hotkey(spec)
        self._callback = callback
        self._id = hotkey_id
        self._ready = threading.Event()
        self._registered = False
        self._thread: threading.Thread | None = None
        self._thread_id = 0

    def start(self) -> bool:
        """Start listening. False when the hotkey is taken or unavailable (the app goes on)."""
        if not IS_WINDOWS:
            return False
        self._thread = threading.Thread(target=self._loop, name="hotkey", daemon=True)
        self._thread.start()
        self._ready.wait(5)
        return self._registered

    def stop(self) -> None:
        thread = self._thread
        if thread is None:
            return
        if self._thread_id:
            _load().user32.PostThreadMessageW(self._thread_id, _WM_QUIT, 0, 0)
        thread.join(3)
        self._thread = None

    def _loop(self) -> None:
        user32 = _load().user32
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # creates the thread message queue
        self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        self._registered = bool(
            user32.RegisterHotKey(None, self._id, self._mods | _MOD_NOREPEAT, self._vk)
        )
        self._ready.set()
        if not self._registered:
            return
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == _WM_HOTKEY and msg.wParam == self._id:
                    try:
                        self._callback()
                    except Exception:  # a failing callback must not kill the listener
                        continue
        finally:
            user32.UnregisterHotKey(None, self._id)
