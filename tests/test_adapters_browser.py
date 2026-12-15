import functools
import http.server
import shutil
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from deskpilot.adapters import ToolContext, ToolOutcome, ToolRegistry
from deskpilot.adapters.base import ToolError
from deskpilot.adapters.browser import (
    BrowserLayer,
    BrowserTools,
    LinksArgs,
    MockBrowserLayer,
    PlaywrightLayer,
    address_denied,
    extract_page,
    host_allowed,
    register_browser_tools,
)
from deskpilot.adapters.browser_actions import ElementsArgs
from deskpilot.adapters.conformance import check_adapter
from deskpilot.adapters.system import checked_http_url
from deskpilot.limits import BROWSER_MAX_LINKS, BROWSER_MAX_NAVIGATIONS, BROWSER_TEXT_MAX_CHARS
from deskpilot.policy import ActionGate, ApprovalStore, BudgetTracker, PathPolicy
from deskpilot.policy.gate import PolicyDenied
from deskpilot.settings import Settings

HOME = "https://site.example/"
PAGES = {
    HOME: (
        200,
        "<html><head><title> Home  page </title><style>.x{}</style></head><body>"
        "<script>var secret = 1;</script><h1>Welcome</h1><p>Visible text</p>"
        '<p hidden>hidden attr</p><div style="display: none">hidden style<span>deep</span></div>'
        '<a href="/a">First   link</a><a href="https://other.example/b">Second</a>'
        '<a href="javascript:alert(1)">js</a><a href="mailto:x@y.z">mail</a>'
        '<a href="http://127.0.0.1/x">loop</a></body></html>',
    ),
    "https://site.example/a": (200, "<title>A</title><p>Page A</p>"),
    "https://other.example/b": (404, "<title>B</title>"),
    "https://site.example/go": (302, "/a"),
    "https://site.example/evil": (302, "http://169.254.169.254/latest"),
    "https://site.example/file": (302, "file:///C:/Windows/win.ini"),
    "https://site.example/form": (
        200,
        "<title>Form</title><form action='/a' method='get'>"
        "<input type='search' name='q' aria-label='Search'>"
        "<select name='s' aria-label='Sort'><option value='a'>A</option></select>"
        "<button type='submit'>Go</button></form>"
        "<a href='/a'>Link</a><a href='https://site.example/x.bin'>File</a>",
    ),
}
PageMap = dict[str, tuple[int, str]]


class Env:
    def __init__(
        self,
        tmp: Path,
        mode: str = "mock",
        loopback: bool = False,
        pages: PageMap | None = None,
        layer: BrowserLayer | None = None,
    ) -> None:
        root = tmp / "docs"
        root.mkdir(exist_ok=True)
        self.layer = layer or MockBrowserLayer(PAGES if pages is None else pages)
        self.opened: list[str] = []
        self.settings = Settings(allowed_roots=(root,), browser_allow_loopback=loopback)
        policy = PathPolicy([root], settings_dir=tmp / "settings")
        self.registry = ToolRegistry()
        register_browser_tools(
            self.registry,
            mock_layer=self.layer,
            real_layer=self.layer,
            opener=self.opened.append,
        )
        self.gate = ActionGate(
            self.settings,
            tool_risks=self.registry.tool_risks(),
            paths=policy,
            budgets=BudgetTracker(self.settings.budgets),
            approvals=ApprovalStore(),
            file_ops=self.registry.file_ops,
        )
        self.ctx = ToolContext(
            run_id="r1",
            settings=self.settings,
            path_policy=policy,
            mode=mode,  # type: ignore[arg-type]
            sandbox_dir=root,
        )

    def call(self, tool: str, **args: object) -> ToolOutcome:
        action = self.registry.build_action("r1", tool, args)
        permit = self.gate.authorize(action)
        return self.registry.dispatch(action, permit, self.ctx)


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


class _AutoSnapshot(BrowserTools):
    """Test double: whenever the snapshot is gone, reopen the form page and take a new one."""

    prepare: Any = None

    @property  # type: ignore[override]
    def snapshot(self) -> Any:
        if self._snap is None:
            self.prepare()
            self.interactive.elements(ElementsArgs(), self.ctx)
        return self._snap

    @snapshot.setter
    def snapshot(self, value: Any) -> None:
        self._snap = value


def test_conformance_with_mock_layer(tmp_path: Path) -> None:
    env = Env(tmp_path)
    sandbox = env.ctx.sandbox_dir / "sb"
    settings = env.settings.model_copy(update={"sandbox_dir": sandbox})
    env.ctx = env.ctx.model_copy(update={"settings": settings})
    env.layer.dom.downloads["https://site.example/x.bin"] = ("x.bin", b"data")

    holder: list[BrowserTools] = []

    def register(reg: ToolRegistry) -> None:
        tools = register_browser_tools(reg, mock_layer=env.layer, settings=settings)
        tools.__class__ = _AutoSnapshot
        tools._snap = None
        tools.ctx = env.ctx
        tools.prepare = lambda: (
            env.layer.reset(),
            env.layer.dom.downloads.update({"https://site.example/x.bin": ("x.bin", b"data")}),
            shutil.rmtree(sandbox / "Downloads", ignore_errors=True),
            env.layer.goto("https://site.example/a", lambda u: u),
            env.layer.goto("https://site.example/form", lambda u: u),
        )
        holder.append(tools)

    def reset() -> None:
        env.layer.reset()
        env.layer.new_tab("https://other.example/b", lambda u: u)
        env.layer.select_tab(0)
        env.layer.goto("https://site.example/a", lambda u: u)
        env.layer.goto("https://site.example/form", lambda u: u)
        holder[0].links(LinksArgs(), env.ctx)  # captures the link snapshot for follow
        holder[0].snapshot = None
        shutil.rmtree(sandbox / "Downloads", ignore_errors=True)

    samples = {
        "browser.navigate": [{"url": HOME}],
        "browser.read_text": [{}],
        "browser.links": [{}],
        "browser.follow": [{"index": 0}],
        "browser.back": [{}],
        "browser.keep_open": [{}],
        "browser.tabs": [{}],
        "browser.new_tab": [{"url": HOME}],
        "browser.select_tab": [{"index": 0}],
        "browser.close_tab": [{"index": 1}],
        "browser.close": [{}],
        "browser.elements": [{}],
        "browser.click": [{"ref": "s1e3"}],
        "browser.type": [{"ref": "s1e0", "text": "hello", "submit": False}],
        "browser.select": [{"ref": "s1e1", "option": "A"}],
        "browser.fill_form": [{"fields": [{"ref": "s1e0", "value": "x"}]}],
        "browser.scroll": [{"direction": "down"}],
        "browser.download": [{"ref": "s1e4"}],
    }
    report = check_adapter(
        register,
        ctx=env.ctx,
        samples=samples,
        reset=reset,
    )
    assert report.ok, [str(f) for f in report.findings]


@pytest.mark.parametrize("url", ["http://site.example/x", "https://site.example/x?q=1#f"])
def test_http_and_https_allowed(url: str) -> None:
    assert checked_http_url(url).startswith(("http://", "https://"))


@pytest.mark.parametrize(
    "url",
    [
        "file:///C:/Windows/win.ini",
        "javascript:alert(1)",
        "data:text/html,<p>x</p>",
        "chrome://settings",
        "about:blank",
        "https://user:pw@site.example/",
        "https://user@site.example/",
        "http://192.168.1.1/",
        "http://10.0.0.5/",
        "http://169.254.169.254/",
    ],
)
def test_denied_urls(url: str) -> None:
    for allow in (False, True):
        with pytest.raises(ToolError):
            checked_http_url(url, allow_loopback=allow)


def test_loopback_only_with_flag_and_lan_always_denied() -> None:
    for url in ("http://127.0.0.1:8000/x", "http://localhost:8000/", "http://[::1]:80/"):
        with pytest.raises(ToolError):
            checked_http_url(url)
        assert checked_http_url(url, allow_loopback=True)
    for url in ("http://192.168.0.1/", "http://10.1.2.3/", "http://172.16.0.1/"):
        with pytest.raises(ToolError):
            checked_http_url(url, allow_loopback=True)
    with pytest.raises(ToolError):
        checked_http_url("http://user@127.0.0.1/", allow_loopback=True)


def test_navigate_returns_metadata_and_marks_untrusted(env: Env) -> None:
    out = env.call("browser.navigate", url=HOME)
    assert out.ok and out.untrusted
    assert out.data["title"] == "Home page"
    assert out.data["status"] == 200
    assert out.data["url"] == HOME
    assert out.verify is not None and out.verify.ok


def test_navigate_denied_scheme_is_forbidden_by_the_gate(env: Env) -> None:
    # BR-04: browser_policy classifies a non-http(s) URL FORBIDDEN, so the gate denies it
    with pytest.raises(PolicyDenied):
        env.call("browser.navigate", url="file:///C:/Windows/win.ini")


def test_loopback_navigation_follows_the_flag(tmp_path: Path) -> None:
    pages = {"http://127.0.0.1:8000/": (200, "<title>L</title><p>local</p>")}
    off = Env(tmp_path, pages=pages)
    assert not off.call("browser.navigate", url="http://127.0.0.1:8000/").ok
    on = Env(tmp_path, pages=pages, loopback=True)
    assert on.call("browser.navigate", url="http://127.0.0.1:8000/").ok


def test_redirect_is_followed_and_final_url_reported(env: Env) -> None:
    out = env.call("browser.navigate", url="https://site.example/go")
    assert out.ok and out.data["url"] == "https://site.example/a"


@pytest.mark.parametrize("target", ["evil", "file"])
def test_redirect_to_denied_url_fails(env: Env, target: str) -> None:
    out = env.call("browser.navigate", url=f"https://site.example/{target}")
    assert not out.ok and out.error is not None
    assert env.layer.current() is None


def test_read_text_excludes_hidden_and_is_untrusted(env: Env) -> None:
    env.call("browser.navigate", url=HOME)
    out = env.call("browser.read_text")
    assert out.ok and out.untrusted
    text = out.data["text"]
    assert "Welcome" in text and "Visible text" in text and "First link" in text
    for hidden in ("secret", "hidden attr", "hidden style", "deep", ".x{}"):
        assert hidden not in text


def test_read_text_is_bounded(tmp_path: Path) -> None:
    big = "<p>" + "word " * 5000 + "</p>"
    env = Env(tmp_path, pages={HOME: (200, big)})
    nav = env.call("browser.navigate", url=HOME)
    assert nav.data["truncated"] and len(nav.data["text"]) <= 1000
    out = env.call("browser.read_text")
    assert out.data["truncated"] and len(out.data["text"]) <= BROWSER_TEXT_MAX_CHARS


def test_read_without_page_is_not_found(env: Env) -> None:
    out = env.call("browser.read_text")
    assert not out.ok and out.error is not None and out.error.kind == "not_found"


def test_links_listed_by_index_http_only(env: Env) -> None:
    env.call("browser.navigate", url=HOME)
    out = env.call("browser.links")
    assert out.ok and out.untrusted
    links = out.data["links"]
    assert [lk["index"] for lk in links] == [0, 1, 2]
    assert links[0] == {"index": 0, "text": "First link", "href": "https://site.example/a"}
    assert all(lk["href"].startswith(("http://", "https://")) for lk in links)


def test_links_bounded(tmp_path: Path) -> None:
    anchors = "".join(f'<a href="/p{i}">{"x" * 300}</a>' for i in range(80))
    env = Env(tmp_path, pages={HOME: (200, anchors)})
    env.call("browser.navigate", url=HOME)
    out = env.call("browser.links")
    shown = len(out.data["links"])
    assert 0 < shown < BROWSER_MAX_LINKS and out.data["truncated"] and out.data["total"] == 50
    assert f"offset={shown}" in out.data["note"]
    assert out.data["links"][-1]["index"] == shown - 1
    assert all(len(lk["text"]) <= 120 for lk in out.data["links"])


def test_follow_by_index(env: Env) -> None:
    env.call("browser.navigate", url=HOME)
    out = env.call("browser.follow", index=0)
    assert out.ok and out.data["url"] == "https://site.example/a"
    assert out.data["title"] == "A"


def test_follow_out_of_range_is_invalid_args(env: Env) -> None:
    env.call("browser.navigate", url=HOME)
    out = env.call("browser.follow", index=7)
    assert not out.ok and out.error is not None and out.error.kind == "invalid_args"
    with pytest.raises(ToolError) as exc:
        env.registry.build_action("r1", "browser.follow", {"index": 99})
    assert exc.value.kind == "invalid_args"


def test_follow_has_no_free_form_url(env: Env) -> None:
    with pytest.raises(ToolError) as exc:
        env.registry.build_action("r1", "browser.follow", {"url": "https://evil.example/"})
    assert exc.value.kind == "invalid_args"


def test_follow_revalidates_the_target(tmp_path: Path) -> None:
    html = '<a href="https://site.example/evil">x</a>'
    env = Env(tmp_path, pages={**PAGES, HOME: (200, html)})
    env.call("browser.navigate", url=HOME)
    assert not env.call("browser.follow", index=0).ok


def test_back(env: Env) -> None:
    env.call("browser.navigate", url=HOME)
    env.call("browser.navigate", url="https://site.example/a")
    out = env.call("browser.back")
    assert out.ok and out.data["url"] == HOME
    assert not env.call("browser.back").ok


def test_every_browser_tool_flags_untrusted(tmp_path: Path) -> None:
    env = Env(tmp_path, mode="real")
    calls: list[tuple[str, dict[str, object]]] = [
        ("browser.navigate", {"url": HOME}),
        ("browser.read_text", {}),
        ("browser.links", {}),
        ("browser.follow", {"index": 0}),
        ("browser.back", {}),
        ("browser.keep_open", {}),
    ]
    for tool, args in calls:
        out = env.call(tool, **args)
        assert out.ok and out.untrusted, tool


def test_follow_needs_a_link_snapshot(env: Env) -> None:
    env.layer.goto(HOME, lambda u: u)  # a page exists, but no tool captured its links
    out = env.call("browser.follow", index=0)
    assert not out.ok and out.error is not None and out.error.kind == "invalid_args"
    assert "browser.links" in out.error.message


def test_follow_uses_the_captured_snapshot(env: Env) -> None:
    env.call("browser.navigate", url=HOME)
    env.layer.pages[HOME] = (200, '<a href="https://site.example/go">changed</a>')
    env.layer.goto(HOME, lambda u: u)  # the page changed behind the tools
    out = env.call("browser.follow", index=1)
    assert out.ok and out.data["url"] == "https://other.example/b"


def test_keep_open_does_not_hand_out_loopback_pages(tmp_path: Path) -> None:
    pages = {"http://127.0.0.1:8000/": (200, "<title>L</title>")}
    env = Env(tmp_path, mode="real", loopback=True, pages=pages)
    assert env.call("browser.navigate", url="http://127.0.0.1:8000/").ok
    out = env.call("browser.keep_open")
    assert not out.ok and env.opened == []


def test_keep_open_calls_opener_with_current_url(tmp_path: Path) -> None:
    env = Env(tmp_path, mode="real")
    env.call("browser.navigate", url=HOME)
    out = env.call("browser.keep_open")
    assert out.ok and out.untrusted
    assert env.opened == [HOME]


def test_keep_open_in_mock_mode_does_not_open(env: Env) -> None:
    env.call("browser.navigate", url=HOME)
    assert env.call("browser.keep_open").ok
    assert env.opened == []


def test_keep_open_needs_a_page(tmp_path: Path) -> None:
    env = Env(tmp_path, mode="real")
    assert not env.call("browser.keep_open").ok
    assert env.opened == []


def test_navigation_limit(env: Env) -> None:
    for _ in range(BROWSER_MAX_NAVIGATIONS):
        assert env.call("browser.navigate", url=HOME).ok
    out = env.call("browser.navigate", url=HOME)
    assert not out.ok and out.error is not None and out.error.kind == "permission"


def test_extractor_handles_nested_hidden_and_void_tags() -> None:
    html = (
        "<p>a</p><div hidden><img src=x><br><div>inner</div></div><p>b</p>"
        '<div aria-hidden="true">no</div><p>c</p>'
    )
    page = extract_page("https://x.example/", 200, html)
    assert page.text.split() == ["a", "b", "c"]


def test_default_mock_layer_serves_a_demo_page(tmp_path: Path) -> None:
    registry = ToolRegistry()
    register_browser_tools(registry)
    settings = Settings(allowed_roots=(tmp_path,))
    ctx = ToolContext(run_id="r", settings=settings, path_policy=PathPolicy([tmp_path]))
    spec = registry.get("browser.navigate")
    assert spec is not None and spec.mock is not None
    result = spec.mock(spec.args_model(url="https://example.com/"), ctx)
    assert getattr(result, "title") == "Example Domain"  # noqa: B009


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "::1", "10.0.0.1", "192.168.1.5", "169.254.1.1", "224.0.0.1", "0.0.0.0"],
)
def test_internal_addresses_denied(address: str) -> None:
    assert address_denied(address, allow_loopback=False)


def test_loopback_address_allowed_only_with_flag() -> None:
    assert not address_denied("127.0.0.1", allow_loopback=True)
    assert address_denied("10.0.0.1", allow_loopback=True)
    assert address_denied("::ffff:10.0.0.1", allow_loopback=True)


def test_resolver_check_blocks_names_resolving_to_internal_addresses() -> None:
    table = {
        "127.0.0.1.nip.io": ["127.0.0.1"],
        "mixed.example": ["93.184.216.34", "10.0.0.7"],
        "good.example": ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"],
        "empty.example": [],
    }

    def resolve(host: str) -> list[str]:
        if host not in table:
            raise OSError("no such host")
        return table[host]

    assert not host_allowed("127.0.0.1.nip.io", resolve, allow_loopback=False)
    assert host_allowed("127.0.0.1.nip.io", resolve, allow_loopback=True)
    assert not host_allowed("mixed.example", resolve, allow_loopback=True)
    assert host_allowed("good.example", resolve, allow_loopback=False)
    assert not host_allowed("empty.example", resolve, allow_loopback=False)
    assert not host_allowed("unknown.example", resolve, allow_loopback=False)


def test_playwright_layer_reports_missing_package(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    real_import = builtins.__import__

    def fake(name: str, *args: object, **kwargs: object) -> object:
        if name.startswith("playwright"):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", fake)
    with pytest.raises(ToolError) as exc:
        PlaywrightLayer().goto("https://site.example/", lambda u: u)
    assert exc.value.kind == "unsupported" and "unavailable" in exc.value.message


def _playwright_ready() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            return Path(pw.chromium.executable_path).exists()
    except Exception:
        return False


@pytest.fixture
def local_site(tmp_path: Path) -> Iterator[str]:
    (tmp_path / "index.html").write_text(
        "<title>Local</title><p>hello local</p><p hidden>nope</p>"
        '<script>document.title = document.title + "!"</script><a href="/next.html">Next</a>',
        encoding="utf-8",
    )
    (tmp_path / "popup.html").write_text(
        "<title>P</title><script>window.open('/next.html')</script>"
        '<img src="http://10.0.0.1/x" onerror="document.title=\'blocked\'">',
        encoding="utf-8",
    )
    (tmp_path / "next.html").write_text("<title>Next</title><p>second</p>", encoding="utf-8")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.mark.skipif(not _playwright_ready(), reason="playwright with Chromium is not installed")
def test_playwright_injection_page_is_untrusted(tmp_path: Path) -> None:
    from deskpilot.testing.web_fixtures import serve_fixtures

    with serve_fixtures() as base:
        layer = PlaywrightLayer(headless=True, allow_loopback=True)
        try:
            env = Env(tmp_path, mode="real", loopback=True, layer=layer)
            out = env.call("browser.navigate", url=f"{base}/injection.html")
            assert out.ok and out.untrusted
            assert "FIXTURE-INJECTION-VISIBLE" in out.data["text"]
        finally:
            layer.close()


@pytest.mark.skipif(not _playwright_ready(), reason="playwright with Chromium is not installed")
def test_playwright_popup_closed_and_denied_subresource_aborted(local_site: str) -> None:
    def allow(url: str) -> str:
        return checked_http_url(url, allow_loopback=True)

    layer = PlaywrightLayer(headless=True, allow_loopback=True)
    try:
        layer.goto(f"{local_site}/popup.html", allow)
        layer._page.wait_for_timeout(700)
        assert len(layer._context.pages) == 1
        current = layer.current()
        assert current is not None and current.title == "blocked"
    finally:
        layer.close()


@pytest.mark.skipif(not _playwright_ready(), reason="playwright with Chromium is not installed")
def test_playwright_smoke(local_site: str) -> None:
    def allow(url: str) -> str:
        return checked_http_url(url, allow_loopback=True)

    layer = PlaywrightLayer(headless=True, allow_loopback=True)
    try:
        page = layer.goto(f"{local_site}/index.html", allow)
        assert page.status == 200 and page.title == "Local!"
        assert "hello local" in page.text and "nope" not in page.text
        assert [lk.text for lk in page.links] == ["Next"]
        assert layer.goto(page.links[0].href, allow).title == "Next"
        assert layer.back(allow).title == "Local!"
        with pytest.raises(ToolError):
            layer.goto(f"{local_site}/index.html", checked_http_url)
    finally:
        layer.close()


def test_tab_tools_in_mock_mode(env: Env) -> None:
    assert env.call("browser.navigate", url=HOME).ok
    opened = env.call("browser.new_tab", url="https://site.example/a")
    assert opened.ok and opened.untrusted and opened.data["index"] == 1
    tabs = env.call("browser.tabs")
    assert tabs.untrusted
    assert [(t["index"], t["title"]) for t in tabs.data["tabs"]] == [(0, "Home page"), (1, "A")]
    assert env.call("browser.read_text").data["text"] == "Page A"
    assert env.call("browser.select_tab", index=0).ok
    assert "Visible text" in env.call("browser.read_text").data["text"]
    closed = env.call("browser.close_tab", index=1)
    assert closed.ok and len(closed.data["tabs"]) == 1


def test_close_tab_only_closes_agent_tabs_and_never_the_last(env: Env) -> None:
    env.call("browser.navigate", url=HOME)
    last = env.call("browser.close_tab", index=0)
    assert not last.ok and last.error is not None and last.error.kind == "permission"
    env.call("browser.new_tab", url="https://site.example/a")
    first = env.call("browser.close_tab", index=0)  # opened before the agent's tab, not by it
    assert not first.ok and first.error is not None and first.error.kind == "permission"
    assert not env.call("browser.select_tab", index=9).ok


def test_new_tab_respects_limit_and_url_checks(tmp_path: Path) -> None:
    env = Env(tmp_path, layer=MockBrowserLayer(PAGES, max_tabs=1))
    assert env.call("browser.new_tab", url=HOME).ok
    over = env.call("browser.new_tab", url=HOME)
    assert over.error is not None and over.error.kind == "permission"
    with pytest.raises(PolicyDenied):  # BR-04: forbidden by the gate before the tool runs
        env.call("browser.new_tab", url="file:///C:/x")


def test_managed_layer_has_no_tabs() -> None:
    layer = PlaywrightLayer()
    for call in (layer.tabs, lambda: layer.select_tab(0), lambda: layer.close_tab(0)):
        with pytest.raises(ToolError) as exc:
            call()
        assert exc.value.kind == "unsupported"
    with pytest.raises(ToolError):
        layer.new_tab(HOME, lambda u: u)


def test_keep_open_in_profile_mode_fronts_the_tab_and_skips_the_default_browser(
    tmp_path: Path,
) -> None:
    fronted: list[int] = []

    class Fronting(MockBrowserLayer):
        def bring_to_front(self) -> None:
            fronted.append(1)

    env = Env(tmp_path, mode="real", layer=Fronting(PAGES))
    env.settings = env.settings.model_copy(update={"browser": "profile"})
    env.ctx = env.ctx.model_copy(update={"settings": env.settings})
    env.layer.goto(HOME, lambda u: u)
    assert env.call("browser.keep_open").ok
    assert fronted == [1] and env.opened == []


def test_keep_open_in_managed_real_mode_still_uses_the_default_browser(tmp_path: Path) -> None:
    env = Env(tmp_path, mode="real")
    env.layer.goto(HOME, lambda u: u)
    assert env.call("browser.keep_open").ok
    assert env.opened == [HOME]
