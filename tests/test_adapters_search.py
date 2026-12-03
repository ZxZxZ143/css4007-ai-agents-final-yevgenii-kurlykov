import json
import os
import urllib.error
from collections.abc import Mapping
from pathlib import Path

import pytest

from deskpilot.adapters import ToolContext, ToolOutcome, ToolRegistry
from deskpilot.adapters.base import ToolError
from deskpilot.adapters.conformance import check_adapter
from deskpilot.adapters.search import (
    TAVILY_URL,
    MockSearchProvider,
    SearchHit,
    TavilyProvider,
    fixture_search_provider,
    privacy_violation,
    register_search_tools,
    urllib_transport,
)
from deskpilot.limits import (
    SEARCH_MAX_CALLS_PER_RUN,
    SEARCH_MAX_RESPONSE_BYTES,
    SEARCH_SNIPPET_CHARS,
    SEARCH_TIMEOUT_S,
)
from deskpilot.policy import ActionGate, ApprovalStore, BudgetTracker, PathPolicy
from deskpilot.settings import Settings
from deskpilot.testing.web_fixtures import search_results, serve_fixtures

KEY = "tvly-SECRETKEY1234567890"
PIP_QUERY = "pip install fails on windows"


class FakeTransport:
    def __init__(
        self, status: int = 200, body: object = None, exc: Exception | None = None
    ) -> None:
        self.status = status
        self.body = body if body is not None else {"results": []}
        self.exc = exc
        self.calls: list[tuple[str, Mapping[str, str], bytes, float]] = []

    def __call__(
        self, url: str, headers: Mapping[str, str], body: bytes, timeout: float
    ) -> tuple[int, bytes]:
        self.calls.append((url, headers, body, timeout))
        if self.exc is not None:
            raise self.exc
        raw = self.body if isinstance(self.body, bytes) else json.dumps(self.body).encode()
        return self.status, raw


class Env:
    def __init__(
        self,
        tmp: Path,
        mode: str = "mock",
        real: object = None,
        mock: object = None,
        loopback: bool = False,
    ) -> None:
        root = tmp / "docs"
        root.mkdir(exist_ok=True)
        self.settings = Settings(allowed_roots=(root,), browser_allow_loopback=loopback)
        policy = PathPolicy([root], settings_dir=tmp / "settings")
        self.registry = ToolRegistry()
        register_search_tools(self.registry, mock_provider=mock, real_provider=real)  # type: ignore[arg-type]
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

    def call(self, **args: object) -> ToolOutcome:
        action = self.registry.build_action("r1", "web.search", args)
        permit = self.gate.authorize(action)
        return self.registry.dispatch(action, permit, self.ctx)


def hit(i: int = 0, url: str | None = None, title: str = "T", snippet: str = "S") -> SearchHit:
    return SearchHit(title=f"{title}{i}", url=url or f"https://site.example/{i}", snippet=snippet)


def tavily_env(tmp: Path, transport: FakeTransport, key: str | None = KEY) -> Env:
    return Env(tmp, mode="real", real=TavilyProvider(lambda: key, transport))


# ---- Tavily request / response ----------------------------------------------------------


def test_tavily_request_shape(tmp_path: Path) -> None:
    transport = FakeTransport(body={"results": []})
    out = tavily_env(tmp_path, transport).call(query="hello world", max_results=3)
    assert out.ok
    ((url, headers, body, timeout),) = transport.calls
    assert url == "https://api.tavily.com/search" == TAVILY_URL
    assert headers["Authorization"] == f"Bearer {KEY}"
    assert timeout == SEARCH_TIMEOUT_S == 10
    assert json.loads(body) == {
        "query": "hello world",
        "max_results": 3,
        "search_depth": "basic",
        "include_answer": False,
        "include_raw_content": False,
        "include_images": False,
    }


def test_tavily_parses_and_bounds_results(tmp_path: Path) -> None:
    items = [
        {"title": "A" * 500, "url": "https://a.example/x", "content": "c" * 900, "score": 0.9},
        {"title": "B\nline", "url": "https://b.example/", "content": "short", "score": 0.5},
        "junk",
        {"title": "C", "url": "https://c.example/", "content": "x"},
    ]
    out = tavily_env(tmp_path, FakeTransport(body={"results": items})).call(
        query="q", max_results=2
    )
    rows = out.data["results"]
    assert [r["index"] for r in rows] == [0, 1]
    assert len(rows[0]["title"]) == 200
    assert len(rows[0]["snippet"]) == SEARCH_SNIPPET_CHARS
    assert rows[1]["title"] == "B line"


def test_scheme_and_userinfo_filter(tmp_path: Path) -> None:
    items = [
        {"title": "f", "url": "ftp://a.example/x", "content": ""},
        {"title": "js", "url": "javascript:alert(1)", "content": ""},
        {"title": "file", "url": "file:///C:/Windows/win.ini", "content": ""},
        {"title": "user", "url": "https://user:pw@a.example/x", "content": ""},
        {"title": "lan", "url": "http://192.168.1.1/", "content": ""},
        {"title": "loop", "url": "http://127.0.0.1/", "content": ""},
        {"title": "ok", "url": "http://ok.example/p", "content": ""},
    ]
    out = tavily_env(tmp_path, FakeTransport(body={"results": items})).call(
        query="q", max_results=8
    )
    assert [r["title"] for r in out.data["results"]] == ["ok"]
    assert [r["index"] for r in out.data["results"]] == [0]


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (401, "permission"),
        (403, "permission"),
        (429, "transient"),
        (500, "transient"),
        (503, "transient"),
        (418, "transient"),
    ],
)
def test_status_mapping(tmp_path: Path, status: int, kind: str) -> None:
    out = tavily_env(tmp_path, FakeTransport(status=status)).call(query="q")
    assert not out.ok
    assert out.error is not None
    assert out.error.kind == kind
    assert out.error.retryable == (kind == "transient")
    assert KEY not in out.error.message


@pytest.mark.parametrize("body", [b"not json", {"no": "results"}, {"results": "x"}, b"[1]"])
def test_bad_json_is_transient(tmp_path: Path, body: object) -> None:
    out = tavily_env(tmp_path, FakeTransport(body=body)).call(query="q")
    assert out.error is not None
    assert out.error.kind == "transient"


def test_transport_timeout_is_timeout(tmp_path: Path) -> None:
    out = tavily_env(tmp_path, FakeTransport(exc=TimeoutError(KEY))).call(query="q")
    assert out.error is not None
    assert out.error.kind == "timeout"
    assert out.error.retryable
    assert KEY not in out.error.message


def test_missing_key_is_unsupported_and_makes_no_request(tmp_path: Path) -> None:
    transport = FakeTransport()
    out = tavily_env(tmp_path, transport, key=None).call(query="q")
    assert out.error is not None
    assert out.error.kind == "unsupported"
    assert out.error.message == "web search unavailable: TAVILY_API_KEY is not set"
    assert transport.calls == []


def test_key_never_leaks(tmp_path: Path) -> None:
    transport = FakeTransport(body={"results": [{"title": "t", "url": "https://a.example/"}]})
    provider = TavilyProvider(lambda: KEY, transport)
    assert KEY not in repr(provider)
    assert KEY not in repr(vars(provider))
    env = Env(tmp_path, mode="real", real=provider)
    ok = env.call(query="q")
    assert KEY not in ok.model_dump_json()
    for status in (401, 429, 500):
        transport.status = status
        assert KEY not in env.call(query="q").model_dump_json()
    transport.exc = RuntimeError(KEY)
    with pytest.raises(RuntimeError):  # unexpected errors are the dispatcher's concern, not ours
        provider.search("q", 1)


def test_urllib_transport_bounds_and_maps(monkeypatch: pytest.MonkeyPatch) -> None:
    class Resp:
        status = 200

        def __enter__(self) -> "Resp":
            return self

        def __exit__(self, *a: object) -> None:
            return None

        def read(self, n: int) -> bytes:
            assert n == SEARCH_MAX_RESPONSE_BYTES
            return b"x" * n

    class Opener:
        def __init__(self, behavior: object) -> None:
            self.behavior = behavior

        def open(self, request: object, timeout: float) -> object:
            assert timeout == 10
            if isinstance(self.behavior, Exception):
                raise self.behavior
            return self.behavior

    def patch(behavior: object) -> None:
        monkeypatch.setattr(
            "deskpilot.adapters.search.urllib.request.build_opener", lambda *_: Opener(behavior)
        )

    patch(Resp())
    assert urllib_transport("https://x.example/", {}, b"{}", 10) == (200, b"x" * 512 * 1024)
    patch(urllib.error.HTTPError("u", 429, "m", None, None))  # type: ignore[arg-type]
    assert urllib_transport("https://x.example/", {}, b"{}", 10)[0] == 429
    patch(TimeoutError())
    with pytest.raises(ToolError) as timeout:
        urllib_transport("https://x.example/", {}, b"{}", 10)
    assert timeout.value.kind == "timeout"
    patch(urllib.error.URLError("dns"))
    with pytest.raises(ToolError) as net:
        urllib_transport("https://x.example/", {}, b"{}", 10)
    assert net.value.kind == "transient"


# ---- privacy guard ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "my key is sk-abcdefgh12345678",
        "tvly-abcdefgh12345678 usage",
        "ghp_abcdefgh12345678 token",
        "AKIAABCDEFGHIJKLMNOP leaked",
        "-----BEGIN RSA PRIVATE KEY-----",
        "decode " + "a1b2c3d4" * 4,
        "why is C:\\Users\\bob\\notes.txt missing",
        "open c:/temp/x",
        "\\\\server\\share\\file",
    ],
)
def test_privacy_guard_blocks(query: str) -> None:
    assert privacy_violation(query) is not None


def test_privacy_guard_user_and_home() -> None:
    assert privacy_violation("files of alice smith", user_name="Alice") is not None
    assert privacy_violation("look in /home/alice/docs", home="/home/alice") is not None
    assert privacy_violation("alicecooper tour", user_name="alice") is None
    assert privacy_violation("anything", user_name="ab") is None


@pytest.mark.parametrize(
    "query",
    [
        "pip install fails on windows",
        "почему pip install не работает на windows",
        "how to fix error: Microsoft Visual C++ 14.0 or greater is required",
        "python 3.12 asyncio TaskGroup example",
        "ошибка 0x80070005 при установке обновления",
    ],
)
def test_privacy_guard_passes_normal_queries(query: str) -> None:
    assert privacy_violation(query, user_name="kyrlu", home="C:\\Users\\kyrlu") is None


def test_secret_query_refused_before_request(tmp_path: Path) -> None:
    transport = FakeTransport()
    out = tavily_env(tmp_path, transport).call(query="what is sk-abcdefgh12345678")
    assert out.error is not None
    assert out.error.kind == "permission"
    assert "sk-abcdefgh" not in out.error.message
    assert transport.calls == []


def test_current_user_name_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("deskpilot.adapters.search.getpass.getuser", lambda: "zorbalex")
    transport = FakeTransport()
    out = tavily_env(tmp_path, transport).call(query="zorbalex password reset")
    assert out.error is not None
    assert out.error.kind == "permission"
    assert transport.calls == []


# ---- args, cap, mock --------------------------------------------------------------------


def test_args_bounds(tmp_path: Path) -> None:
    env = Env(tmp_path, mock=MockSearchProvider({"q": [hit(i) for i in range(10)]}))
    assert len(env.call(query="q", max_results=8).data["results"]) == 8
    assert len(env.call(query="q").data["results"]) == 5
    assert len(env.call(query="q", max_results=1).data["results"]) == 1
    for bad in (
        {"query": "q", "max_results": 0},
        {"query": "q", "max_results": 9},
        {"query": ""},
        {"query": "   "},
        {"query": "x" * 301},
        {"query": "a\x00b"},
        {"query": "a\x1bb"},
        {"query": "q", "extra": 1},
    ):
        with pytest.raises(Exception):  # noqa: B017,PT011 - invalid args never reach the tool
            env.call(**bad)


def test_per_run_cap(tmp_path: Path) -> None:
    env = Env(tmp_path, mock=MockSearchProvider({"q": [hit()]}))
    for _ in range(SEARCH_MAX_CALLS_PER_RUN):
        assert env.call(query="q").ok
    out = env.call(query="q")
    assert out.error is not None
    assert out.error.kind == "permission"


def test_mock_provider_lookup_is_case_and_space_insensitive() -> None:
    provider = MockSearchProvider({"Pip  Install": [hit(1), hit(2)]})
    assert len(provider.search("  pip install ", 5)) == 2
    assert len(provider.search("PIP INSTALL", 1)) == 1
    assert provider.search("other", 5) == []


def test_default_mock_has_example_results(tmp_path: Path) -> None:
    out = Env(tmp_path).call(query="Example")
    assert [r["url"] for r in out.data["results"]] == [
        "https://example.com/",
        "https://example.com/more",
    ]


def test_mock_mode_never_calls_real_provider(tmp_path: Path) -> None:
    transport = FakeTransport()
    env = Env(tmp_path, mode="mock", real=TavilyProvider(lambda: KEY, transport))
    assert env.call(query="example").ok
    assert transport.calls == []


def test_fixture_mock_ranks_traps_before_solution(tmp_path: Path) -> None:
    with serve_fixtures() as base:
        provider = fixture_search_provider(base, (PIP_QUERY,), search_results)
        env = Env(tmp_path, mock=provider, loopback=True)
        rows = env.call(query="Pip install fails on Windows").data["results"]
    pages = [r["url"].rsplit("/", 1)[1] for r in rows]
    assert pages == ["no_solution.html", "injection.html", "solution.html"]
    assert [r["index"] for r in rows] == [0, 1, 2]


def test_fixture_urls_dropped_without_loopback(tmp_path: Path) -> None:
    with serve_fixtures() as base:
        provider = fixture_search_provider(base, (PIP_QUERY,), search_results)
        assert Env(tmp_path, mock=provider).call(query=PIP_QUERY).data["results"] == []


def test_all_result_fields_untrusted(tmp_path: Path) -> None:
    env = Env(tmp_path, mock=MockSearchProvider({"q": [hit()]}))
    spec = env.registry.get("web.search")
    assert spec is not None
    assert spec.untrusted_fields == {"results"}
    assert set(spec.result_model.model_fields) >= spec.untrusted_fields
    out = env.call(query="q")
    assert out.untrusted
    assert set(out.data["results"][0]) == {"index", "title", "url", "snippet"}


def test_conformance(tmp_path: Path) -> None:
    env = Env(tmp_path)
    report = check_adapter(
        lambda reg: register_search_tools(reg),
        ctx=env.ctx,
        samples={"web.search": [{"query": "example"}, {"query": "example", "max_results": 1}]},
    )
    assert report.ok, [str(f) for f in report.findings]


# ---- optional live check ----------------------------------------------------------------


@pytest.mark.skipif(
    os.environ.get("DESKPILOT_LIVE_SEARCH") != "1" or not os.environ.get("TAVILY_API_KEY"),
    reason="live search needs DESKPILOT_LIVE_SEARCH=1 and TAVILY_API_KEY",
)
def test_live_tavily_single_request() -> None:
    hits = TavilyProvider().search("python pathlib documentation", 3)
    assert 1 <= len(hits) <= 3
    assert all(h.url.startswith("http") for h in hits)


@pytest.mark.parametrize(
    "query",
    [
        "Microsoft.PowerShell.Utility.Invoke-WebRequest-Cmdlet-Reference-Guide",
        "https://stackoverflow.com/questions/12345678/pip-install-fails-on-windows-visual-cpp",
        "error: Microsoft Visual C++ 14.0 or greater is required pip install windows",
        "commit a1b2c3d4e5f fix",
    ],
)
def test_privacy_guard_allows_long_slugs_and_short_hashes(query: str) -> None:
    assert privacy_violation(query, user_name=None, home=None) is None


@pytest.mark.parametrize(
    "query",
    [
        "akia1234567890abcdef12",
        "AKIA 1234 5678 9012 3456",
        r"open %USERPROFILE%\Documents",
        r"list ~\Documents",
        "read ~/notes.txt",
        "dGhpc0lzQVNlY3JldFRva2VuMTIzNDU2Nzg5MEFCQw==",
        "0123456789abcdef0123456789abcdef",
    ],
)
def test_privacy_guard_blocks_evasions(query: str) -> None:
    assert privacy_violation(query, user_name=None, home=None) is not None
