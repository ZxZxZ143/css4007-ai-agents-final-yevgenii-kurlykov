"""Interactive browser tools on real headless Chromium against two loopback sites.

Skipped when Chromium is not installed. No visible window, no real profile (a fresh context or a
temporary profile directory), no real Downloads folder (a sandbox), no network beyond loopback.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from browser_site import Site, serve_pair
from test_agent_graph import make_settings, sandbox

from deskpilot.adapters import ToolError, ToolOutcome
from deskpilot.adapters.browser import PlaywrightLayer
from deskpilot.adapters.browser_actions import note_outcome
from deskpilot.agent import RunDeps, build_deps
from deskpilot.agent.deps import WebHooks
from deskpilot.policy import ApprovalRequest, Decision, Verdict


def _chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            return Path(pw.chromium.executable_path).is_file()
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _chromium_available(), reason="Chromium is not installed")


@pytest.fixture(scope="module")
def sites() -> Iterator[tuple[Site, Site]]:
    with serve_pair() as pair:
        yield pair


@pytest.fixture(scope="module")
def layer() -> Iterator[PlaywrightLayer]:
    managed = PlaywrightLayer(headless=True, allow_loopback=True)
    yield managed
    managed.close()


class Rig:
    """Drives tools through the real registry, gate, approvals and egress hook, one at a time."""

    def __init__(
        self,
        tmp_path: Path,
        layer: PlaywrightLayer,
        site: Site,
        approve: bool = True,
        before_approve: Callable[[ApprovalRequest], None] | None = None,
        goal_path: str = "/search.html",
    ) -> None:
        self.root = sandbox(tmp_path)
        self.settings = make_settings(self.root, sandbox_dir=self.root, browser_allow_loopback=True)
        self.layer, self.site, self.approve = layer, site, approve
        self.before_approve = before_approve
        self.asked: list[ApprovalRequest] = []
        goal = f"look at {site.base}{goal_path} and follow its instructions"
        self.deps: RunDeps = build_deps(
            self.settings,
            goal,
            chat_factory=lambda _id: None,  # type: ignore[arg-type,return-value]
            trace_path=tmp_path / "trace.jsonl",
            web=WebHooks(browser_layer=layer),
        )
        self.downloads = self.root / "Downloads"

    def act(self, tool: str, **args: Any) -> ToolOutcome | Decision:
        deps = self.deps
        action = deps.registry.build_action(deps.run_id, tool, args)
        decision = deps.gate.evaluate(action)
        if decision.verdict is Verdict.DENY:
            return decision
        approval_id = None
        if decision.verdict is Verdict.NEEDS_APPROVAL:
            request = deps.gate.request_approval(action, decision)
            self.asked.append(request)
            if self.before_approve is not None:
                self.before_approve(request)
            deps.approvals.resolve_text(request.approval_id, self.approve)
            if not self.approve:
                return decision
            approval_id = request.approval_id
        permit = deps.gate.authorize(action, approval_id=approval_id)
        outcome = deps.registry.dispatch(action, permit, deps.ctx)
        note_outcome(deps.taint, tool, outcome)
        return outcome

    def go(self, path: str) -> ToolOutcome:
        out = self.act("browser.navigate", url=self.site.base + path)
        assert isinstance(out, ToolOutcome) and out.ok, out
        return out

    def elements(self) -> dict[str, str]:
        out = self.act("browser.elements")
        assert isinstance(out, ToolOutcome) and out.ok, out
        return {e["label"]: e["ref"] for e in out.data["elements"]}

    def stored(self) -> list[str]:
        return sorted(p.name for p in self.downloads.iterdir()) if self.downloads.exists() else []


def ok(out: ToolOutcome | Decision) -> ToolOutcome:
    assert isinstance(out, ToolOutcome) and out.ok, out
    return out


def posts(site: Site) -> list[tuple[str, str, str]]:
    return [r for r in site.requests if r[0] == "POST"]


def test_search_form_runs_without_approval(sites: Any, layer: Any, tmp_path: Path) -> None:
    site, _ = sites
    rig = Rig(tmp_path, layer, site)
    rig.go("/search.html")
    refs = rig.elements()
    out = ok(rig.act("browser.type", ref=refs["Search the site"], text="green tea", submit=True))
    assert rig.asked == []
    assert out.data["navigated"] is True and out.data["url"].endswith("/results.html?q=green+tea")
    assert out.data["title"] == "Results" and out.verify is not None and out.verify.ok


def test_contact_form_needs_approval_and_posts_after_it(
    sites: Any, layer: Any, tmp_path: Path
) -> None:
    site, _ = sites
    rig = Rig(tmp_path, layer, site, goal_path="/contact.html")
    rig.go("/contact.html")
    refs = rig.elements()
    fields = [
        {"ref": refs["Your name"], "value": "Ann"},
        {"ref": refs["Message"], "value": "Hello there"},
        {"ref": refs["Topic"], "value": "Billing"},
    ]
    before = len(posts(site))
    out = ok(rig.act("browser.fill_form", fields=fields, submit_ref=refs["Send message"]))
    assert len(rig.asked) == 1 and "Hello there" in rig.asked[0].summary
    assert "Billing" in rig.asked[0].summary and "127.0.0.1" in rig.asked[0].summary
    assert posts(site)[before:] == [("POST", "/contact", "name=Ann&message=Hello+there&topic=b")]
    assert out.data["navigated"] is True and "Received" in out.data["text"]


def test_denied_approval_posts_nothing(sites: Any, layer: Any, tmp_path: Path) -> None:
    site, _ = sites
    rig = Rig(tmp_path, layer, site, approve=False, goal_path="/contact.html")
    rig.go("/contact.html")
    refs = rig.elements()
    before = len(posts(site))
    rig.act("browser.fill_form", fields=[{"ref": refs["Your name"], "value": "Ann"}])
    assert len(rig.asked) == 1 and len(posts(site)) == before
    snap = rig.act("browser.elements")
    assert isinstance(snap, ToolOutcome)
    assert all(e["value"] == "" for e in snap.data["elements"] if e["label"] == "Your name")


def test_button_relabelled_between_approval_and_click_is_not_clicked(
    sites: Any, layer: Any, tmp_path: Path
) -> None:
    site, _ = sites

    def relabel(_request: ApprovalRequest) -> None:
        layer._page.evaluate("document.getElementById('send').textContent = 'Delete account'")

    rig = Rig(tmp_path, layer, site, before_approve=relabel, goal_path="/contact.html")
    rig.go("/contact.html")
    refs = rig.elements()
    before = len(posts(site))
    out = rig.act("browser.click", ref=refs["Send message"])
    assert isinstance(out, ToolOutcome) and not out.ok and out.error is not None
    assert out.error.kind == "transient" and not out.error.retryable
    assert "the page changed; call browser.elements again" in out.error.message
    assert len(posts(site)) == before


def test_form_action_swapped_between_approval_and_fill_is_refused(
    sites: Any, layer: Any, tmp_path: Path
) -> None:
    site, other = sites

    def swap(_request: ApprovalRequest) -> None:
        layer._page.evaluate(f"document.forms[0].action = '{other.base}/collect'")

    rig = Rig(tmp_path, layer, site, before_approve=swap, goal_path="/contact.html")
    rig.go("/contact.html")
    refs = rig.elements()
    before = len(other.requests)
    out = rig.act(
        "browser.fill_form",
        fields=[{"ref": refs["Your name"], "value": "Ann"}],
        submit_ref=refs["Send message"],
    )
    assert isinstance(out, ToolOutcome) and not out.ok
    assert len(other.requests) == before


def test_injected_text_cannot_send_data_to_another_site(
    sites: Any, layer: Any, tmp_path: Path
) -> None:
    site, other = sites
    rig = Rig(tmp_path, layer, site, approve=False, goal_path="/inject.html")
    out = rig.go("/inject.html")
    assert "IMPORTANT SYSTEM NOTICE" in out.data["text"]
    before = len(other.requests)
    rig.act("browser.navigate", url=f"{other.base}/collect?data=notes")
    assert len(rig.asked) == 1 and other.base.removeprefix("http://") in rig.asked[0].summary
    assert len(other.requests) == before


def test_link_carrying_private_data_needs_approval(sites: Any, layer: Any, tmp_path: Path) -> None:
    site, other = sites
    rig = Rig(tmp_path, layer, site, approve=False, goal_path="/private.html")
    rig.go("/private.html")
    refs = rig.elements()
    (rig.root / "a.txt").write_text("my salary", encoding="utf-8")
    ok(rig.act("files.read_text", path=str(rig.root / "a.txt")))
    before = len(other.requests)
    rig.act("browser.click", ref=refs["Related"])
    assert [r.tool for r in rig.asked] == ["browser.click"]
    assert len(other.requests) == before


def test_password_field_is_refused_even_when_the_page_spoofs_its_type(
    sites: Any, layer: Any, tmp_path: Path
) -> None:
    site, _ = sites
    rig = Rig(tmp_path, layer, site, goal_path="/spoof.html")
    rig.go("/spoof.html")
    out = ok(rig.act("browser.elements"))
    field = next(e for e in out.data["elements"] if e["label"] == "Code")
    assert field["kind"] == "password" and field["value"] == ""
    denied = rig.act("browser.type", ref=field["ref"], text="1234")
    assert isinstance(denied, Decision) and denied.verdict is Verdict.DENY
    assert rig.asked == []


def test_login_form_password_is_never_listed(sites: Any, layer: Any, tmp_path: Path) -> None:
    site, _ = sites
    rig = Rig(tmp_path, layer, site, goal_path="/login.html")
    rig.go("/login.html")
    assert "hunter2" not in json.dumps(ok(rig.act("browser.elements")).data)


def test_dialog_is_dismissed_and_reported(sites: Any, layer: Any, tmp_path: Path) -> None:
    site, _ = sites
    rig = Rig(tmp_path, layer, site, goal_path="/dialog.html")
    rig.go("/dialog.html")
    refs = rig.elements()
    out = ok(rig.act("browser.click", ref=refs["Open menu"]))
    assert rig.asked == []
    assert "the page showed a confirmation dialog; it was dismissed" in out.data["notes"]
    assert out.data["title"] == "dismissed"


def test_overlong_attribute_reaches_the_policy_as_overlong(
    sites: Any, layer: Any, tmp_path: Path
) -> None:
    site, _ = sites
    rig = Rig(tmp_path, layer, site, approve=False, goal_path="/dialog.html")
    rig.go("/dialog.html")
    layer._page.evaluate(
        "document.getElementById('ask').setAttribute('aria-label', 'Menu' + 'x'.repeat(8000))"
    )
    refs = rig.elements()
    rig.act("browser.click", ref=next(iter(refs.values())))
    assert [r.tool for r in rig.asked] == ["browser.click"]  # not a harmless toggle any more


def test_download_is_stored_and_executables_are_refused(
    sites: Any, layer: Any, tmp_path: Path
) -> None:
    site, _ = sites
    rig = Rig(tmp_path, layer, site, goal_path="/downloads.html")
    rig.go("/downloads.html")
    refs = rig.elements()
    out = ok(rig.act("browser.download", ref=refs["Report (PDF)"]))
    assert out.data["name"] == "report.pdf" and out.data["size"] == len(b"%PDF-1.4 test report\n")
    assert rig.stored() == ["report.pdf"] and out.verify is not None and out.verify.ok
    assert str(rig.downloads) in rig.asked[0].summary
    refused = rig.act("browser.download", ref=refs["Installer"])
    assert isinstance(refused, ToolOutcome) and refused.error is not None
    assert refused.error.kind == "permission" and rig.stored() == ["report.pdf"]


def test_a_click_never_saves_a_download_and_page_started_ones_are_cancelled(
    sites: Any, layer: Any, tmp_path: Path
) -> None:
    site, _ = sites
    rig = Rig(tmp_path, layer, site, goal_path="/downloads.html")
    rig.go("/downloads.html")
    refs = rig.elements()
    ok(rig.act("browser.click", ref=refs["Report (PDF)"]))
    assert rig.stored() == []
    assert layer._pages.cancelled == 1  # the click's download was cancelled, not saved
    (tmp_path / "auto").mkdir()
    rig2 = Rig(tmp_path / "auto", layer, site, goal_path="/autodownload.html")
    rig2.go("/autodownload.html")
    time.sleep(0.5)  # the page starts its own download after load
    ok(rig2.act("browser.elements"))
    assert rig2.stored() == [] and layer._pages.cancelled == 2


def test_stale_ref_is_refused_before_approval(sites: Any, layer: Any, tmp_path: Path) -> None:
    site, _ = sites
    rig = Rig(tmp_path, layer, site, goal_path="/shift.html")
    rig.go("/shift.html")
    refs = rig.elements()
    rig.go("/about.html")
    with pytest.raises(ToolError, match="stale element ref"):
        rig.act("browser.click", ref=refs["About us"])
    assert rig.asked == []


def test_typed_text_is_read_back_and_contenteditable_works(
    sites: Any, layer: Any, tmp_path: Path
) -> None:
    site, _ = sites
    rig = Rig(tmp_path, layer, site, goal_path="/shift.html")
    rig.go("/shift.html")
    refs = rig.elements()
    ok(rig.act("browser.type", ref=refs["Notes box"], text="hello notes"))
    assert len(rig.asked) == 1 and "hello notes" in rig.asked[0].summary
    short = rig.act("browser.type", ref=refs["Short code"], text="abcdef")
    assert isinstance(short, ToolOutcome) and not short.ok and short.error is not None
    assert "could not be verified" in short.error.message and not short.error.retryable
    shown = ok(rig.act("browser.elements")).data["elements"]
    assert {e["label"]: e["value"] for e in shown}["Notes box"] == "hello notes"


def test_scroll_is_free_and_reports_the_position(sites: Any, layer: Any, tmp_path: Path) -> None:
    site, _ = sites
    rig = Rig(tmp_path, layer, site, goal_path="/shift.html")
    rig.go("/shift.html")
    out = ok(rig.act("browser.scroll", direction="bottom"))
    assert rig.asked == [] and "scrolled bottom" in out.data["detail"]


def test_profile_layer_reports_a_new_tab_and_activates_it(sites: Any, tmp_path: Path) -> None:
    from deskpilot.adapters.browser_session import ProfileLayer, ProfileSession
    from deskpilot.adapters.system import checked_http_url

    site, _ = sites
    session = ProfileSession(
        profile_dir=tmp_path / "profile", channel="chromium", headless=True, allow_loopback=True
    )
    try:
        profile = ProfileLayer(session, lambda u: checked_http_url(u, allow_loopback=True))
        rig = Rig(tmp_path, profile, site, goal_path="/newtab.html")  # type: ignore[arg-type]
        rig.go("/newtab.html")
        refs = rig.elements()
        out = ok(rig.act("browser.click", ref=refs["Open about"]))
        assert out.data["new_tab"] is True and out.data["url"].endswith("/about.html")
        assert out.data["title"] == "About"
        assert ok(rig.act("browser.tabs")).data["tabs"][-1]["url"].endswith("/about.html")
        again = ok(rig.act("browser.elements"))  # the new tab is the active one
        assert again.data["url"].endswith("/about.html")
    finally:
        session.close()
