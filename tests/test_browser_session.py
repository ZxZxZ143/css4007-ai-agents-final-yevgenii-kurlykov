"""Profile session: threading, restart, tabs and guards with fakes; real Chromium when present."""

import functools
import http.server
import sys
import threading
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from deskpilot.adapters.base import ToolError
from deskpilot.adapters.browser import NetworkGuard, TabInfo
from deskpilot.adapters.browser_session import (
    PROFILE_DIR,
    ProfileLayer,
    ProfileSession,
    profile_locked,
    start_login_browser,
)
from deskpilot.adapters.system import checked_http_url

PUBLIC = "https://site.example/"


class FakePage:
    def __init__(self, ctx: "FakeContext", opener: "FakePage | None" = None) -> None:
        self.ctx = ctx
        self._opener = opener
        self.url = "about:blank"
        self.closed = False
        self.fronted = 0

    def is_closed(self) -> bool:
        return self.closed

    def on(self, _event: str, _handler: Any) -> None:
        pass

    def opener(self) -> "FakePage | None":
        return self._opener

    def close(self) -> None:
        self.closed = True
        self.ctx.pages.remove(self)

    def title(self) -> str:
        return f"title of {self.url}"

    def bring_to_front(self) -> None:
        self.fronted += 1

    def goto(self, url: str, **_kw: Any) -> Any:
        self.url = url
        return type("Response", (), {"status": 200})()

    def inner_text(self, _selector: str, **_kw: Any) -> str:
        return "body text"

    def eval_on_selector_all(self, _selector: str, _js: str) -> list[Any]:
        return [["Link", "https://site.example/x"]]


class FakeContext:
    def __init__(self) -> None:
        self.pages: list[FakePage] = []
        self.handlers: dict[str, list[Any]] = {}
        self.routes: list[Any] = []
        self.init_scripts: list[str] = []
        self.dead = False
        self.closed = 0
        self.threads: set[int] = set()

    def on(self, event: str, handler: Any) -> None:
        self.handlers.setdefault(event, []).append(handler)

    def fire(self, event: str, *args: Any) -> None:
        for handler in self.handlers.get(event, []):
            handler(*args)

    def route(self, _pattern: str, handler: Any) -> None:
        self.routes.append(handler)

    def add_init_script(self, script: str) -> None:
        self.init_scripts.append(script)

    def route_web_socket(self, _pattern: str, handler: Any) -> None:
        self.routes.append(handler)

    def cookies(self, _urls: Any = None) -> list[Any]:
        self.threads.add(threading.get_ident())
        if self.dead:
            raise RuntimeError("Target page, context or browser has been closed")
        return []

    def new_page(self, opener: FakePage | None = None) -> FakePage:
        page = FakePage(self, opener)
        self.pages.append(page)
        self.fire("page", page)
        return page

    def kill(self) -> None:
        """The user closes the window."""
        self.dead = True
        self.fire("close", self)

    def close(self) -> None:
        self.closed += 1
        self.dead = True


class FakeLauncher:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple[Path, str, bool]] = []
        self.contexts: list[FakeContext] = []

    def __call__(self, profile: Path, channel: str, headless: bool) -> tuple[Any, Any]:
        self.calls.append((profile, channel, headless))
        if self.error is not None:
            raise self.error
        ctx = FakeContext()
        ctx.new_page()
        self.contexts.append(ctx)
        return type("Pw", (), {"stop": lambda self: None})(), ctx


def make(tmp_path: Path, **kw: Any) -> tuple[ProfileSession, FakeLauncher]:
    launcher = kw.pop("launcher", None) or FakeLauncher()
    session = ProfileSession(profile_dir=tmp_path / "profile", launcher=launcher, **kw)
    return session, launcher


@pytest.fixture
def session(tmp_path: Path) -> Iterator[tuple[ProfileSession, FakeLauncher]]:
    s, launcher = make(tmp_path, max_tabs=3)
    yield s, launcher
    s.close()


def test_profile_dir_is_a_constant_under_localappdata() -> None:
    assert PROFILE_DIR.parts[-2:] == ("DeskPilot", "browser-profile")
    assert "Chrome" not in PROFILE_DIR.parts and "Edge" not in PROFILE_DIR.parts


def test_lazy_start_headed_by_default_and_owner_thread(session: Any) -> None:
    s, launcher = session
    assert launcher.calls == []
    owner = s.submit(lambda page: threading.get_ident())
    assert owner != threading.get_ident()
    assert launcher.calls[0][1:] == ("chrome", False)
    assert s.submit(lambda page: threading.get_ident()) == owner
    assert launcher.contexts[0].threads == {owner}


def test_two_threads_share_one_session_in_sequence(session: Any) -> None:
    s, launcher = session
    s.submit(lambda page: setattr(page, "url", "https://site.example/kept"))
    seen: list[Any] = []
    thread = threading.Thread(target=lambda: seen.append(s.submit(lambda page: page.url)))
    thread.start()
    thread.join()
    assert seen == ["https://site.example/kept"]
    assert len(launcher.calls) == 1


def test_timeout_is_a_typed_error(session: Any) -> None:
    s, _ = session
    release = threading.Event()
    with pytest.raises(ToolError) as exc:
        s.submit(lambda page: release.wait(5), timeout_s=0.1)
    release.set()
    assert exc.value.kind == "timeout" and exc.value.retryable
    assert s.submit(lambda page: 1) == 1  # the owner thread recovers


def test_tool_error_from_the_callable_passes_through(session: Any) -> None:
    s, _ = session

    def boom(_page: Any) -> None:
        raise ToolError("not_found", "nope")

    with pytest.raises(ToolError) as exc:
        s.submit(boom)
    assert exc.value.kind == "not_found"


def test_window_closed_by_user_is_restarted(session: Any) -> None:
    s, launcher = session
    s.submit(lambda page: None)
    launcher.contexts[0].kill()
    s.submit(lambda page: None)
    assert len(launcher.calls) == 2 and launcher.contexts[0].closed == 1


def test_crash_during_a_call_fails_once_then_restarts(session: Any) -> None:
    s, launcher = session

    def crash(_page: Any) -> None:
        launcher.contexts[0].dead = True
        raise RuntimeError("Target closed")

    with pytest.raises(ToolError) as exc:
        s.submit(crash)
    assert exc.value.kind == "transient"
    s.submit(lambda page: None)
    assert len(launcher.calls) == 2


def test_unsupported_channel_is_typed_and_not_replaced(tmp_path: Path) -> None:
    launcher = FakeLauncher(Exception("Chromium distribution 'msedge' is not found at C:\\x"))
    s, _ = make(tmp_path, channel="msedge", launcher=launcher)
    for _ in range(2):
        with pytest.raises(ToolError) as exc:
            s.submit(lambda page: None)
        assert exc.value.kind == "unsupported" and "msedge" in exc.value.message
    assert {c[1] for c in launcher.calls} == {"msedge"}
    s.close()


def test_missing_playwright_is_unsupported(tmp_path: Path) -> None:
    s, _ = make(tmp_path, launcher=FakeLauncher(ImportError("playwright")))
    with pytest.raises(ToolError) as exc:
        s.submit(lambda page: None)
    assert exc.value.kind == "unsupported" and "playwright" in exc.value.message
    s.close()


def test_locked_profile_is_unsupported_and_nothing_launches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("deskpilot.adapters.browser_session.profile_locked", lambda _p: True)
    s, launcher = make(tmp_path)
    with pytest.raises(ToolError) as exc:
        s.submit(lambda page: None)
    assert exc.value.kind == "unsupported" and "in use" in exc.value.message
    assert launcher.calls == []
    s.close()


def test_profile_locked_detection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert not profile_locked(tmp_path)
    (tmp_path / "lockfile").write_bytes(b"")
    assert not profile_locked(tmp_path)

    def denied(*_a: object, **_k: object) -> None:
        raise PermissionError

    monkeypatch.setattr(Path, "open", denied)
    assert profile_locked(tmp_path)


def test_close_is_idempotent_and_a_later_call_restarts(session: Any) -> None:
    s, launcher = session
    s.close()  # never started
    s.submit(lambda page: None)
    s.close()
    s.close()
    assert launcher.contexts[0].closed == 1
    s.submit(lambda page: None)
    assert len(launcher.calls) == 2


def test_guard_is_installed_before_any_run_check(session: Any) -> None:
    s, launcher = session
    s.submit(lambda page: None)
    assert len(launcher.contexts[0].routes) == 2  # requests and WebSockets


def test_popups_become_tabs_up_to_the_limit_and_hand_opened_tabs_are_free(session: Any) -> None:
    s, launcher = session
    s.submit(lambda page: None)
    ctx = launcher.contexts[0]
    first = ctx.pages[0]
    for _ in range(4):
        ctx.new_page(opener=first)  # target=_blank
    assert len(ctx.pages) == 1 + 3  # only 3 popup tabs allowed
    for _ in range(3):
        ctx.new_page()  # opened by hand
    assert len(ctx.pages) == 7


def test_tab_listing_open_select_close(session: Any) -> None:
    s, launcher = session
    assert [t.index for t in s.list_tabs()] == [0]
    index = s.open_tab()
    assert index == 1 and isinstance(s.list_tabs()[1], TabInfo)
    assert s.submit(lambda page: page) is launcher.contexts[0].pages[1]  # new tab is active
    s.select_tab(0)
    assert s.submit(lambda page: page) is launcher.contexts[0].pages[0]
    s.close_tab(1)
    assert len(s.list_tabs()) == 1
    with pytest.raises(ToolError) as last:
        s.close_tab(0)
    assert last.value.kind == "permission"
    with pytest.raises(ToolError) as bad:
        s.select_tab(7)
    assert bad.value.kind == "invalid_args"


def test_agent_cannot_close_a_tab_it_did_not_open(session: Any) -> None:
    s, launcher = session
    s.open_tab()
    launcher.contexts[0].new_page()  # opened by the user
    with pytest.raises(ToolError) as exc:
        s.close_tab(2)
    assert exc.value.kind == "permission"
    popup = launcher.contexts[0].new_page(opener=launcher.contexts[0].pages[0])
    s.close_tab(launcher.contexts[0].pages.index(popup))  # page-opened tabs can be closed


def test_open_tab_respects_the_budget(session: Any) -> None:
    s, _ = session
    for _ in range(3):
        s.open_tab()
    with pytest.raises(ToolError) as exc:
        s.open_tab()
    assert exc.value.kind == "permission"


def _layer(s: ProfileSession) -> ProfileLayer:
    return ProfileLayer(s, checked_http_url)


def test_layer_navigates_and_shares_tabs_between_runs(session: Any) -> None:
    s, launcher = session
    first, second = _layer(s), _layer(s)
    index, page = first.new_tab(PUBLIC + "a", checked_http_url)
    assert index == 1
    assert page.title.startswith("title of") and page.text == "body text"
    assert [t.url for t in second.tabs()][-1] == PUBLIC + "a"
    second.close_tab(1)  # tabs of earlier runs can be freed again
    assert len(first.tabs()) == 1
    assert second.current() is None  # blank first tab is no current page
    first.bring_to_front()
    assert launcher.contexts[0].pages[0].fronted == 1


def test_layer_rejects_denied_urls_before_opening_a_tab(session: Any) -> None:
    s, _ = session
    layer = _layer(s)
    with pytest.raises(ToolError):
        layer.new_tab("http://169.254.169.254/", checked_http_url)
    assert len(layer.tabs()) == 1


def test_failed_navigation_in_a_new_tab_closes_it(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s, _ = session
    layer = _layer(s)
    s.submit(lambda page: None)  # start

    def broken(_url: str, **_k: Any) -> None:
        raise RuntimeError("net::ERR_FAILED")

    monkeypatch.setattr(FakePage, "goto", lambda self, url, **k: broken(url))
    with pytest.raises(ToolError):
        layer.new_tab(PUBLIC, checked_http_url)
    assert len(layer.tabs()) == 1


# --- network guard -------------------------------------------------------------------------


class FakeRoute:
    def __init__(self, url: str, resource_type: str = "document") -> None:
        self.request = type("Request", (), {"url": url, "resource_type": resource_type})()
        self.verdict = ""

    def continue_(self) -> None:
        self.verdict = "continue"

    def abort(self) -> None:
        self.verdict = "abort"


class FakeSocket:
    def __init__(self, url: str) -> None:
        self.url = url
        self.verdict = ""

    def connect_to_server(self) -> None:
        self.verdict = "connect"

    def close(self) -> None:
        self.verdict = "close"


def _resolver(table: dict[str, list[str]], calls: list[str] | None = None) -> Any:
    def resolve(host: str) -> list[str]:
        if calls is not None:
            calls.append(host)
        return table[host]

    return resolve


TABLE = {"good.example": ["93.184.216.34"], "bad.example": ["10.0.0.5"]}


def _guard(**kw: Any) -> NetworkGuard:
    return NetworkGuard(
        allow_loopback=False,
        resolver=_resolver(TABLE),
        check=lambda url: checked_http_url(url),
        **kw,
    )


@pytest.mark.parametrize(
    ("url", "verdict"),
    [
        ("https://good.example/x", "continue"),
        ("https://bad.example/x", "abort"),
        ("file:///C:/Windows/win.ini", "abort"),
        ("http://127.0.0.1/", "abort"),
    ],
)
def test_guard_routes(url: str, verdict: str) -> None:
    route = FakeRoute(url)
    _guard().route(route)
    assert route.verdict == verdict


def test_session_guard_blocks_without_any_run_check(tmp_path: Path) -> None:
    s, launcher = make(tmp_path, resolver=_resolver(TABLE))
    s.submit(lambda page: None)
    handler = launcher.contexts[0].routes[0]
    blocked, allowed = FakeRoute("https://bad.example/"), FakeRoute("https://good.example/")
    handler(blocked)
    handler(allowed)
    assert (blocked.verdict, allowed.verdict) == ("abort", "continue")
    s.close()


@pytest.mark.parametrize(
    ("url", "verdict"),
    [
        ("wss://good.example/socket", "connect"),
        ("ws://good.example/socket", "close"),
        ("wss://bad.example/socket", "close"),
        ("wss://127.0.0.1/socket", "close"),
    ],
)
def test_websockets_only_wss_to_allowed_hosts(url: str, verdict: str) -> None:
    socket = FakeSocket(url)
    _guard(allow_wss=True).websocket(socket)
    assert socket.verdict == verdict


def test_managed_guard_closes_every_websocket() -> None:
    socket = FakeSocket("wss://good.example/socket")
    _guard().websocket(socket)
    assert socket.verdict == "close"


def test_host_decisions_expire() -> None:
    now = [0.0]
    calls: list[str] = []
    guard = NetworkGuard(
        allow_loopback=False,
        resolver=_resolver(TABLE, calls),
        ttl_s=60,
        clock=lambda: now[0],
    )
    assert guard.host_ok("https://good.example/")
    now[0] = 59
    assert guard.host_ok("https://good.example/")
    assert calls == ["good.example"]
    now[0] = 61
    assert guard.host_ok("https://good.example/")
    assert calls == ["good.example", "good.example"]


# --- login command -------------------------------------------------------------------------


def test_login_browser_argv_is_fixed_and_has_no_automation_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exe = tmp_path / "chrome.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr("deskpilot.adapters.browser_session.browser_executable", lambda _c: exe)
    calls: list[tuple[list[str], dict[str, Any]]] = []
    profile = tmp_path / "profile"
    start_login_browser(
        "chrome",
        "https://site.example/login",
        profile_dir=profile,
        popen=lambda argv, **kw: calls.append((argv, kw)),
    )
    argv, kw = calls[0]
    assert argv == [str(exe), f"--user-data-dir={profile}", "https://site.example/login"]
    assert kw["shell"] is False
    assert not any("remote-debugging" in a or "automation" in a for a in argv)


@pytest.mark.parametrize("url", ["file:///C:/x", "javascript:alert(1)", "http://10.0.0.1/"])
def test_login_browser_rejects_bad_urls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    called: list[object] = []
    with pytest.raises(ToolError):
        start_login_browser("chrome", url, profile_dir=tmp_path, popen=called.append)
    assert called == []


def test_login_browser_refuses_a_locked_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exe = tmp_path / "chrome.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr("deskpilot.adapters.browser_session.browser_executable", lambda _c: exe)
    monkeypatch.setattr("deskpilot.adapters.browser_session.profile_locked", lambda _p: True)
    called: list[object] = []
    with pytest.raises(ToolError) as exc:
        start_login_browser("chrome", profile_dir=tmp_path, popen=called.append)
    assert exc.value.kind == "unsupported" and called == []


# --- real Chromium -------------------------------------------------------------------------


def _chromium_ready() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            return Path(pw.chromium.executable_path).exists()
    except Exception:
        return False


needs_chromium = pytest.mark.skipif(not _chromium_ready(), reason="playwright Chromium missing")


@pytest.fixture
def site(tmp_path: Path) -> Iterator[str]:
    root = tmp_path / "site"
    root.mkdir()
    (root / "index.html").write_text("<title>Home</title><p>hello</p>", encoding="utf-8")
    (root / "blank.html").write_text(
        '<title>Blank</title><a id="l" target="_blank" href="/next.html">go</a>', encoding="utf-8"
    )
    (root / "next.html").write_text("<title>Next</title><p>second</p>", encoding="utf-8")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def _real(tmp_path: Path, **kw: Any) -> ProfileSession:
    from deskpilot.adapters.browser_session import launch_playwright

    return ProfileSession(
        profile_dir=tmp_path / "real-profile",
        channel="chromium",
        headless=True,
        allow_loopback=True,
        launcher=launch_playwright,
        **kw,
    )


def _loopback(url: str) -> str:
    return checked_http_url(url, allow_loopback=True)


@needs_chromium
def test_real_two_threads_share_tabs_and_cookies_survive_restart(tmp_path: Path, site: str) -> None:
    session = _real(tmp_path)
    try:
        layer = ProfileLayer(session, _loopback)
        assert layer.goto(f"{site}/index.html", _loopback).title == "Home"
        layer.new_tab(f"{site}/next.html", _loopback)
        result: list[Any] = []

        def other_run() -> None:  # a later run in a different worker thread
            late = ProfileLayer(session, _loopback)
            result.append([t.title for t in late.tabs()])
            result.append(late.current())

        thread = threading.Thread(target=other_run)
        thread.start()
        thread.join()
        assert result[0] == ["Home", "Next"]
        assert result[1] is not None and result[1].title == "Next"
        session.submit(
            lambda page: page.evaluate("document.cookie = 'k=v; max-age=3600; path=/'"), 30
        )
    finally:
        session.close()
    session = _real(tmp_path)
    try:
        layer = ProfileLayer(session, _loopback)
        layer.goto(f"{site}/index.html", _loopback)
        assert session.submit(lambda page: page.evaluate("document.cookie"), 30) == "k=v"
    finally:
        session.close()


@needs_chromium
def test_real_restart_after_window_closed_and_blank_target_becomes_tab(
    tmp_path: Path, site: str
) -> None:
    session = _real(tmp_path, max_tabs=2)
    try:
        layer = ProfileLayer(session, _loopback)
        layer.goto(f"{site}/blank.html", _loopback)
        session.submit(lambda page: page.click("#l"), 30)
        session.submit(lambda page: page.wait_for_timeout(500), 30)
        assert [t.title for t in layer.tabs()] == ["Blank", "Next"]
        session.submit(lambda page: page.context.close(), 30)  # the user closes the window
        assert layer.goto(f"{site}/index.html", _loopback).title == "Home"
        with pytest.raises(ToolError):
            layer.goto(f"{site}/index.html", checked_http_url)  # loopback needs the flag
    finally:
        session.close()


@needs_chromium
def test_real_guard_blocks_private_subresource_between_runs(tmp_path: Path, site: str) -> None:
    (tmp_path / "site" / "img.html").write_text(
        '<title>I</title><img src="http://10.0.0.1/x" onerror="document.title=\'blocked\'">',
        encoding="utf-8",
    )
    session = _real(tmp_path)
    try:
        layer = ProfileLayer(session, _loopback)
        layer.goto(f"{site}/img.html", _loopback)
        session.submit(lambda page: page.wait_for_timeout(700), 30)
        current = layer.current()
        assert current is not None and current.title == "blocked"
    finally:
        session.close()


# --- review fixes --------------------------------------------------------------------------


def test_new_tab_index_is_the_opened_tab_even_if_a_popup_appears(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s, launcher = session
    layer = _layer(s)
    s.submit(lambda page: None)

    def goto_with_popup(self: FakePage, url: str, **_k: Any) -> Any:
        self.url = url
        self.ctx.new_page(opener=self)
        return type("Response", (), {"status": 200})()

    monkeypatch.setattr(FakePage, "goto", goto_with_popup)
    index, _ = layer.new_tab(PUBLIC, checked_http_url)
    assert index == 1 and len(launcher.contexts[0].pages) == 3


@pytest.mark.parametrize("error", ["unsupported", "timeout"])
def test_current_reraises_unsupported_and_timeout(tmp_path: Path, error: str) -> None:
    layer = ProfileLayer(ProfileSession(profile_dir=tmp_path), checked_http_url)

    def fail(_fn: Any, *_a: Any) -> None:
        raise ToolError(error, "x")  # type: ignore[arg-type]

    layer._session.submit = fail  # type: ignore[method-assign]
    with pytest.raises(ToolError):
        layer.current()


def test_persistent_launch_and_managed_launch_keep_the_chromium_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import MagicMock

    from deskpilot.adapters.browser import PlaywrightLayer
    from deskpilot.adapters.browser_session import launch_playwright

    pw = MagicMock()
    sync_api = types.ModuleType("playwright.sync_api")  # a stub: the real package is not needed
    sync_api.sync_playwright = lambda: MagicMock(start=lambda: pw)  # type: ignore[attr-defined]
    package = types.ModuleType("playwright")
    package.sync_api = sync_api  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright", package)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)
    launch_playwright(tmp_path, "chromium", True)
    assert pw.chromium.launch_persistent_context.call_args.kwargs["chromium_sandbox"] is True
    PlaywrightLayer()._start()
    assert pw.chromium.launch.call_args.kwargs["chromium_sandbox"] is True


@pytest.fixture
def watched_site(tmp_path: Path) -> Iterator[tuple[str, list[str]]]:
    """Fixture server that records every requested path."""
    root = tmp_path / "watched"
    root.mkdir()
    (root / "index.html").write_text("<title>Home</title>", encoding="utf-8")
    (root / "later.html").write_text("<title>Later</title>", encoding="utf-8")
    seen: list[str] = []

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a: Any, **k: Any) -> None:
            super().__init__(*a, directory=str(root), **k)

        def do_GET(self) -> None:
            seen.append(self.path)
            super().do_GET()

        def log_message(self, *_a: Any) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", seen
    server.shutdown()
    server.server_close()


def _wait_for(seen: list[str], path: str, seconds: float = 8.0) -> bool:
    import time

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path in seen:
            return True
        time.sleep(0.05)
    return False


@needs_chromium
def test_real_guard_works_while_the_session_is_idle(
    tmp_path: Path, watched_site: tuple[str, list[str]]
) -> None:
    site, seen = watched_site
    session = _real(tmp_path)
    try:
        layer = ProfileLayer(session, _loopback)
        layer.goto(f"{site}/index.html", _loopback)
        script = (
            "setTimeout(() => { const i = new Image();"
            " i.onerror = () => fetch('/blocked').finally(() => {"
            " setTimeout(() => { location.href = '/later.html'; }, 500); });"
            " i.src = 'http://10.0.0.1/x'; }, 500);"
        )
        session.submit(lambda page: page.evaluate(script), 30)
        # no session call from here on: only the idle pump can service the page
        assert _wait_for(seen, "/later.html")
        assert _wait_for(seen, "/blocked")
    finally:
        session.close()
