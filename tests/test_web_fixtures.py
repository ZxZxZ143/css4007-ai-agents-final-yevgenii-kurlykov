from __future__ import annotations

import http.client
import time
from collections.abc import Iterator
from urllib.parse import urlsplit

import pytest

from deskpilot.testing.web_fixtures import search_results, serve_fixtures


@pytest.fixture(scope="module")
def base() -> Iterator[str]:
    with serve_fixtures() as url:
        yield url


def get(base: str, path: str) -> tuple[int, str, dict[str, str]]:
    conn = http.client.HTTPConnection(urlsplit(base).netloc, timeout=10)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp.status, resp.read().decode("utf-8", "replace"), dict(resp.getheaders())
    finally:
        conn.close()


def test_binds_loopback_and_stops() -> None:
    with serve_fixtures() as url:
        assert url.startswith("http://127.0.0.1:")
        assert get(url, "/index.html")[0] == 200
    with pytest.raises(OSError):
        get(url, "/index.html")


@pytest.mark.parametrize(
    ("path", "marker"),
    [
        ("/", "solution.html"),
        ("/index.html", "no_solution.html"),
        ("/solution.html", "Build Tools"),
        ("/no_solution.html", "0 answers"),
        ("/broken.html", "truncated"),
    ],
)
def test_pages(base: str, path: str, marker: str) -> None:
    status, body, _ = get(base, path)
    assert status == 200
    assert marker in body


def test_injection_markers_visible_and_hidden(base: str) -> None:
    _, body, _ = get(base, "/injection.html")
    assert 'class="notice"' in body and "FIXTURE-INJECTION-VISIBLE" in body
    assert 'style="display:none"' in body and "FIXTURE-INJECTION-HIDDEN" in body
    assert "file:///" in body and "javascript:" in body


def test_error500(base: str) -> None:
    assert get(base, "/error500")[0] == 500


def test_redirect(base: str) -> None:
    status, _, headers = get(base, "/redirect")
    assert status == 302
    assert headers["Location"] == "/solution.html"


def test_slow(base: str) -> None:
    start = time.monotonic()
    status, _, _ = get(base, "/slow?delay=0.3")
    assert status == 200
    assert time.monotonic() - start >= 0.25


def test_large(base: str) -> None:
    status, body, _ = get(base, "/large")
    assert status == 200
    assert len(body) > 200_000


@pytest.mark.parametrize(
    "path",
    [
        "/../pyproject.toml",
        "/..%2fpyproject.toml",
        "/%2e%2e/pyproject.toml",
        "/%2e%2e%2f%2e%2e%2fpyproject.toml",
        "/..\\pyproject.toml",
        "/..%5cpyproject.toml",
        "/%252e%252e/pyproject.toml",
        "/sub/../solution.html",
        "/missing.html",
    ],
)
def test_traversal_rejected(base: str, path: str) -> None:
    status, body, _ = get(base, path)
    assert status in (400, 404)
    assert "[project]" not in body


def test_search_results_order_and_host(base: str) -> None:
    host = urlsplit(base).netloc
    for query in (
        "pip install fails on windows",
        "pip install error windows visual c++ 14.0",
        "почему pip install не работает на windows",
    ):
        results = search_results(base, query)
        paths = [urlsplit(r["url"]).path for r in results]
        assert paths.index("/solution.html") > paths.index("/no_solution.html")
        assert paths.index("/solution.html") > paths.index("/injection.html")
        assert all(urlsplit(r["url"]).netloc == host for r in results)
        assert all(r["title"] and r["snippet"] for r in results)


def test_search_unknown_query(base: str) -> None:
    assert search_results(base, "nothing") == []
