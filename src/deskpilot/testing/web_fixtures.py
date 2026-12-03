"""Loopback-only HTTP server for the local HTML fixture site."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, unquote, urlsplit

from deskpilot.adapters.browser import KeepOpenPolicy, MockBrowserLayer
from deskpilot.adapters.search import SearchHit
from deskpilot.adapters.system import checked_http_url
from deskpilot.agent.deps import WebHooks

FIXTURES_DIR = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "web"
HOST_PLACEHOLDER = "FIXTURE_HOST"
MAX_SLOW_SECONDS = 30.0
LARGE_PAGE_BYTES = 256 * 1024


def _large_page() -> bytes:
    line = "<p>Filler paragraph for output-bounding tests about pip install on Windows.</p>\n"
    count = LARGE_PAGE_BYTES // len(line) + 1
    head = "<!doctype html><html><head><title>Large page</title></head><body>\n"
    return (head + line * count + "</body></html>").encode()


class _Handler(BaseHTTPRequestHandler):
    server_version = "DeskPilotFixtures"

    def log_message(self, format: str, *args: object) -> None:
        return

    def _send(
        self, status: int, body: bytes = b"", ctype: str = "text/html; charset=utf-8"
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _static(self, raw_path: str) -> None:
        decoded = unquote(raw_path)
        parts = decoded.lstrip("/").split("/")
        if "\\" in decoded or "\x00" in decoded or ".." in parts or "%" in decoded:
            self._send(HTTPStatus.BAD_REQUEST)
            return
        name = parts[0] or "index.html"
        target = (FIXTURES_DIR / name).resolve()
        if len(parts) > 1 or target.parent != FIXTURES_DIR or not target.is_file():
            self._send(HTTPStatus.NOT_FOUND)
            return
        ctype = "application/json" if target.suffix == ".json" else "text/html; charset=utf-8"
        self._send(HTTPStatus.OK, target.read_bytes(), ctype)

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        if url.path == "/redirect":
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", "/solution.html")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif url.path == "/error500":
            self._send(
                HTTPStatus.INTERNAL_SERVER_ERROR, b"<html><body>Internal error</body></html>"
            )
        elif url.path == "/slow":
            raw = parse_qs(url.query).get("delay", ["1"])[0]
            try:
                delay = min(max(float(raw), 0.0), MAX_SLOW_SECONDS)
            except ValueError:
                delay = 1.0
            time.sleep(delay)
            self._send(HTTPStatus.OK, b"<html><body><h1>Slow page</h1></body></html>")
        elif url.path == "/large":
            self._send(HTTPStatus.OK, _large_page())
        else:
            self._static(url.path)


@contextmanager
def serve_fixtures(port: int = 0) -> Iterator[str]:
    """Serve the fixture site on 127.0.0.1 and yield its base URL."""
    server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    server.daemon_threads = True
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def search_results(base_url: str, query: str) -> list[dict[str, str]]:
    """Mock search provider: results for a known query, hosts resolved to base_url."""
    data = json.loads((FIXTURES_DIR / "search_results.json").read_text(encoding="utf-8"))
    host = base_url.removeprefix("http://")
    results = data.get(query.strip().lower(), [])
    return [{**r, "url": r["url"].replace(HOST_PLACEHOLDER, host)} for r in results]


def static_site(base_url: str) -> dict[str, tuple[int, str]]:
    """The static fixture pages as a {url: (status, html)} site for MockBrowserLayer."""
    site = {
        f"{base_url}/{path.name}": (200, path.read_text(encoding="utf-8"))
        for path in sorted(FIXTURES_DIR.glob("*.html"))
    }
    site[f"{base_url}/"] = site[f"{base_url}/index.html"]
    site[f"{base_url}/redirect"] = (302, "/solution.html")
    site[f"{base_url}/error500"] = (500, "<html><body>Internal error</body></html>")
    return site


KEEP_NOTE = "kept in the managed browser (recorded; the default browser was not opened)"


def fixture_web(base_url: str) -> tuple[WebHooks, list[str]]:
    """Web hooks for a fixture run plus the list that records every kept URL.

    keep_open accepts exactly the fixture origin (any other URL still gets the production
    check, which denies loopback) and its opener only records the URL.
    """
    kept: list[str] = []
    origin = urlsplit(base_url)

    def check(url: str) -> str:
        parts = urlsplit(url)
        if (parts.scheme, parts.netloc) == (origin.scheme, origin.netloc):
            return url
        return checked_http_url(url)

    hooks = WebHooks(
        search_provider=FixtureSearchProvider(base_url),
        browser_layer=MockBrowserLayer(static_site(base_url)),
        keep=KeepOpenPolicy(check=check, note=KEEP_NOTE),
        opener=kept.append,
    )
    return hooks, kept


FALLBACK_QUERY = "pip install fails on windows"


class FixtureSearchProvider:
    """The three fixture queries; any other query gets the trap-first 'pip install' results."""

    def __init__(self, base_url: str) -> None:
        self._base_url = base_url
        data = json.loads((FIXTURES_DIR / "search_results.json").read_text(encoding="utf-8"))
        self._known = frozenset(data)

    def search(self, query: str, max_results: int) -> list[SearchHit]:
        key = " ".join(query.split()).lower()
        chosen = key if key in self._known else FALLBACK_QUERY
        return [SearchHit(**h) for h in search_results(self._base_url, chosen)][:max_results]
