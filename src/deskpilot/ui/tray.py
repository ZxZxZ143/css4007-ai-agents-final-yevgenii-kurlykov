"""System tray icon for the island (ctypes Shell_NotifyIconW, no extra dependencies).

`Tray` maps clicks and menu items to actions and is pure Python. `Win32Tray` is the native
layer: its own hidden window and thread. It is a hidden top-level window and not a
message-only one, because only top-level windows receive the `TaskbarCreated` broadcast
(Explorer restart), after which the icon is added again.
"""

from __future__ import annotations

import ctypes
import logging
import math
import sys
import threading
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Protocol

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

MENU_TOGGLE, MENU_NEW_SESSION, MENU_SETTINGS, MENU_QUIT, MENU_STOP = 1, 2, 3, 4, 5
MENU_ITEMS: tuple[tuple[int, str], ...] = (
    (MENU_TOGGLE, "Показать / скрыть остров"),
    (MENU_NEW_SESSION, "Новый диалог"),
    (MENU_STOP, "Остановить задачу"),
    (MENU_SETTINGS, "Настройки…"),
    (MENU_QUIT, "Выход"),
)
TOOLTIP = "DeskPilot"
ICON_SIZE = 32


@dataclass(frozen=True)
class TrayActions:
    toggle: Callable[[], None]
    new_session: Callable[[], None]
    settings: Callable[[], None]
    quit: Callable[[], None]
    stop: Callable[[], None]  # the emergency stop: run, question, approval, speech, microphone


class NativeTray(Protocol):
    """The Win32 side of the tray (real: Win32Tray, tests: a fake)."""

    def start(self, on_click: Callable[[], None], on_menu: Callable[[int], None]) -> bool: ...

    def stop(self) -> None: ...


class Tray:
    """Left click toggles the island, the menu items run the matching action."""

    def __init__(self, actions: TrayActions, native: NativeTray) -> None:
        self._native = native
        self._by_id: dict[int, Callable[[], None]] = {
            MENU_TOGGLE: actions.toggle,
            MENU_NEW_SESSION: actions.new_session,
            MENU_SETTINGS: actions.settings,
            MENU_QUIT: actions.quit,
            MENU_STOP: actions.stop,
        }

    def start(self) -> bool:
        """False when the icon could not be shown (the app goes on without it)."""
        return self._native.start(self.on_click, self.on_menu)

    def stop(self) -> None:
        """Remove the icon. Idempotent."""
        self._native.stop()

    def on_click(self) -> None:
        self.on_menu(MENU_TOGGLE)

    def on_menu(self, item_id: int) -> None:
        action = self._by_id.get(item_id)
        if action is None:
            return
        try:
            action()
        except Exception:  # an action must not kill the tray thread
            log.warning("tray action %s failed", item_id)


def icon_pixels(size: int = ICON_SIZE) -> bytes:
    """BGRA pixels (top row first) of a round blue orb with a soft edge."""
    centre = (size - 1) / 2
    radius = size / 2 - 1.5
    out = bytearray()
    for y in range(size):
        for x in range(size):
            dist = math.hypot(x - centre, y - centre)
            alpha = max(0.0, min(1.0, radius + 0.5 - dist))
            shade = 1.0 - 0.45 * ((y / size) * 0.7 + (x / size) * 0.3)  # light top-left
            red, green, blue = (round(c * shade) for c in (122, 162, 255))
            out += bytes((blue, green, red, round(alpha * 255)))
    return bytes(out)


# ---- native layer ----

_WM_DESTROY, _WM_CLOSE, _WM_NULL = 0x0002, 0x0010, 0x0000
_WM_LBUTTONUP, _WM_RBUTTONUP = 0x0202, 0x0205
_WM_TRAY = 0x8000 + 1  # WM_APP + 1
_NIM_ADD, _NIM_DELETE = 0, 2
_NIF_MESSAGE, _NIF_ICON, _NIF_TIP = 0x1, 0x2, 0x4
_TPM_RIGHTBUTTON, _TPM_RETURNCMD, _MF_STRING = 0x2, 0x100, 0x0
_WS_POPUP = 0x80000000
_IDC_ARROW = 32512


class _NotifyIconData(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uTimeoutOrVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


class _IconInfo(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


_WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class _WndClass(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HANDLE),
        ("hIcon", wintypes.HANDLE),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HANDLE),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class Win32Tray:
    """One tray icon on its own thread. `stop` removes the icon and ends the thread."""

    def __init__(self, tooltip: str = TOOLTIP) -> None:
        self._tooltip = tooltip
        self._on_click: Callable[[], None] = lambda: None
        self._on_menu: Callable[[int], None] = lambda _id: None
        self._ready = threading.Event()
        self._added = False
        self._thread: threading.Thread | None = None
        self._hwnd: int | None = None
        self._icon: Any = None
        self._taskbar_created = 0
        self._proc: Any = None  # keeps the WNDPROC callback alive
        self._user32: Any = None
        self._shell32: Any = None
        self._gdi32: Any = None

    def start(self, on_click: Callable[[], None], on_menu: Callable[[int], None]) -> bool:
        if not IS_WINDOWS or self._thread is not None:
            return False
        self._on_click, self._on_menu = on_click, on_menu
        self._thread = threading.Thread(target=self._loop, name="tray", daemon=True)
        self._thread.start()
        self._ready.wait(5)
        return self._added

    def stop(self) -> None:
        thread, hwnd = self._thread, self._hwnd
        if thread is None:
            return
        if hwnd:
            self._user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0)
        if thread is not threading.current_thread():
            thread.join(3)
        self._thread = None

    # -- tray thread --

    def _load(self) -> None:
        self._user32 = u = ctypes.WinDLL("user32", use_last_error=True)
        self._shell32 = s = ctypes.WinDLL("shell32", use_last_error=True)
        self._gdi32 = g = ctypes.WinDLL("gdi32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        h, i, b, ptr = wintypes.HWND, ctypes.c_int, wintypes.BOOL, ctypes.c_void_p
        sig: list[tuple[Any, Any, list[Any]]] = [
            (
                u.DefWindowProcW,
                ctypes.c_ssize_t,
                [h, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM],
            ),
            (u.RegisterClassW, wintypes.ATOM, [ctypes.POINTER(_WndClass)]),
            (u.UnregisterClassW, b, [wintypes.LPCWSTR, wintypes.HANDLE]),
            (u.RegisterWindowMessageW, wintypes.UINT, [wintypes.LPCWSTR]),
            (
                u.CreateWindowExW,
                h,
                [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, i, i, i, i]
                + [h, wintypes.HANDLE, wintypes.HANDLE, ptr],
            ),
            (u.DestroyWindow, b, [h]),
            (u.PostMessageW, b, [h, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]),
            (u.PostQuitMessage, None, [i]),
            (u.GetMessageW, i, [ctypes.POINTER(wintypes.MSG), h, wintypes.UINT, wintypes.UINT]),
            (u.TranslateMessage, b, [ctypes.POINTER(wintypes.MSG)]),
            (u.DispatchMessageW, ctypes.c_ssize_t, [ctypes.POINTER(wintypes.MSG)]),
            (u.LoadCursorW, wintypes.HANDLE, [wintypes.HANDLE, ptr]),
            (u.CreatePopupMenu, wintypes.HANDLE, []),
            (u.AppendMenuW, b, [wintypes.HANDLE, wintypes.UINT, ptr, wintypes.LPCWSTR]),
            (
                u.TrackPopupMenu,
                b,
                [wintypes.HANDLE, wintypes.UINT, i, i, i, h, ptr],
            ),
            (u.DestroyMenu, b, [wintypes.HANDLE]),
            (u.GetCursorPos, b, [ctypes.POINTER(wintypes.POINT)]),
            (u.SetForegroundWindow, b, [h]),
            (u.CreateIconIndirect, wintypes.HICON, [ctypes.POINTER(_IconInfo)]),
            (u.DestroyIcon, b, [wintypes.HICON]),
            (s.Shell_NotifyIconW, b, [wintypes.DWORD, ctypes.POINTER(_NotifyIconData)]),
            (g.CreateBitmap, wintypes.HBITMAP, [i, i, wintypes.UINT, wintypes.UINT, ptr]),
            (g.DeleteObject, b, [ptr]),
            (k.GetModuleHandleW, wintypes.HANDLE, [wintypes.LPCWSTR]),
        ]
        for func, restype, argtypes in sig:
            func.restype, func.argtypes = restype, argtypes
        self._kernel32 = k

    def _make_icon(self) -> Any:
        pixels = icon_pixels(ICON_SIZE)
        colour = self._gdi32.CreateBitmap(ICON_SIZE, ICON_SIZE, 1, 32, pixels)
        mask = self._gdi32.CreateBitmap(ICON_SIZE, ICON_SIZE, 1, 1, bytes(ICON_SIZE * 4))
        info = _IconInfo(True, 0, 0, mask, colour)
        icon = self._user32.CreateIconIndirect(ctypes.byref(info))
        self._gdi32.DeleteObject(colour)
        self._gdi32.DeleteObject(mask)
        return icon

    def _data(self, hwnd: int) -> _NotifyIconData:
        data = _NotifyIconData()
        data.cbSize = ctypes.sizeof(_NotifyIconData)
        data.hWnd = hwnd
        data.uID = 1
        data.uFlags = _NIF_MESSAGE | _NIF_ICON | _NIF_TIP
        data.uCallbackMessage = _WM_TRAY
        data.hIcon = self._icon
        data.szTip = self._tooltip[:127]
        return data

    def _add_icon(self, hwnd: int) -> bool:
        return bool(self._shell32.Shell_NotifyIconW(_NIM_ADD, ctypes.byref(self._data(hwnd))))

    def _remove_icon(self, hwnd: int) -> None:
        self._shell32.Shell_NotifyIconW(_NIM_DELETE, ctypes.byref(self._data(hwnd)))

    def _show_menu(self, hwnd: int) -> None:
        user32 = self._user32
        menu = user32.CreatePopupMenu()
        for item_id, label in MENU_ITEMS:
            user32.AppendMenuW(menu, _MF_STRING, item_id, label)
        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        user32.SetForegroundWindow(hwnd)  # otherwise the menu does not close on an outside click
        chosen = user32.TrackPopupMenu(
            menu, _TPM_RIGHTBUTTON | _TPM_RETURNCMD, point.x, point.y, 0, hwnd, None
        )
        user32.PostMessageW(hwnd, _WM_NULL, 0, 0)
        user32.DestroyMenu(menu)
        if chosen:
            self._on_menu(int(chosen))

    def _wnd_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        try:
            if msg == _WM_TRAY:
                if lparam == _WM_LBUTTONUP:
                    self._on_click()
                elif lparam == _WM_RBUTTONUP:
                    self._show_menu(hwnd)
                return 0
            if msg == self._taskbar_created:
                self._add_icon(hwnd)  # Explorer restarted: the old icon is gone
                return 0
            if msg == _WM_CLOSE:
                self._user32.DestroyWindow(hwnd)
                return 0
            if msg == _WM_DESTROY:
                self._remove_icon(hwnd)
                self._user32.PostQuitMessage(0)
                return 0
        except Exception:
            log.warning("tray message %s failed", msg)
        return int(self._user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    def _loop(self) -> None:
        try:
            self._run()
        except Exception:
            log.warning("tray thread failed")
        finally:
            self._ready.set()

    def _run(self) -> None:
        self._load()
        user32 = self._user32
        instance = self._kernel32.GetModuleHandleW(None)
        class_name = f"DeskPilotTray{threading.get_ident()}"
        self._proc = _WNDPROC(self._wnd_proc)
        wc = _WndClass()
        wc.lpfnWndProc = self._proc
        wc.hInstance = instance
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(_IDC_ARROW))
        wc.lpszClassName = class_name
        if not user32.RegisterClassW(ctypes.byref(wc)):
            return
        try:
            self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
            hwnd = user32.CreateWindowExW(
                0, class_name, TOOLTIP, _WS_POPUP, 0, 0, 0, 0, None, None, instance, None
            )
            if not hwnd:
                return
            self._hwnd = int(hwnd)
            self._icon = self._make_icon()
            self._added = self._add_icon(hwnd)
            self._ready.set()
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._hwnd = None
            if self._icon:
                user32.DestroyIcon(self._icon)
            user32.UnregisterClassW(class_name, instance)
