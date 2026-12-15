"""Persistent, visible DeskPilot browser: one long-lived window on its own profile.

`ProfileSession` owns a daemon thread that runs the Playwright sync API; every call from any
thread is marshalled to it (queue + future, bounded wait). Pages, tabs and cookies therefore
survive between agent runs, which the island UI runs in separate worker threads. The profile
is a code constant under %LOCALAPPDATA%\\DeskPilot and never a real Chrome or Edge profile.

The network guard is installed on the context, so it also protects pages the user opens by
hand between runs. No stealth or bot-detection flags are used anywhere. Playwright may keep
downloads, but the `PageGuard` cancels every one that `browser.download` did not ask for, so none
reaches the Downloads folder. Permissions are empty and JS dialogs are dismissed, never accepted.
Residual risk as in `browser.py`: DNS is resolved before the request and again by Chromium.
"""

from __future__ import annotations

import atexit
import concurrent.futures
import contextlib
import os
import queue
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, Final, Literal, TypeVar

from deskpilot.adapters.base import ToolError
from deskpilot.adapters.browser import (
    SNAPSHOT_MAX_ELEMENTS,
    NetworkGuard,
    Page,
    Resolver,
    TabInfo,
    UrlCheck,
    _playwright_error,
    snapshot_page,
    system_resolver,
    tab_info,
)
from deskpilot.adapters.browser_dom import (
    INIT_SCRIPT,
    Effect,
    LiveDriver,
    Operation,
    PageGuard,
    Snapshot,
)
from deskpilot.adapters.system import checked_http_url
from deskpilot.limits import (
    BROWSER_CALL_TIMEOUT_S,
    BROWSER_CLOSE_TIMEOUT_S,
    BROWSER_DOWNLOAD_TIMEOUT_S,
    BROWSER_HOST_CACHE_TTL_S,
    BROWSER_NAV_TIMEOUT_S,
)
from deskpilot.settings import Settings

T = TypeVar("T")
Channel = Literal["chrome", "msedge", "chromium"]
Launcher = Callable[[Path, Channel, bool], tuple[Any, Any]]  # -> (playwright, context)

_LOCAL_APPDATA: Final = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
PROFILE_DIR: Final = _LOCAL_APPDATA / "DeskPilot" / "browser-profile"
_GRACE_S: Final = 30  # the owner thread ends a download by itself before the caller gives up
_CLOSE_CALL_S: Final = 5
_PUMP_S: Final = 0.05  # idle slice: Playwright handlers only run inside Playwright calls
_LOCKED: Final = "the DeskPilot browser profile is in use by another window; close that window"
_EXECUTABLES: Final = {
    "chrome": r"Google\Chrome\Application\chrome.exe",
    "msedge": r"Microsoft\Edge\Application\msedge.exe",
}


def profile_locked(profile_dir: Path) -> bool:
    """True while another browser process holds the profile (Chrome keeps `lockfile` open)."""
    try:
        (profile_dir / "lockfile").open("r+b").close()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return False


def launch_playwright(profile_dir: Path, channel: Channel, headless: bool) -> tuple[Any, Any]:
    from playwright.sync_api import sync_playwright

    pw = sync_playwright().start()
    try:
        context = pw.chromium.launch_persistent_context(
            str(profile_dir),
            channel=None if channel == "chromium" else channel,
            headless=headless,
            no_viewport=not headless,
            chromium_sandbox=True,
            accept_downloads=True,  # the page guard cancels all but the requested download
            permissions=[],
            service_workers="block",
        )
    except BaseException:
        with contextlib.suppress(Exception):
            pw.stop()
        raise
    return pw, context


def _launch_error(channel: str, exc: Exception) -> ToolError:
    text = str(exc).lower()
    if "is not found" in text or "doesn't exist" in text or "distribution" in text:
        return ToolError("unsupported", f"browser '{channel}' is not installed")
    return ToolError("unsupported", f"browser '{channel}' could not start; is the profile in use?")


class ProfileSession:
    """One browser window on the DeskPilot profile, driven from a dedicated owner thread."""

    def __init__(
        self,
        *,
        profile_dir: Path = PROFILE_DIR,
        channel: Channel = "chrome",
        headless: bool = False,
        allow_loopback: bool = False,
        resolver: Resolver = system_resolver,
        max_tabs: int = 5,
        launcher: Launcher = launch_playwright,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._profile_dir = profile_dir
        self._channel: Channel = channel
        self._headless = headless
        self._launcher = launcher
        self._max_tabs = max_tabs
        self._guard = NetworkGuard(
            allow_loopback=allow_loopback,
            resolver=resolver,
            check=lambda url: checked_http_url(url, allow_loopback=allow_loopback),
            allow_wss=True,
            ttl_s=BROWSER_HOST_CACHE_TTL_S,
            clock=clock,
        )
        self.guard = PageGuard()
        self._lock = threading.Lock()
        self._jobs: queue.Queue[Any] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._atexit = False
        # Touched on the owner thread only:
        self._pw: Any = None
        self._context: Any = None
        self._active: Any = None
        self._ctx_closed = False
        self._creating = False
        self._auto: list[Any] = []  # tabs opened by the agent or by pages (not by hand)

    # --- threading -------------------------------------------------------------------------

    def submit(self, fn: Callable[[Any], T], timeout_s: float = BROWSER_CALL_TIMEOUT_S) -> T:
        """Run `fn(active_page)` on the owner thread; start or restart the browser if needed."""
        if threading.current_thread() is self._thread:
            return self._call(fn)
        future: concurrent.futures.Future[T] = concurrent.futures.Future()
        with self._lock:
            if self._thread is None:
                self._jobs = queue.Queue()
                self._thread = threading.Thread(
                    target=self._loop, args=(self._jobs,), name="deskpilot-browser", daemon=True
                )
                self._thread.start()
                if not self._atexit:
                    atexit.register(self.close)
                    self._atexit = True
            jobs = self._jobs
        jobs.put((lambda: self._call(fn), future))
        try:
            return future.result(timeout=timeout_s)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise ToolError("timeout", "the browser did not answer in time") from None

    def _loop(self, jobs: queue.Queue[Any]) -> None:
        while True:
            try:
                job = jobs.get(timeout=_PUMP_S) if self._context is not None else jobs.get()
            except queue.Empty:
                self._pump()
                continue
            if job is None:
                break
            run, future = job
            if not future.set_running_or_notify_cancel():
                continue
            try:
                future.set_result(run())
            except BaseException as exc:  # handed to the caller thread
                future.set_exception(exc)
        self._drop()

    def _pump(self) -> None:
        """Let Playwright run its handlers while idle, so the guard also covers hand browsing."""
        try:
            pages = self._live_pages()
            if pages:
                pages[-1].wait_for_timeout(_PUMP_S * 1000)
            else:
                self._context.cookies([])
        except Exception:  # a closed page or window must not kill the owner thread
            if not self._alive():
                self._drop()

    def close(self) -> None:
        """Close the window and stop the owner thread. Idempotent; a later call restarts."""
        self._stop()

    def _stop(self) -> bool:
        """Close the context cleanly (the profile keeps its cookies) and end the owner thread."""
        with self._lock:
            thread, self._thread = self._thread, None
            jobs = self._jobs
        if thread is None:
            return True
        jobs.put(None)
        thread.join(timeout=BROWSER_CLOSE_TIMEOUT_S)
        return not thread.is_alive()

    def peek(self, fn: Callable[[], T], default: T) -> T:
        """Run `fn` on the owner thread if there is one; never starts a browser.

        A browser that does not answer is an error, never "no browser".
        """
        with self._lock:
            thread, jobs = self._thread, self._jobs
        if thread is None:
            return default
        if threading.current_thread() is thread:
            return fn()
        future: concurrent.futures.Future[T] = concurrent.futures.Future()
        jobs.put((fn, future))
        try:
            return future.result(timeout=_CLOSE_CALL_S)
        except Exception:
            future.cancel()
            raise ToolError("transient", "the DeskPilot browser does not answer", False) from None

    def tab_count(self) -> int:
        """Open tabs, 0 when no window exists. Starts nothing."""
        return self.peek(
            lambda: len(self._live_pages()) if self._context is not None and self._alive() else 0,
            0,
        )

    def shutdown(self) -> bool:
        """Close the whole window. True when it is really gone: thread ended, profile released."""
        stopped = self._stop()
        return stopped and not profile_locked(self._profile_dir)

    # --- owner thread ----------------------------------------------------------------------

    def _call(self, fn: Callable[[Any], T]) -> T:
        page = self._acquire_page()
        try:
            return fn(page)
        except ToolError:
            raise
        except Exception as exc:
            if self._alive():
                raise
            self._drop()
            raise ToolError("transient", "the browser window was closed; try again") from exc

    def _alive(self) -> bool:
        if self._context is None or self._ctx_closed:
            return False
        try:
            self._context.cookies([])  # round trip only; raises when the browser is gone
        except Exception:
            return False
        return not self._ctx_closed

    def _live_pages(self) -> list[Any]:
        return [p for p in self._context.pages if not p.is_closed()]

    def run_if_open(self, fn: Callable[[Any], T]) -> None:
        """Run `fn` on the owner thread only when a browser window exists; never start one."""
        if self._thread is not None and self._context is not None:
            with contextlib.suppress(Exception):
                self.submit(fn, _CLOSE_CALL_S)

    def live_pages(self) -> list[Any]:
        """The open pages; only valid inside a `submit` call (owner thread)."""
        return self._live_pages()

    def activate(self, page: Any) -> None:
        """Make `page` the active tab; only valid inside a `submit` call (owner thread)."""
        self._active = page
        page.bring_to_front()

    def _acquire_page(self) -> Any:
        if self._context is not None and not self._alive():
            self._drop()
        if self._context is None:
            self._start()
        pages = self._live_pages()
        if self._active not in pages:
            self._active = pages[-1] if pages else self._new_page()
        return self._active

    def _start(self) -> None:
        if profile_locked(self._profile_dir):
            raise ToolError("unsupported", _LOCKED)
        self._profile_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._pw, self._context = self._launcher(
                self._profile_dir, self._channel, self._headless
            )
        except ImportError as exc:
            raise ToolError(
                "unsupported", "browser unavailable: playwright is not installed"
            ) from exc
        except Exception as exc:
            raise _launch_error(self._channel, exc) from exc
        self._ctx_closed = False
        try:
            self._guard.install(self._context)
            self._context.add_init_script(INIT_SCRIPT)
            for page in self._live_pages():
                self.guard.attach(page)
            self._context.on("page", self._on_page)
            self._context.on("close", self._on_close)
        except Exception as exc:
            self._drop()
            raise _launch_error(self._channel, exc) from exc

    def _drop(self) -> None:
        context, pw = self._context, self._pw
        self._context = self._pw = self._active = None
        self._auto.clear()
        for closer in (context and context.close, pw and pw.stop):
            if closer:
                with contextlib.suppress(Exception):  # best-effort teardown
                    closer()

    def _on_close(self, _context: Any = None) -> None:
        self._ctx_closed = True

    def _auto_live(self) -> list[Any]:
        self._auto = [p for p in self._auto if not p.is_closed()]
        return self._auto

    def _on_page(self, page: Any) -> None:
        """Pages opened by the agent or by another page count; extra ones are closed."""
        with contextlib.suppress(Exception):
            self.guard.attach(page)
            if not (self._creating or page.opener() is not None):
                return  # opened by hand: not ours to limit
            self._auto.append(page)
            if len(self._auto_live()) > self._max_tabs:
                page.close()

    def _new_page(self) -> Any:
        self._creating = True
        try:
            return self._context.new_page()
        finally:
            self._creating = False

    # --- tabs (each runs on the owner thread) ----------------------------------------------

    def list_tabs(self) -> list[TabInfo]:
        return self.submit(lambda _page: [tab_info(i, p) for i, p in enumerate(self._live_pages())])

    def open_tab(self) -> int:
        """Open a blank tab, make it active and return its index."""

        def run(_page: Any) -> int:
            if len(self._auto_live()) >= self._max_tabs:
                raise ToolError("permission", "tab limit reached")
            page = self._new_page()
            if page not in self._auto:
                self._auto.append(page)
            self._active = page
            return self._live_pages().index(page)

        return self.submit(run)

    def select_tab(self, index: int) -> None:
        def run(_page: Any) -> None:
            self._active = self._page_at(index)
            self._active.bring_to_front()

        self.submit(run)

    def close_tab(self, index: int) -> None:
        """Close a tab opened by the agent or by a page. Hand-opened and the last tab stay."""

        def run(_page: Any) -> None:
            page = self._page_at(index)
            if len(self._live_pages()) <= 1:
                raise ToolError("permission", "the last tab cannot be closed")
            if page not in self._auto_live():
                raise ToolError("permission", "only tabs opened by the agent or a page can close")
            page.close()

        self.submit(run)

    def _page_at(self, index: int) -> Any:
        pages = self._live_pages()
        if not 0 <= index < len(pages):
            raise ToolError("invalid_args", "no such tab")
        return pages[index]


class ProfileLayer:
    """`BrowserLayer` on a shared `ProfileSession`."""

    def __init__(self, session: ProfileSession, check: UrlCheck) -> None:
        self._session = session
        self._check = check
        self._driver = LiveDriver(session.guard, session.live_pages, session.activate)

    def _run(self, fn: Callable[[Any], T], timeout_s: float = BROWSER_CALL_TIMEOUT_S) -> T:
        try:
            return self._session.submit(fn, timeout_s)
        except ToolError:
            raise
        except Exception as exc:
            raise _playwright_error(exc) from exc

    def _load(self, target: str, check: UrlCheck) -> Page:
        def run(page: Any) -> Page:
            response = page.goto(
                target, timeout=BROWSER_NAV_TIMEOUT_S * 1000, wait_until="domcontentloaded"
            )
            return snapshot_page(page, response.status if response else 0, check)

        return self._run(run)

    def goto(self, url: str, check: UrlCheck) -> Page:
        return self._load(check(url), check)

    def back(self, check: UrlCheck) -> Page:
        def run(page: Any) -> Page:
            response = page.go_back(
                timeout=BROWSER_NAV_TIMEOUT_S * 1000, wait_until="domcontentloaded"
            )
            if response is None:
                raise ToolError("not_found", "no earlier page in the history")
            return snapshot_page(page, response.status, check)

        return self._run(run)

    def current(self) -> Page | None:
        def run(page: Any) -> Page | None:
            return None if page.url == "about:blank" else snapshot_page(page, 200, self._check)

        try:
            return self._run(run)
        except ToolError as exc:
            if exc.kind in ("unsupported", "timeout"):
                raise
            return None
        except Exception:  # a page that cannot be read is no current page
            return None

    def tabs(self) -> list[TabInfo]:
        return self._run(lambda _page: self._session.list_tabs())

    def new_tab(self, url: str, check: UrlCheck) -> tuple[int, Page]:
        target = check(url)
        index = self._session.open_tab()
        try:
            return index, self._load(target, check)
        except Exception:
            with contextlib.suppress(ToolError):
                self._session.close_tab(index)
            raise

    def select_tab(self, index: int) -> None:
        self._session.select_tab(index)

    def close_tab(self, index: int) -> None:
        self._session.close_tab(index)

    def elements(self, check: UrlCheck) -> Snapshot:
        return self._run(lambda page: self._driver.elements(page, SNAPSHOT_MAX_ELEMENTS))

    def act(self, op: Operation, check: UrlCheck) -> Effect:
        if op.kind not in ("download", "download_url") or op.save is None:
            return self._run(lambda page: self._driver.act(page, op, check))
        gave_up = threading.Event()
        save = op.save

        def guarded(temp: Path, name: str) -> Any:
            if gave_up.is_set():  # the caller stopped waiting: nothing may be stored later
                raise ToolError("timeout", "the download was abandoned", retryable=False)
            return save(temp, name)

        job = replace(op, save=guarded)
        try:
            return self._run(
                lambda page: self._driver.act(page, job, check),
                BROWSER_CALL_TIMEOUT_S + BROWSER_DOWNLOAD_TIMEOUT_S + _GRACE_S,
            )
        except BaseException:
            gave_up.set()
            raise

    def bring_to_front(self) -> None:
        self._run(lambda page: page.bring_to_front())

    def tab_count(self) -> int:
        return self._session.tab_count()

    def close_browser(self) -> bool:
        self._session.run_if_open(lambda _page: self._driver.release())
        return self._session.shutdown()

    def close(self) -> None:
        """The session is shared and closed at process exit; only the node handles are released."""
        self._session.run_if_open(lambda _page: self._driver.release())


_shared: tuple[tuple[Channel, bool, int], ProfileSession] | None = None
_shared_lock = threading.Lock()


def shared_session(*, channel: Channel, allow_loopback: bool, max_tabs: int) -> ProfileSession:
    """The one process-wide session; a different configuration replaces it."""
    global _shared
    key = (channel, allow_loopback, max_tabs)
    with _shared_lock:
        if _shared is None or _shared[0] != key:
            if _shared is not None:
                _shared[1].close()
            _shared = (
                key,
                ProfileSession(channel=channel, allow_loopback=allow_loopback, max_tabs=max_tabs),
            )
        return _shared[1]


def profile_layer(settings: Settings) -> ProfileLayer:
    allow = settings.browser_allow_loopback
    session = shared_session(
        channel=settings.browser_channel,
        allow_loopback=allow,
        max_tabs=settings.budgets.browser_tabs,
    )
    return ProfileLayer(session, lambda url: checked_http_url(url, allow_loopback=allow))


def browser_executable(channel: Channel) -> Path:
    """Path of the installed browser for `channel`; typed error when it is missing."""
    if channel == "chromium":
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as pw:
                path = Path(pw.chromium.executable_path)
        except Exception as exc:
            raise ToolError("unsupported", "Playwright Chromium is not available") from exc
        if path.is_file():
            return path
    else:
        for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(variable)
            if base and (candidate := Path(base) / _EXECUTABLES[channel]).is_file():
                return candidate
    raise ToolError("unsupported", f"browser '{channel}' is not installed")


def start_login_browser(
    channel: Channel,
    url: str | None = None,
    *,
    profile_dir: Path = PROFILE_DIR,
    popen: Callable[..., Any] = subprocess.Popen,
) -> None:
    """Start the browser as an ordinary process on the profile so the user signs in by hand.

    Fixed argv, no shell, no Playwright, no debugging port, no automation flags.
    """
    target = checked_http_url(url) if url else None
    exe = browser_executable(channel)
    if profile_locked(profile_dir):
        raise ToolError("unsupported", _LOCKED)
    profile_dir.mkdir(parents=True, exist_ok=True)
    argv = [str(exe), f"--user-data-dir={profile_dir}"]
    popen(argv + ([target] if target else []), shell=False, close_fds=True)
