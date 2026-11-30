"""Apps adapter: open, focus and gracefully close a few allowlisted desktop apps.

Apps are identified by their fixed executable path, never by PATH lookup, and windows are
matched by the real process image path, never by title (titles are untrusted data). All
process and window access goes through the `ProcessLayer` protocol: `Win32ProcessLayer`
for real mode, `MockProcessLayer` (in memory, deterministic) for mock mode. Closing only
posts WM_CLOSE; nothing is ever terminated.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol

from pydantic import BaseModel, ConfigDict, Field

from deskpilot.adapters.base import ToolContext, ToolError, ToolSpec, VerifyResult
from deskpilot.adapters.registry import ToolRegistry
from deskpilot.policy.types import RiskClass
from deskpilot.router import _DENIED_APPS, TOOL_APP_OPEN

TOOL_APP_FOCUS: Final = "app.focus"
TOOL_APP_CLOSE: Final = "app.close"
MAX_CLOSE_WINDOWS: Final = 5
_VERIFY_ATTEMPTS: Final = 8
_VERIFY_PAUSE_S: Final = 0.25
_MOCK_PID_BASE: Final = 1000

# Fixed executables, relative to the Windows directory. No PATH lookup, no shell.
_APP_EXES: Final = {
    "notepad": ("System32", "notepad.exe"),
    "calc": ("System32", "calc.exe"),
    "explorer": ("explorer.exe",),
}


# Shell windows of explorer.exe: never acted on, whatever the app (closing Progman opens the
# shutdown dialog). Apps with an entry in _APP_CLASSES are limited to those window classes.
_SHELL_CLASSES: Final = frozenset(
    c.casefold() for c in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd")
)
_APP_CLASSES: Final = {"explorer": frozenset({"cabinetwclass", "explorewclass"})}


@dataclass(frozen=True)
class Window:
    """A visible top-level window. `image` is the full path of its process executable."""

    hwnd: int
    pid: int
    image: str
    class_name: str = ""


class ProcessLayer(Protocol):
    def launch(self, exe: str) -> int: ...
    def windows(self) -> list[Window]: ...
    def foreground(self) -> Window | None: ...
    def focus(self, win: Window) -> bool: ...
    def close(self, win: Window) -> bool: ...
    def sleep(self, seconds: float) -> None: ...


# -- real layer (Win32 via ctypes) ---------------------------------------------


def _windows_dir() -> str:
    if sys.platform == "win32":
        buf = ctypes.create_unicode_buffer(260)
        n = ctypes.windll.kernel32.GetWindowsDirectoryW(buf, len(buf))  # type: ignore[attr-defined]
        if 0 < n < len(buf):
            return buf.value
    return os.environ.get("SYSTEMROOT") or r"C:\Windows"


_PROCESS_QUERY_LIMITED_INFORMATION: Final = 0x1000
_WM_CLOSE: Final = 0x0010
_SW_RESTORE: Final = 9


class Win32ProcessLayer:
    """Real process and window access. Only usable on Windows; import is safe elsewhere."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise ToolError("unsupported", "real app control needs Windows")
        from ctypes import wintypes

        self._wt = wintypes
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        u, k = self._user32, self._kernel32
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.IsIconic.argtypes = [wintypes.HWND]
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.GetForegroundWindow.restype = wintypes.HWND
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k.CloseHandle.argtypes = [wintypes.HANDLE]

    def launch(self, exe: str) -> int:
        try:
            proc = subprocess.Popen([exe], shell=False, close_fds=True)
        except OSError as exc:
            raise ToolError("internal", "could not start the application") from exc
        code = proc.poll()  # some apps hand off to another process and exit 0; only non-zero fails
        if code not in (None, 0):
            raise ToolError("transient", "application exited with an error")
        return proc.pid

    def _image(self, pid: int) -> str | None:
        handle = self._kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            size = self._wt.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            ok = self._kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
            return buf.value if ok else None
        finally:
            self._kernel32.CloseHandle(handle)

    def _window(self, hwnd: int) -> Window | None:
        pid = self._wt.DWORD()
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        image = self._image(pid.value) if pid.value else None
        if not image:
            return None
        buf = ctypes.create_unicode_buffer(256)
        self._user32.GetClassNameW(hwnd, buf, len(buf))
        return Window(hwnd, pid.value, image, buf.value)

    def windows(self) -> list[Window]:
        found: list[Window] = []

        def visit(hwnd: int, _lparam: int) -> bool:
            if self._user32.IsWindowVisible(hwnd) and (win := self._window(hwnd)):
                found.append(win)
            return True

        proc_type = ctypes.WINFUNCTYPE(self._wt.BOOL, self._wt.HWND, self._wt.LPARAM)  # type: ignore[attr-defined]
        self._user32.EnumWindows(proc_type(visit), 0)
        return found

    def foreground(self) -> Window | None:
        hwnd = self._user32.GetForegroundWindow()
        return self._window(hwnd) if hwnd else None

    def _unchanged(self, win: Window) -> bool:
        """Re-read the handle right before acting: pid, image and class must still match."""
        return self._window(win.hwnd) == win

    def focus(self, win: Window) -> bool:
        if not self._unchanged(win):
            return False
        if self._user32.IsIconic(win.hwnd):
            self._user32.ShowWindow(win.hwnd, _SW_RESTORE)
        return bool(self._user32.SetForegroundWindow(win.hwnd))

    def close(self, win: Window) -> bool:
        return self._unchanged(win) and bool(self._user32.PostMessageW(win.hwnd, _WM_CLOSE, 0, 0))

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


# -- mock layer ---------------------------------------------------------------


class MockProcessLayer:
    """In-memory windows. `calls` records every method used, so tests can prove isolation."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.calls: list[str] = []
        self._windows: list[Window] = []
        self._foreground: int | None = None
        self._next = 1

    def add_window(self, image: str, class_name: str = "") -> Window:
        win = Window(self._next, _MOCK_PID_BASE + self._next, image, class_name)
        self._next += 1
        self._windows.append(win)
        return win

    def launch(self, exe: str) -> int:
        self.calls.append("launch")
        win = self.add_window(exe)
        self._foreground = win.hwnd
        return win.pid

    def windows(self) -> list[Window]:
        self.calls.append("windows")
        return list(self._windows)

    def foreground(self) -> Window | None:
        self.calls.append("foreground")
        return next((w for w in self._windows if w.hwnd == self._foreground), None)

    def focus(self, win: Window) -> bool:
        self.calls.append("focus")
        if win not in self._windows:
            return False
        self._foreground = win.hwnd
        return True

    def close(self, win: Window) -> bool:
        self.calls.append("close")
        before = len(self._windows)
        self._windows = [w for w in self._windows if w != win]
        if self._foreground == win.hwnd:
            self._foreground = None
        return len(self._windows) < before

    def sleep(self, seconds: float) -> None:
        pass


# -- models --------------------------------------------------------------------


class AppArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    app: str = Field(min_length=1, max_length=64)


class AppOpenResult(BaseModel):
    app: str
    pid: int | None = None


class AppFocusResult(BaseModel):
    app: str
    pid: int


class AppCloseResult(BaseModel):
    app: str
    closed: int
    matched: int
    closed_hwnds: list[int] = Field(default_factory=list, max_length=MAX_CLOSE_WINDOWS)


# -- tools ---------------------------------------------------------------------


def _exe_path(key: str) -> str:
    return os.path.normcase(os.path.normpath(Path(_windows_dir(), *_APP_EXES[key])))


def _app_key(args: AppArgs, ctx: ToolContext) -> str:
    key = args.app.lower().removesuffix(".exe")
    allowed = {a.lower().removesuffix(".exe") for a in ctx.settings.app_allowlist}
    if key in _DENIED_APPS or key not in allowed or key not in _APP_EXES:
        raise ToolError("unsupported", "application is not allowed")
    return key


def _matching(layer: ProcessLayer, key: str) -> list[Window]:
    exe = _exe_path(key)
    classes = _APP_CLASSES.get(key)
    return [
        w
        for w in layer.windows()
        if os.path.normcase(os.path.normpath(w.image)) == exe
        and w.class_name.casefold() not in _SHELL_CLASSES
        and (classes is None or w.class_name.casefold() in classes)
    ]


class AppTools:
    """The three app tools bound to a mock and a real process layer."""

    def __init__(self, mock: ProcessLayer, real: ProcessLayer | None) -> None:
        self._mock = mock
        self._real = real

    def _layer(self, ctx: ToolContext) -> ProcessLayer:
        if ctx.mode == "mock":
            return self._mock
        return self._real if self._real is not None else Win32ProcessLayer()

    def _wait_until(self, layer: ProcessLayer, done: Callable[[], bool]) -> bool:
        for _ in range(_VERIFY_ATTEMPTS):
            if done():
                return True
            layer.sleep(_VERIFY_PAUSE_S)
        return done()

    def open(self, args: AppArgs, ctx: ToolContext) -> AppOpenResult:
        key = _app_key(args, ctx)
        pid = self._layer(ctx).launch(str(Path(_windows_dir(), *_APP_EXES[key])))
        return AppOpenResult(app=key, pid=pid)

    def focus(self, args: AppArgs, ctx: ToolContext) -> AppFocusResult:
        key = _app_key(args, ctx)
        layer = self._layer(ctx)
        found = _matching(layer, key)
        if not found:
            raise ToolError("not_found", "no window of this application is open")
        if not layer.focus(found[0]):
            raise ToolError("transient", "the window could not be brought to the front")
        return AppFocusResult(app=key, pid=found[0].pid)

    def close(self, args: AppArgs, ctx: ToolContext) -> AppCloseResult:
        key = _app_key(args, ctx)
        layer = self._layer(ctx)
        found = _matching(layer, key)
        if not found:
            raise ToolError("not_found", "no window of this application is open")
        done = [w.hwnd for w in found[:MAX_CLOSE_WINDOWS] if layer.close(w)]
        return AppCloseResult(app=key, closed=len(done), matched=len(found), closed_hwnds=done)

    @staticmethod
    def _verdict(ok: bool, good: str, bad: str) -> VerifyResult:
        return VerifyResult(ok=ok, detail=good if ok else bad)

    def verify_open(self, _args: AppArgs, result: AppOpenResult, ctx: ToolContext) -> VerifyResult:
        layer = self._layer(ctx)
        ok = self._wait_until(layer, lambda: bool(_matching(layer, result.app)))
        return self._verdict(ok, "application window present", "no window of the application")

    def verify_focus(
        self, _args: AppArgs, result: AppFocusResult, ctx: ToolContext
    ) -> VerifyResult:
        layer = self._layer(ctx)

        def foreground_is_app() -> bool:
            top = layer.foreground()
            return top is not None and top.hwnd in {w.hwnd for w in _matching(layer, result.app)}

        ok = self._wait_until(layer, foreground_is_app)
        return self._verdict(ok, "application is in the foreground", "application not in front")

    def verify_close(
        self, _args: AppArgs, result: AppCloseResult, ctx: ToolContext
    ) -> VerifyResult:
        layer = self._layer(ctx)

        def gone() -> bool:
            return not {w.hwnd for w in _matching(layer, result.app)} & set(result.closed_hwnds)

        ok = self._wait_until(layer, gone)
        left = len(_matching(layer, result.app))
        return self._verdict(
            ok and result.closed > 0,
            f"closed windows are gone; {left} still open",
            "a window that was asked to close is still open",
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


def register_app_tools(
    registry: ToolRegistry,
    *,
    mock_layer: ProcessLayer | None = None,
    real_layer: ProcessLayer | None = None,
) -> None:
    """Register app.open, app.focus and app.close. Layers can be injected for tests."""
    tools = AppTools(mock_layer or MockProcessLayer(), real_layer)
    names = "for example notepad or calc"
    for name, description, risk, run, check, result_model in (
        (
            TOOL_APP_OPEN,
            f"Open an allowlisted application by name ({names}).",
            RiskClass.READ,
            tools.open,
            tools.verify_open,
            AppOpenResult,
        ),
        (
            TOOL_APP_FOCUS,
            f"Bring an open allowlisted application to the foreground ({names}).",
            RiskClass.READ,
            tools.focus,
            tools.verify_focus,
            AppFocusResult,
        ),
        (
            TOOL_APP_CLOSE,
            f"Gracefully close up to {MAX_CLOSE_WINDOWS} windows of an allowlisted application "
            f"({names}). Needs user approval.",
            RiskClass.MODIFY,
            tools.close,
            tools.verify_close,
            AppCloseResult,
        ),
    ):
        registry.register(
            ToolSpec(
                name=name,
                description=description,
                args_model=AppArgs,
                result_model=result_model,
                risk=risk,
                execute=run,
                mock=run,
                verify=_safe(check),
            )
        )
