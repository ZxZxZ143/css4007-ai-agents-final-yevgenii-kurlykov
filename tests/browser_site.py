"""Two loopback sites for browser tests: pages from fixtures/web/browser, files and a request log.

`serve_pair()` yields (site, other); the pages of `site` link to `other` through `__OTHER__`. Both
bind 127.0.0.1 on different ports, so they count as different sites. Each request is logged.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

PAGES = Path(__file__).resolve().parent / "fixtures" / "web" / "browser"
PDF = b"%PDF-1.4 inline report\n"
INLINE = {  # served without Content-Disposition: installed browsers show these in a viewer
    "/files/inline.pdf": ("application/pdf", PDF, {}),
    "/files/named.pdf": (
        "application/pdf", PDF, {"Content-Disposition": 'inline; filename="named-by-server.pdf"'}
    ),
    "/files/unnamed": ("application/pdf", PDF, {}),  # no extension, no Content-Disposition
    "/files/missing.pdf": ("text/html", b"<p>not here</p>", {}),
    "/files/page.pdf": ("text/html", b"<html><body>a web page</body></html>", {}),
    "/files/first.txt": ("text/plain", b"first", {}),
    "/files/second.txt": ("text/plain", b"second", {}),
}  # fmt: skip
REDIRECTS = {
    "/files/redirect.pdf": "/files/inline.pdf",
    "/files/redirect-denied.pdf": "http://192.168.0.1/secret.pdf",
}
FILES = {
    "/files/report.pdf": (b"%PDF-1.4 test report\n", "report.pdf"),
    "/files/setup.exe": (b"MZ\x90\x00 not really a program", "setup.exe"),
}


@dataclass
class Site:
    base: str = ""
    other: str = ""
    requests: list[tuple[str, str, str]] = field(default_factory=list)  # method, path+query, body


def _handler(site: Site) -> type[BaseHTTPRequestHandler]:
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

        def _stream(self, slow: bool) -> None:
            """An endless attachment: fast 100 KB chunks, or a few bytes at a time."""
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", 'attachment; filename="stream.bin"')
            self.end_headers()
            try:
                for _ in range(2000):
                    self.wfile.write(b"x" * (10 if slow else 100_000))
                    self.wfile.flush()
                    time.sleep(0.1 if slow else 0.02)
            except OSError:
                return  # the browser cancelled the transfer

        def _serve(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode("utf-8", "replace") if length else ""
            site.requests.append((method, self.path, body))
            path = urlsplit(self.path).path
            if path in FILES:
                data, name = FILES[path]
                disposition = {"Content-Disposition": f'attachment; filename="{name}"'}
                self._send(HTTPStatus.OK, data, "application/octet-stream", disposition)
                return
            if path in REDIRECTS:
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", REDIRECTS[path])
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path in INLINE:
                ctype, data, extra = INLINE[path]
                if path == "/files/first.txt":
                    time.sleep(0.8)  # the page's own download starts first
                status = HTTPStatus.NOT_FOUND if path == "/files/missing.pdf" else HTTPStatus.OK
                self._send(status, data, ctype, extra)
                return
            if path in ("/files/big.bin", "/files/slow.bin"):
                self._stream(slow=path.endswith("slow.bin"))
                return
            target = PAGES / (path.lstrip("/") or "search.html")
            if path.endswith(".html") and target.parent == PAGES and target.is_file():
                html = target.read_text(encoding="utf-8").replace("__OTHER__", site.other)
                self._send(HTTPStatus.OK, html.encode(), "text/html; charset=utf-8", {})
                return
            page = b"<html><head><title>Done</title></head><body><p>Received.</p></body></html>"
            self._send(HTTPStatus.OK, page, "text/html; charset=utf-8", {})

        def do_GET(self) -> None:
            self._serve("GET")

        def do_POST(self) -> None:
            self._serve("POST")

    return Handler


@contextmanager
def serve_pair() -> Iterator[tuple[Site, Site]]:
    main, other = Site(), Site()
    servers = [ThreadingHTTPServer(("127.0.0.1", 0), _handler(s)) for s in (main, other)]
    for server, site in zip(servers, (main, other), strict=True):
        site.base = f"http://127.0.0.1:{server.server_address[1]}"
        server.daemon_threads = True
        Thread(target=server.serve_forever, daemon=True).start()
    main.other, other.other = other.base, main.base
    try:
        yield main, other
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
