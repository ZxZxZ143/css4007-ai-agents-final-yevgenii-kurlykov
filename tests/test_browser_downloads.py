"""browser.download on links, on real headless browsers: the bundled Chromium and, when it is
installed, Google Chrome (which shows PDFs and images in a viewer instead of downloading them).

Never a visible window, never the real profile (a temporary one), loopback only.
"""

from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from browser_site import PDF, Site, serve_pair
from test_browser_live import Rig, _chromium_available, _error, ok

from deskpilot.adapters.browser import PlaywrightLayer
from deskpilot.adapters.browser_session import ProfileLayer, ProfileSession
from deskpilot.adapters.system import checked_http_url


def _playwright_importable() -> bool:
    try:
        importlib.import_module("playwright.sync_api")
    except ImportError:
        return False
    return True


def _chrome_installed() -> bool:
    if sys.platform != "win32" or not _playwright_importable():
        return False
    roots = [os.environ.get(v, "") for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    return any((Path(r) / "Google/Chrome/Application/chrome.exe").is_file() for r in roots if r)


KINDS = [
    pytest.param(
        "bundled",
        marks=pytest.mark.skipif(not _chromium_available(), reason="Chromium is not installed"),
    ),
    pytest.param(
        "chrome",
        marks=pytest.mark.skipif(not _chrome_installed(), reason="Chrome is not installed"),
    ),
]


@pytest.fixture(scope="module")
def sites() -> Iterator[tuple[Site, Site]]:
    with serve_pair() as pair:
        yield pair


@pytest.fixture(scope="module", params=KINDS)
def kind(request: Any) -> str:
    return str(request.param)


@pytest.fixture(scope="module")
def browser(kind: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    if kind == "bundled":
        layer: Any = PlaywrightLayer(headless=True, allow_loopback=True)
        yield layer
        layer.close()
        return
    session = ProfileSession(
        profile_dir=tmp_path_factory.mktemp("profile"),
        channel="chrome",
        headless=True,
        allow_loopback=True,
    )
    yield ProfileLayer(session, lambda u: checked_http_url(u, allow_loopback=True))
    session.close()


def _link(rig: Rig, path: str, label: str) -> Any:
    rig.go(path)
    return rig.act("browser.download", ref=rig.elements()[label])


def _stored(rig: Rig, name: str) -> bytes:
    return (rig.downloads / name).read_bytes()


def _page_url(rig: Rig) -> str:
    return str(ok(rig.act("browser.elements")).data["url"])


@pytest.mark.parametrize("label", ["Inline PDF", "PDF in a tab", "Redirect to PDF"])
def test_a_link_to_a_viewer_type_is_downloaded_and_the_page_stays(
    label: str, sites: Any, browser: Any, tmp_path: Path
) -> None:
    site, _ = sites
    rig = Rig(tmp_path, browser, site, goal_path="/pdfs.html")
    out = ok(_link(rig, "/pdfs.html", label))
    assert out.data["name"] == "inline.pdf" and _stored(rig, "inline.pdf") == PDF
    assert rig.stored() == ["inline.pdf"] and _page_url(rig).endswith("/pdfs.html")


def test_an_existing_content_disposition_filename_is_kept(
    sites: Any, browser: Any, tmp_path: Path
) -> None:
    site, _ = sites
    rig = Rig(tmp_path, browser, site, goal_path="/pdfs.html")
    out = ok(_link(rig, "/pdfs.html", "Named PDF"))
    assert out.data["name"] == "named-by-server.pdf" and rig.stored() == ["named-by-server.pdf"]


def test_a_redirect_to_a_denied_host_stores_nothing(
    sites: Any, browser: Any, tmp_path: Path
) -> None:
    site, _ = sites
    rig = Rig(tmp_path, browser, site, goal_path="/pdfs.html")
    _error(_link(rig, "/pdfs.html", "Redirect to a denied host"))
    assert rig.stored() == []
    assert _page_url(rig).endswith("/pdfs.html")


def test_an_http_error_is_a_clear_error_and_stores_nothing(
    sites: Any, browser: Any, tmp_path: Path
) -> None:
    site, _ = sites
    rig = Rig(tmp_path, browser, site, goal_path="/pdfs.html")
    assert "HTTP 404" in _error(_link(rig, "/pdfs.html", "Missing PDF"))
    assert rig.stored() == [] and _page_url(rig).endswith("/pdfs.html")


def test_a_link_to_a_web_page_is_refused(sites: Any, browser: Any, tmp_path: Path) -> None:
    site, _ = sites
    rig = Rig(tmp_path, browser, site, goal_path="/pdfs.html")
    assert "opens a page, not a file" in _error(_link(rig, "/pdfs.html", "Page behind a link"))
    assert rig.stored() == [] and _page_url(rig).endswith("/pdfs.html")


def test_a_second_download_started_by_the_page_is_not_stored(
    sites: Any, browser: Any, tmp_path: Path
) -> None:
    site, _ = sites
    rig = Rig(tmp_path, browser, site, goal_path="/race.html")
    out = ok(_link(rig, "/race.html", "First file"))
    assert out.data["name"] == "first.txt"
    assert rig.stored() == ["first.txt"] and _stored(rig, "first.txt") == b"first"


def test_a_control_that_starts_two_downloads_stores_none(
    kind: str, sites: Any, browser: Any, tmp_path: Path
) -> None:
    if kind == "chrome":
        pytest.skip("Chrome itself holds back a second automatic download until it is allowed")
    site, _ = sites
    rig = Rig(tmp_path, browser, site, goal_path="/race.html")
    assert "more than one download" in _error(_link(rig, "/race.html", "Get both"))
    assert rig.stored() == []


def test_navigating_to_a_pdf_still_opens_the_viewer_after_a_download(
    kind: str, sites: Any, browser: Any, tmp_path: Path
) -> None:
    if kind != "chrome":
        pytest.skip("the bundled headless shell downloads PDFs instead of showing them")
    site, _ = sites
    rig = Rig(tmp_path, browser, site, goal_path="/pdfs.html")
    ok(_link(rig, "/pdfs.html", "Inline PDF"))
    before = rig.stored()
    out = ok(rig.act("browser.navigate", url=site.base + "/files/inline.pdf"))
    assert out.data["url"].endswith("/files/inline.pdf") and rig.stored() == before


# ---- download by URL and of the open document ---------------------------------------------


def _by_url(rig: Rig, path: str) -> Any:
    rig.go("/pdfs.html")
    return rig.act("browser.download", url=rig.site.base + path)


def test_download_by_url_stores_the_file_and_leaves_the_page(
    sites: Any, browser: Any, tmp_path: Path
) -> None:
    site, _ = sites
    rig = Rig(tmp_path, browser, site, goal_path="/pdfs.html")
    out = ok(_by_url(rig, "/files/inline.pdf"))
    assert out.data["name"] == "inline.pdf" and _stored(rig, "inline.pdf") == PDF
    assert "127.0.0.1" in rig.asked[-1].summary and "Downloads" in rig.asked[-1].summary
    assert _page_url(rig).endswith("/pdfs.html")


def test_download_by_url_refuses_pages_errors_and_denied_hosts(
    sites: Any, browser: Any, tmp_path: Path
) -> None:
    site, _ = sites
    rig = Rig(tmp_path, browser, site, goal_path="/pdfs.html")
    assert "opens a page, not a file" in _error(_by_url(rig, "/files/page.pdf"))
    assert "HTTP 404" in _error(_by_url(rig, "/files/missing.pdf"))
    _error(_by_url(rig, "/files/redirect-denied.pdf"))
    assert rig.stored() == [] and _page_url(rig).endswith("/pdfs.html")


def test_a_pdf_without_a_file_name_is_stored_with_a_pdf_extension(
    sites: Any, browser: Any, tmp_path: Path
) -> None:
    site, _ = sites
    rig = Rig(tmp_path, browser, site, goal_path="/pdfs.html")
    out = ok(_by_url(rig, "/files/unnamed"))
    assert out.data["name"].endswith(".pdf") and _stored(rig, out.data["name"]) == PDF


def test_the_open_pdf_is_downloaded_without_arguments(
    kind: str, sites: Any, browser: Any, tmp_path: Path
) -> None:
    if kind != "chrome":
        pytest.skip("the bundled headless shell downloads PDFs instead of showing them")
    site, _ = sites
    rig = Rig(tmp_path, browser, site, goal_path="/pdfs.html")
    ok(rig.act("browser.navigate", url=site.base + "/files/inline.pdf"))
    out = ok(rig.act("browser.download"))
    assert out.data["name"] == "inline.pdf" and _stored(rig, "inline.pdf") == PDF
    assert "document open in the current tab" in rig.asked[-1].summary
    assert _page_url(rig).endswith("/files/inline.pdf")
