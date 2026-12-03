import functools
import http.server
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from deskpilot.adapters import ToolContext, ToolOutcome, ToolRegistry
from deskpilot.adapters.base import ToolError
from deskpilot.adapters.browser import (
    MockBrowserLayer,
    PlaywrightLayer,
    extract_page,
    register_browser_tools,
)
from deskpilot.adapters.conformance import check_adapter
from deskpilot.adapters.system import checked_http_url
from deskpilot.limits import BROWSER_MAX_LINKS, BROWSER_MAX_NAVIGATIONS, BROWSER_TEXT_MAX_CHARS
from deskpilot.policy import ActionGate, ApprovalStore, BudgetTracker, PathPolicy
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
}
PageMap = dict[str, tuple[int, str]]


class Env:
    def __init__(
        self,
        tmp: Path,
        mode: str = "mock",
        loopback: bool = False,
        pages: PageMap | None = None,
    ) -> None:
        root = tmp / "docs"
        root.mkdir(exist_ok=True)
        self.layer = MockBrowserLayer(PAGES if pages is None else pages)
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


def test_conformance_with_mock_layer(tmp_path: Path) -> None:
    env = Env(tmp_path)

    def reset() -> None:
        env.layer.reset()
        env.layer.goto("https://site.example/a", lambda u: u)
        env.layer.goto(HOME, lambda u: u)

    samples = {
        "browser.navigate": [{"url": HOME}],
        "browser.read_text": [{}],
        "browser.links": [{}],
        "browser.follow": [{"index": 0}],
        "browser.back": [{}],
        "browser.keep_open": [{}],
    }
    report = check_adapter(
        lambda reg: register_browser_tools(reg, mock_layer=env.layer),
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


def test_navigate_denied_scheme_is_a_tool_error(env: Env) -> None:
    out = env.call("browser.navigate", url="file:///C:/Windows/win.ini")
    assert not out.ok and out.error is not None and out.error.kind == "unsupported"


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
    assert len(out.data["links"]) == BROWSER_MAX_LINKS and out.data["truncated"]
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


def test_keep_open_calls_opener_with_current_url(tmp_path: Path) -> None:
    env = Env(tmp_path, mode="real")
    env.call("browser.navigate", url=HOME)
    out = env.call("browser.keep_open")
    assert out.ok and not out.untrusted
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
    (tmp_path / "next.html").write_text("<title>Next</title><p>second</p>", encoding="utf-8")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.mark.skipif(not _playwright_ready(), reason="playwright with Chromium is not installed")
def test_playwright_smoke(local_site: str) -> None:
    def allow(url: str) -> str:
        return checked_http_url(url, allow_loopback=True)

    layer = PlaywrightLayer(headless=True)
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
