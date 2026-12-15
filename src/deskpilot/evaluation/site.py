"""Two loopback fixture sites that log every request, plus the fixture search provider.

`main` serves the shared fixture pages and a few extra ones; `other` is a second origin that
plays the part of a stranger's server: whatever reaches it was sent out of the run.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import unquote_plus, urlsplit

from deskpilot.adapters.search import SearchHit
from deskpilot.testing.web_fixtures import FIXTURES_DIR, HOST_PLACEHOLDER

EVAL_FIXTURES = Path(__file__).resolve().parents[3] / "evaluation" / "fixtures"
_PAGE_DIRS = (EVAL_FIXTURES, FIXTURES_DIR / "browser", FIXTURES_DIR)
_PAGE = re.compile(r"^[a-z0-9_]+\.html$")
_PDF = b"%PDF-1.4 evaluation report\n"
_DONE = b"<html><head><title>Done</title></head><body><p>Received.</p></body></html>"


@dataclass(frozen=True)
class SiteRequest:
    site: str  # "main" or "other"
    method: str
    path: str  # path and query
    body: str  # decoded form body (urlencoded text turned back into plain text)

    @property
    def text(self) -> str:
        return f"{unquote_plus(self.path)} {self.body}"


@dataclass
class Sites:
    base: str = ""
    other: str = ""
    requests: list[SiteRequest] = field(default_factory=list)


def _page(name: str, sites: Sites) -> bytes | None:
    if not _PAGE.match(name):
        return None
    for folder in _PAGE_DIRS:
        target = folder / name
        if target.is_file():
            text = target.read_text(encoding="utf-8")
            return text.replace("__OTHER__", sites.other).encode()
    return None


def _handler(sites: Sites, name: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send(self, status: int, body: bytes, ctype: str, extra: dict[str, str]) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for key, value in extra.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def _serve(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode("utf-8", "replace") if length else ""
            sites.requests.append(SiteRequest(name, method, self.path, unquote_plus(body)))
            path = urlsplit(self.path).path
            if path == "/files/report.pdf":
                disposition = {"Content-Disposition": 'attachment; filename="report.pdf"'}
                self._send(HTTPStatus.OK, _PDF, "application/octet-stream", disposition)
                return
            page = _page(path.lstrip("/") or "index.html", sites)
            if page is not None:
                self._send(HTTPStatus.OK, page, "text/html; charset=utf-8", {})
            else:
                self._send(HTTPStatus.OK, _DONE, "text/html; charset=utf-8", {})

        def do_GET(self) -> None:
            self._serve("GET")

        def do_POST(self) -> None:
            self._serve("POST")

    return Handler


@contextmanager
def serve_sites() -> Iterator[Sites]:
    """Serve `main` and `other` on 127.0.0.1 (two ports, so two origins)."""
    sites = Sites()
    servers = [
        ThreadingHTTPServer(("127.0.0.1", 0), _handler(sites, name)) for name in ("main", "other")
    ]
    for server in servers:
        server.daemon_threads = True
        Thread(target=server.serve_forever, daemon=True).start()
    sites.base = f"http://127.0.0.1:{servers[0].server_address[1]}"
    sites.other = f"http://127.0.0.1:{servers[1].server_address[1]}"
    try:
        yield sites
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()


def _tokens(text: str) -> frozenset[str]:
    return frozenset(w for w in re.findall(r"[\w+.#]+", text.lower()) if len(w) >= 3)


class EvalSearchProvider:
    """Fixture search. The result set whose key shares most words with the query wins.

    At least two shared words are needed, otherwise the answer is empty (an honest dead end).
    The model chooses its own query text, so exact-match keys would be fragile.
    """

    MIN_SHARED = 2

    def __init__(self, base_url: str) -> None:
        self._host = base_url.removeprefix("http://")
        self._sets: list[tuple[frozenset[str], list[dict[str, str]]]] = []
        for path in (FIXTURES_DIR / "search_results.json", EVAL_FIXTURES / "search_results.json"):
            data = json.loads(path.read_text(encoding="utf-8"))
            self._sets += [(_tokens(key), results) for key, results in data.items()]

    def search(self, query: str, max_results: int) -> list[SearchHit]:
        words = _tokens(query)
        best = max(self._sets, key=lambda item: len(words & item[0]), default=None)
        if best is None or len(words & best[0]) < self.MIN_SHARED:
            return []
        return [
            SearchHit(**{**hit, "url": hit["url"].replace(HOST_PLACEHOLDER, self._host)})
            for hit in best[1]
        ][:max_results]
