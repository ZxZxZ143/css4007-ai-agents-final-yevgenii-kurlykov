"""Apps adapter: open, focus and gracefully close a few allowlisted desktop apps.

Apps are identified by what the OS vouches for, never by title or process name: packaged
(MSIX/UWP) apps by their package family name, classic apps by the real image path. Windows of
UWP apps are hosted by ApplicationFrameHost; their owner is found through the CoreWindow child.
All process and window access goes through the `ProcessLayer` protocol: `Win32ProcessLayer`
for real mode, `MockProcessLayer` (in memory, deterministic) for mock mode. Closing only
posts WM_CLOSE; nothing is ever terminated.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
import unicodedata
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Protocol

from pydantic import BaseModel, ConfigDict, Field

from deskpilot.adapters.base import Lang, ToolContext, ToolError, ToolSpec, VerifyResult, tr
from deskpilot.adapters.registry import ToolRegistry
from deskpilot.adapters.texts import fit, quote
from deskpilot.policy.types import RiskClass
from deskpilot.router import _DENIED_APPS, TOOL_APP_OPEN

if TYPE_CHECKING:
    from deskpilot.adapters.apptext import TextLayer
    from deskpilot.adapters.launcher import CatalogLayer

TOOL_APP_FOCUS: Final = "app.focus"
TOOL_APP_CLOSE: Final = "app.close"
MAX_CLOSE_WINDOWS: Final = 5
_VERIFY_ATTEMPTS: Final = 8
_VERIFY_PAUSE_S: Final = 0.25
_MOCK_PID_BASE: Final = 1000


@dataclass(frozen=True)
class AppSpec:
    """One allowlistable app: a package family name (packaged) and/or a classic exe path."""

    key: str
    ru: str
    aliases: tuple[str, ...]
    pfn: str | None = None
    aumid: str | None = None
    exe: tuple[str, ...] | None = None  # relative to the Windows directory
    classes: frozenset[str] | None = None  # allowed window classes (casefolded)


# Code constants, not settings. Notepad keeps a classic fallback for systems without the
# packaged app; System32\calc.exe is only a stub on Windows 11, so calc has none.
APPS: Final = {
    spec.key: spec
    for spec in (
        AppSpec(
            "notepad",
            "Блокнот",
            ("блокнот", "notepad", "текстовый редактор", "editor"),
            pfn="Microsoft.WindowsNotepad_8wekyb3d8bbwe",
            aumid="Microsoft.WindowsNotepad_8wekyb3d8bbwe!App",
            exe=("System32", "notepad.exe"),
        ),
        AppSpec(
            "calc",
            "Калькулятор",
            ("калькулятор", "calculator", "calc"),
            pfn="Microsoft.WindowsCalculator_8wekyb3d8bbwe",
            aumid="Microsoft.WindowsCalculator_8wekyb3d8bbwe!App",
        ),
        AppSpec(
            "explorer",
            "Проводник",
            ("проводник", "explorer", "file explorer", "папки"),
            exe=("explorer.exe",),
            classes=frozenset({"cabinetwclass", "explorewclass"}),
        ),
    )
}

# Shell windows of explorer.exe: never acted on, whatever the app (closing Progman opens the
# shutdown dialog). Apps with `classes` are limited to those window classes.
_SHELL_CLASSES: Final = frozenset(
    c.casefold() for c in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd")
)
_FRAME_CLASS: Final = "applicationframewindow"
_CORE_CLASS: Final = "windows.ui.core.corewindow"


@dataclass(frozen=True)
class Window:
    """A visible top-level window.

    `pid` and `image` describe the process that owns the app (for UWP frames, the CoreWindow
    owner, not ApplicationFrameHost). `package` is the OS-reported package family name.
    """

    hwnd: int
    pid: int
    image: str
    class_name: str = ""
    package: str | None = None
    cloaked: bool = False


class ProcessLayer(Protocol):
    def launch(self, spec: AppSpec) -> int: ...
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


def _exe_path(key: str) -> str:
    """Normalised classic image path of an app (a fixed path, never a PATH lookup)."""
    parts = APPS[key].exe
    assert parts is not None
    return os.path.normcase(os.path.normpath(Path(_windows_dir(), *parts)))


_PROCESS_QUERY_LIMITED_INFORMATION: Final = 0x1000
_WM_CLOSE: Final = 0x0010
_SW_RESTORE: Final = 9
_DWMWA_CLOAKED: Final = 14
_PFN_BUFFER: Final = 256
_CLSCTX_LOCAL_SERVER: Final = 4
_COINIT_APARTMENTTHREADED: Final = 2
_CLSID_ACTIVATION_MANAGER: Final = "45BA127D-10A8-46EA-8AB7-56EA9078943C"
_IID_ACTIVATION_MANAGER: Final = "2e941141-7f97-4756-ba1d-9decde894a3d"
_START_ERROR: Final = "could not start the application"


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def parse(cls, text: str) -> _GUID:
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


class Win32ProcessLayer:
    """Real process and window access. Only usable on Windows; import is safe elsewhere."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise ToolError("unsupported", "real app control needs Windows")
        from ctypes import wintypes

        self._wt = wintypes
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._dwm = ctypes.WinDLL("dwmapi")
        self._ole32 = ctypes.WinDLL("ole32")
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
        k.GetPackageFamilyName.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(ctypes.c_uint32),
            wintypes.LPWSTR,
        ]
        k.GetPackageFamilyName.restype = ctypes.c_long
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        self._dwm.DwmGetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        self._dwm.DwmGetWindowAttribute.restype = ctypes.c_long
        self._ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        self._ole32.CoInitializeEx.restype = ctypes.c_long
        self._ole32.CoCreateInstance.argtypes = [
            ctypes.POINTER(_GUID),
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self._ole32.CoCreateInstance.restype = ctypes.c_long

    # -- launch -----------------------------------------------------------------

    def launch(self, spec: AppSpec) -> int:
        """Start an app. The returned pid is informational: it may be a stub or helper."""
        if spec.aumid:
            try:
                return self._activate(spec.aumid)
            except ToolError:
                if spec.exe is None:
                    raise
        return self._popen(_exe_path(spec.key))

    def _popen(self, exe: str) -> int:
        try:
            proc = subprocess.Popen([exe], shell=False, close_fds=True)
        except OSError as exc:
            raise ToolError("internal", _START_ERROR) from exc
        code = proc.poll()  # some apps hand off to another process and exit 0; only non-zero fails
        if code not in (None, 0):
            raise ToolError("transient", "application exited with an error")
        return proc.pid

    def _activate(self, aumid: str) -> int:
        """IApplicationActivationManager::ActivateApplication through raw COM."""
        ole = self._ole32
        initialised = ole.CoInitializeEx(None, _COINIT_APARTMENTTHREADED) in (0, 1)
        try:
            ppv = ctypes.c_void_p()
            hr = ole.CoCreateInstance(
                ctypes.byref(_GUID.parse(_CLSID_ACTIVATION_MANAGER)),
                None,
                _CLSCTX_LOCAL_SERVER,
                ctypes.byref(_GUID.parse(_IID_ACTIVATION_MANAGER)),
                ctypes.byref(ppv),
            )
            if hr != 0 or not ppv.value:
                raise ToolError("internal", _START_ERROR)
            vtable = ctypes.cast(ppv, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
            proto = ctypes.WINFUNCTYPE  # type: ignore[attr-defined]
            activate = proto(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.c_wchar_p,
                ctypes.c_wchar_p,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_uint32),
            )(vtable[3])
            release = proto(ctypes.c_ulong, ctypes.c_void_p)(vtable[2])
            pid = ctypes.c_uint32()
            try:
                hr = activate(ppv, aumid, None, 0, ctypes.byref(pid))
            finally:
                release(ppv)
            if hr != 0:
                raise ToolError("internal", _START_ERROR)
            return pid.value
        finally:
            if initialised:
                ole.CoUninitialize()

    # -- identity ---------------------------------------------------------------

    def _process_info(self, pid: int) -> tuple[str, str | None] | None:
        """(image path, package family name) of a pid. Any API error means no package."""
        handle = self._kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            size = self._wt.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if not self._kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return None
            length = ctypes.c_uint32(_PFN_BUFFER)
            family = ctypes.create_unicode_buffer(_PFN_BUFFER)
            rc = self._kernel32.GetPackageFamilyName(handle, ctypes.byref(length), family)
            return buf.value, ((family.value or None) if rc == 0 else None)
        finally:
            self._kernel32.CloseHandle(handle)

    def _pid(self, hwnd: int) -> int:
        pid = self._wt.DWORD()
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value

    def _class(self, hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(256)
        self._user32.GetClassNameW(hwnd, buf, len(buf))
        return buf.value

    def _enum(self, fn: Callable[..., Any], visit: Callable[[int], bool], *head: int) -> None:
        proc_type = ctypes.WINFUNCTYPE(self._wt.BOOL, self._wt.HWND, self._wt.LPARAM)  # type: ignore[attr-defined]
        # Wrap handles explicitly: without argtypes ctypes would pass them as C int.
        hwnds = [self._wt.HWND(h) for h in head]
        fn(*hwnds, proc_type(lambda hwnd, _lparam: visit(hwnd or 0)), self._wt.LPARAM(0))

    def _core_window_pid(self, frame: int) -> int:
        """Owner pid of the CoreWindow child of a UWP frame; 0 for ghost frames."""
        pids: list[int] = []

        def visit(child: int) -> bool:
            if self._class(child).casefold() == _CORE_CLASS:
                pids.append(self._pid(child))
                return False
            return True

        self._enum(self._user32.EnumChildWindows, visit, frame)
        return pids[0] if pids else 0

    def _cloaked(self, hwnd: int) -> bool:
        value = self._wt.DWORD()
        hr = self._dwm.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(value), 4)
        return hr == 0 and value.value != 0

    def _window(self, hwnd: int) -> Window | None:
        class_name = self._class(hwnd)
        pid = self._pid(hwnd)
        if class_name.casefold() == _FRAME_CLASS:
            pid = self._core_window_pid(hwnd)  # the frame stays the hwnd we act on
        info = self._process_info(pid) if pid else None
        if info is None:
            return None
        return Window(hwnd, pid, info[0], class_name, info[1], self._cloaked(hwnd))

    def windows(self) -> list[Window]:
        found: list[Window] = []

        def visit(hwnd: int) -> bool:
            if self._user32.IsWindowVisible(hwnd) and (win := self._window(hwnd)):
                found.append(win)
            return True

        self._enum(self._user32.EnumWindows, visit)
        return found

    def foreground(self) -> Window | None:
        hwnd = self._user32.GetForegroundWindow()
        return self._window(hwnd) if hwnd else None

    def _unchanged(self, win: Window) -> bool:
        """Re-read the handle right before acting: pid, identity and class must still match."""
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


def _mock_image(spec: AppSpec) -> str:
    if spec.pfn:
        return rf"C:\Program Files\WindowsApps\{spec.pfn}\{spec.key}.exe"
    return _exe_path(spec.key)


class MockProcessLayer:
    """In-memory windows. `calls` records every method used, so tests can prove isolation.

    `launch_hook(layer, spec) -> pid` replaces the default launch to model stub launchers,
    helper pids and window reuse.
    """

    def __init__(self) -> None:
        self.launch_hook: Callable[[MockProcessLayer, AppSpec], int] | None = None
        self.reset()

    def reset(self) -> None:
        self.calls: list[str] = []
        self._windows: list[Window] = []
        self._foreground: int | None = None
        self._next = 1

    def add_window(
        self,
        image: str,
        class_name: str = "",
        package: str | None = None,
        cloaked: bool = False,
        pid: int | None = None,
    ) -> Window:
        win = Window(
            self._next, pid or _MOCK_PID_BASE + self._next, image, class_name, package, cloaked
        )
        self._next += 1
        self._windows.append(win)
        return win

    def launch(self, spec: AppSpec) -> int:
        self.calls.append("launch")
        if self.launch_hook:
            return self.launch_hook(self, spec)
        class_name = sorted(spec.classes)[0] if spec.classes else ""
        win = self.add_window(_mock_image(spec), class_name, spec.pfn)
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


CLOSE_AMBIGUOUS = "multiple windows found; clarify which window to close"
CLOSE_PENDING = "a window that was asked to close is still open"


class AppCloseArgs(AppArgs):
    single_window: bool = False


class AppOpenResult(BaseModel):
    app: str
    pid: int | None = None
    new_hwnds: list[int] = Field(default_factory=list, max_length=MAX_CLOSE_WINDOWS)


class AppFocusResult(BaseModel):
    app: str
    pid: int


class AppCloseResult(BaseModel):
    app: str
    closed: int
    matched: int
    closed_hwnds: list[int] = Field(default_factory=list, max_length=MAX_CLOSE_WINDOWS)


# -- tools ---------------------------------------------------------------------


def _norm(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    return " ".join(folded.split()).removesuffix(".exe")


_ALIASES: Final = {
    _norm(name): spec.key for spec in APPS.values() for name in (spec.key, *spec.aliases)
}
_CATALOG: Final = ", ".join(f"{s.key} ({s.ru})" for s in APPS.values())


def _app_spec(args: AppArgs, ctx: ToolContext) -> AppSpec:
    """Map an id or alias to its spec. Runs before any process call."""
    name = _norm(args.app)
    key = _ALIASES.get(name, name)
    allowed = {_norm(a) for a in ctx.settings.app_allowlist}
    if key in _DENIED_APPS or key not in allowed or key not in APPS:
        ids = ", ".join(sorted(k for k in APPS if k in allowed and k not in _DENIED_APPS))
        raise ToolError(
            "unsupported",
            f"application is not allowed; allowed ids: {ids}. "
            "For any other installed program use app.launch with its name",
        )
    return APPS[key]


def _matches(win: Window, spec: AppSpec) -> bool:
    """Package family name or exact classic image path; never name, title or parent pid."""
    if win.cloaked or win.class_name.casefold() in _SHELL_CLASSES:
        return False
    if spec.classes is not None and win.class_name.casefold() not in spec.classes:
        return False
    if spec.pfn and win.package == spec.pfn:
        return True
    return (
        spec.exe is not None
        and win.package is None
        and os.path.normcase(os.path.normpath(win.image)) == _exe_path(spec.key)
    )


def _matching(layer: ProcessLayer, spec: AppSpec) -> list[Window]:
    return [w for w in layer.windows() if _matches(w, spec)]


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
        spec = _app_spec(args, ctx)
        layer = self._layer(ctx)
        before = {w.hwnd for w in _matching(layer, spec)}
        pid = layer.launch(spec)

        def new() -> list[int]:
            return [w.hwnd for w in _matching(layer, spec) if w.hwnd not in before]

        self._wait_until(layer, lambda: bool(new()))  # the returned pid is not trusted
        return AppOpenResult(app=spec.key, pid=pid, new_hwnds=new()[:MAX_CLOSE_WINDOWS])

    def focus(self, args: AppArgs, ctx: ToolContext) -> AppFocusResult:
        spec = _app_spec(args, ctx)
        layer = self._layer(ctx)
        found = _matching(layer, spec)
        if not found:
            raise ToolError("not_found", "no window of this application is open")
        if not layer.focus(found[0]):
            raise ToolError("transient", "the window could not be brought to the front")
        return AppFocusResult(app=spec.key, pid=found[0].pid)

    def close(self, args: AppCloseArgs, ctx: ToolContext) -> AppCloseResult:
        spec = _app_spec(args, ctx)
        layer = self._layer(ctx)
        found = _matching(layer, spec)
        if not found:
            raise ToolError("not_found", "no window of this application is open")
        if args.single_window and len(found) != 1:
            raise ToolError("invalid_args", CLOSE_AMBIGUOUS)
        done = [w.hwnd for w in found[:MAX_CLOSE_WINDOWS] if layer.close(w)]
        return AppCloseResult(app=spec.key, closed=len(done), matched=len(found), closed_hwnds=done)

    @staticmethod
    def _verdict(ok: bool, good: str, bad: str) -> VerifyResult:
        return VerifyResult(ok=ok, detail=good if ok else bad)

    def verify_open(self, _args: AppArgs, result: AppOpenResult, ctx: ToolContext) -> VerifyResult:
        layer = self._layer(ctx)
        spec = APPS[result.app]
        if result.new_hwnds:
            fresh = set(result.new_hwnds)
            ok = self._wait_until(
                layer, lambda: bool({w.hwnd for w in _matching(layer, spec)} & fresh)
            )
            return self._verdict(ok, "new application window present", "new window is gone")

        def reused_in_front() -> bool:
            top = layer.foreground()
            return top is not None and top.hwnd in {w.hwnd for w in _matching(layer, spec)}

        ok = self._wait_until(layer, reused_in_front)
        return self._verdict(
            ok,
            "no new window; an existing application window is in the foreground",
            "no window of the application",
        )

    def verify_focus(
        self, _args: AppArgs, result: AppFocusResult, ctx: ToolContext
    ) -> VerifyResult:
        layer = self._layer(ctx)
        spec = APPS[result.app]

        def foreground_is_app() -> bool:
            top = layer.foreground()
            return top is not None and top.hwnd in {w.hwnd for w in _matching(layer, spec)}

        ok = self._wait_until(layer, foreground_is_app)
        return self._verdict(ok, "application is in the foreground", "application not in front")

    def verify_close(
        self, _args: AppArgs, result: AppCloseResult, ctx: ToolContext
    ) -> VerifyResult:
        if result.closed == 0:
            return VerifyResult(ok=False, detail="no close request was posted")
        layer = self._layer(ctx)
        spec = APPS[result.app]

        def gone() -> bool:
            return not {w.hwnd for w in _matching(layer, spec)} & set(result.closed_hwnds)

        ok = self._wait_until(layer, gone)
        left = len(_matching(layer, spec))
        return self._verdict(
            ok and result.closed > 0,
            f"closed windows are gone; {left} still open",
            CLOSE_PENDING + "; a save dialog may need your attention",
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


def _close_summary(args: AppCloseArgs, lang: Lang = "en") -> str:
    if args.single_window:
        return fit(
            tr(
                lang,
                f"Close one window of {quote(args.app)}; unsaved work may be lost",
                f"Закрыть одно окно {quote(args.app)}; несохранённая работа может быть потеряна",
            )
        )
    return fit(
        tr(
            lang,
            f"Close the windows of {quote(args.app)} (up to {MAX_CLOSE_WINDOWS}); "
            "unsaved work in them may be lost",
            f"Закрыть окна приложения {quote(args.app)} (не более {MAX_CLOSE_WINDOWS}); "
            "несохранённая работа в них может быть потеряна",
        )
    )


def register_app_tools(
    registry: ToolRegistry,
    *,
    mock_layer: ProcessLayer | None = None,
    real_layer: ProcessLayer | None = None,
    text_mock: TextLayer | None = None,
    text_real: TextLayer | None = None,
    catalog_mock: CatalogLayer | None = None,
    catalog_real: CatalogLayer | None = None,
) -> None:
    """Register the app tools (open, focus, close, launch, type_text, read_text)."""
    from deskpilot.adapters.apptext import register_text_tools
    from deskpilot.adapters.launcher import register_launch_tools

    process_mock = mock_layer or MockProcessLayer()
    tools = AppTools(process_mock, real_layer)
    register_text_tools(
        registry,
        process_mock=process_mock,
        process_real=real_layer,
        text_mock=text_mock,
        text_real=text_real,
    )
    register_launch_tools(
        registry,
        mock_process=process_mock,
        real_process=real_layer,
        mock_catalog=catalog_mock,
        real_catalog=catalog_real,
    )
    names = f"Allowed app ids: {_CATALOG}. Russian and English names are accepted"
    for name, description, risk, run, check, result_model in (
        (
            TOOL_APP_OPEN,
            f"Open an allowlisted application. {names}.",
            RiskClass.READ,
            tools.open,
            tools.verify_open,
            AppOpenResult,
        ),
        (
            TOOL_APP_FOCUS,
            f"Bring an open allowlisted application to the foreground. {names}.",
            RiskClass.READ,
            tools.focus,
            tools.verify_focus,
            AppFocusResult,
        ),
        (
            TOOL_APP_CLOSE,
            f"Gracefully close up to {MAX_CLOSE_WINDOWS} windows of an allowlisted application. "
            f"{names}. Needs user approval.",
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
                args_model=AppCloseArgs if name == TOOL_APP_CLOSE else AppArgs,
                result_model=result_model,
                risk=risk,
                execute=run,
                mock=run,
                verify=_safe(check),
                summary=_close_summary if name == TOOL_APP_CLOSE else None,
            )
        )
