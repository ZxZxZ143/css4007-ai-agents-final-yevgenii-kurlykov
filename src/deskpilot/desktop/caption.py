"""Fail-closed recognition and execution of native caption buttons."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from deskpilot.desktop.policy import _refusal
from deskpilot.desktop.types import AppWindow, DesktopError, Rect, UiElement
from deskpilot.desktop.windows import Win32WindowSource, physical_pixels

_NAMES = {
    "minimize": "minimize",
    "свернуть": "minimize",
    "maximize": "maximize",
    "развернуть": "maximize",
    "restore": "restore",
    "восстановить": "restore",
}


class _TitleBarInfoEx(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcTitleBar", wintypes.RECT),
        ("rgstate", wintypes.DWORD * 6),
        ("rgrect", wintypes.RECT * 6),
    ]


def _user32():
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.SendMessageTimeoutW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    user.SendMessageTimeoutW.restype = wintypes.LPARAM
    user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user.GetWindowRect.restype = wintypes.BOOL
    user.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user.GetWindowLongW.restype = ctypes.c_long
    user.IsZoomed.argtypes = [wintypes.HWND]
    user.IsZoomed.restype = wintypes.BOOL
    user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user.ShowWindow.restype = wintypes.BOOL
    return user


def _native(hwnd: int):
    user = _user32()
    dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
    dwm.DwmGetWindowAttribute.argtypes = [
        wintypes.HWND,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    dwm.DwmGetWindowAttribute.restype = ctypes.c_long
    info = _TitleBarInfoEx()
    info.cbSize = ctypes.sizeof(info)
    result = ctypes.c_size_t()
    with physical_pixels():
        if not user.SendMessageTimeoutW(
            hwnd, 0x033F, 0, ctypes.addressof(info), 2, 150, ctypes.byref(result)
        ):
            return None
        frame, bounds = wintypes.RECT(), wintypes.RECT()
        if (
            not user.GetWindowRect(hwnd, ctypes.byref(frame))
            or dwm.DwmGetWindowAttribute(hwnd, 5, ctypes.byref(bounds), ctypes.sizeof(bounds)) != 0
        ):
            return None
        bounds = Rect(
            frame.left + bounds.left,
            frame.top + bounds.top,
            frame.left + bounds.right,
            frame.top + bounds.bottom,
        )
        style = user.GetWindowLongW(hwnd, -16)
        rects = tuple(Rect(r.left, r.top, r.right, r.bottom) for r in info.rgrect)
        return style, bool(user.IsZoomed(hwnd)), tuple(info.rgstate), rects, bounds


def caption_action(win: AppWindow, el: UiElement) -> str | None:
    try:
        current = Win32WindowSource().window(win.hwnd)
        if (
            not win.same_window(current)
            or current is None
            or _refusal(current)
            or not current.foreground
            or current.minimized
        ):
            return None
        action = _NAMES.get(el.name.strip().casefold())
        if (
            not action
            or el.role.casefold() != "button"
            or not el.enabled
            or el.offscreen
            or el.password
            or "invoke" not in el.actions
        ):
            return None
        native = _native(win.hwnd)
        if native is None:
            return None
        style, zoomed, states, rects, bounds = native
        if style & 0x00C30000 != 0x00C30000:
            return None
        if (action == "maximize" and zoomed) or (action == "restore" and not zoomed):
            return None
        index = 2 if action == "minimize" else 3
        target = rects[index]
        if states[index] & (0x1 | 0x8000 | 0x10000) or target.width <= 0 or target.height <= 0:
            return None
        close = rects[5]
        if (
            bounds.width <= 0
            or bounds.height <= 0
            or target.left < bounds.left
            or target.top < bounds.top
            or target.right > bounds.right
            or target.bottom > bounds.bottom
            or close.width <= 0
            or close.height <= 0
            or states[5] & (0x1 | 0x8000 | 0x10000)
            or (
                target.left < close.right
                and close.left < target.right
                and target.top < close.bottom
                and close.top < target.bottom
            )
        ):
            return None
        if all(
            abs(a - b) <= 1
            for a, b in zip(
                (el.rect.left, el.rect.top, el.rect.right, el.rect.bottom),
                (target.left, target.top, target.right, target.bottom),
                strict=True,
            )
        ):
            return action
        return None
    except (AttributeError, DesktopError, OSError, RuntimeError, ValueError):
        return None


def perform_caption(win: AppWindow, el: UiElement, expected: str) -> bool:
    if expected not in {"minimize", "maximize", "restore"} or caption_action(win, el) != expected:
        return False
    try:
        user = _user32()
        current = Win32WindowSource().window(win.hwnd)
        if (
            not win.same_window(current)
            or current is None
            or _refusal(current)
            or not current.foreground
            or current.minimized
        ):
            return False
        user.ShowWindow(win.hwnd, {"minimize": 6, "maximize": 3, "restore": 9}[expected])
        current = Win32WindowSource().window(win.hwnd)
        if not win.same_window(current) or current is None:
            return False
        if expected == "minimize":
            return current.minimized
        return not current.minimized and bool(user.IsZoomed(win.hwnd)) == (expected == "maximize")
    except (AttributeError, DesktopError, OSError, RuntimeError, ValueError):
        return False
