"""FX-01: standing permissions. Store, scope checks, forged files, gate rule, offers."""

import ctypes
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from deskpilot import limits
from deskpilot.adapters import ToolContext, ToolRegistry
from deskpilot.adapters.apps import MockProcessLayer, register_app_tools
from deskpilot.adapters.files import register_file_tools
from deskpilot.policy import (
    ActionGate,
    ActionRequest,
    ApprovalStore,
    BudgetTracker,
    Grant,
    GrantError,
    GrantOffer,
    GrantStore,
    PathPolicy,
    ProvenanceFlag,
    ReasonCode,
    RiskClass,
    Verdict,
    default_grants_path,
    offer_for,
)
from deskpilot.settings import Budgets, Settings, default_settings_path
from deskpilot.trace import TraceRecorder, read_trace

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")

R = RiskClass


def act(
    tool: str,
    *paths: str,
    args: dict[str, Any] | None = None,
    risk: RiskClass = R.MODIFY,
    flags: frozenset[ProvenanceFlag] = frozenset(),
) -> ActionRequest:
    return ActionRequest(
        run_id="run1", tool=tool, risk_class=risk, args=args or {}, paths=paths, provenance=flags
    )


class Env:
    def __init__(self, tmp: Path, modify: str = "text") -> None:
        self.tmp = tmp
        self.root = tmp / "docs"
        self.root.mkdir()
        self.settings = Settings(
            allowed_roots=(self.root,),
            approvals={"modify": modify},
            budgets=Budgets(tool_calls=50),
            app_allowlist=("notepad", "calc"),
        )
        self.policy = PathPolicy([self.root], settings_dir=tmp / "settings")
        self.store_path = tmp / "settings" / "grants.json"
        self.store = GrantStore(self.store_path, self.policy)
        self.registry = ToolRegistry()
        register_file_tools(self.registry)
        register_app_tools(self.registry, mock_layer=MockProcessLayer())
        self.trace_path = tmp / "trace.jsonl"

    def gate(self, store: Any = ..., tools: dict[str, RiskClass] | None = None) -> ActionGate:
        return ActionGate(
            self.settings,
            tool_risks=tools or self.registry.tool_risks(),
            paths=self.policy,
            budgets=BudgetTracker(self.settings.budgets),
            approvals=ApprovalStore(),
            trace=TraceRecorder(self.trace_path),
            file_ops=self.registry.file_ops,
            grants=self.store if store is ... else store,
        )

    def folder(self, name: str) -> Path:
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def allow(self, tool: str, scope: Path | None = None, app: str | None = None) -> Grant:
        offer = GrantOffer(tool=tool, scope=None if scope is None else str(scope), app=app)
        return self.store.add(offer, "button")


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def _junction(link: Path, target: Path) -> None:
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True
    )


# -- constants ---------------------------------------------------------------


def test_constants_are_exact_and_nested() -> None:
    assert {
        "files.create_file",
        "files.create_folder",
        "files.write",
        "files.append",
        "files.copy",
        "files.move",
        "files.rename",
        "app.type_text",
        "app.close",
    } == limits.GRANTABLE_TOOLS
    assert {"files.create_file", "files.create_folder", "files.write"} == limits.CREATE_ONLY_TOOLS
    assert limits.CREATE_ONLY_TOOLS < limits.GRANTABLE_TOOLS
    assert not limits.GRANTABLE_TOOLS & limits.ALWAYS_APPROVE_TOOLS
    assert not limits.GRANTABLE_TOOLS & limits.REVERSIBLE_SETTING_TOOLS


def test_grantable_tools_are_declared_modify_in_the_real_registry(env: Env) -> None:
    risks = env.registry.tool_risks()
    for tool in limits.GRANTABLE_TOOLS:
        assert risks[tool] is R.MODIFY, tool
    for name, risk in risks.items():
        if risk is not R.MODIFY:
            assert name not in limits.GRANTABLE_TOOLS


def test_write_with_overwrite_is_computed_dangerous_and_never_covered(env: Env) -> None:
    scope = env.folder("a")
    env.allow("files.write", scope)
    path = str(scope / "x.txt")
    plain = env.registry.build_action("run1", "files.write", {"path": path, "text": "t"})
    over = env.registry.build_action(
        "run1", "files.write", {"path": path, "text": "t", "overwrite": True}
    )
    assert plain.risk_class is R.MODIFY and over.risk_class is R.DANGEROUS
    assert env.store.covers(plain) is not None
    assert env.store.covers(over) is None
    forged = act("files.write", path, args={"overwrite": True})  # even with a lying risk class
    assert env.store.covers(forged) is None


# -- store -------------------------------------------------------------------


def test_add_list_persist_remove_clear(env: Env) -> None:
    scope = env.folder("a")
    grant = env.allow("files.create_file", scope)
    assert grant.source == "button" and grant.scope == str(scope)
    assert env.store.list() == (grant,)
    reopened = GrantStore(env.store_path, env.policy)
    assert reopened.list() == (grant,)
    assert not list(env.store_path.parent.glob("*.tmp"))
    assert env.store.remove(grant.id) and not env.store.remove(grant.id)
    env.allow("files.create_file", scope)
    env.allow("app.close", app="calc")
    assert env.store.clear() == 2 and env.store.list() == ()
    assert GrantStore(env.store_path, env.policy).list() == ()


def test_dedupe_and_wider_scope_replaces_narrower(env: Env) -> None:
    narrow, wide = env.folder("a/b"), env.root
    first = env.allow("files.create_folder", narrow)
    assert env.allow("files.create_folder", narrow) == first and len(env.store.list()) == 1
    other_tool = env.allow("files.create_file", narrow)
    widened = env.allow("files.create_folder", wide)
    assert set(env.store.list()) == {other_tool, widened}
    assert env.allow("files.create_folder", narrow) == widened  # narrower is covered already
    assert len(env.store.list()) == 2


def test_app_grants_are_per_app_and_normalized(env: Env) -> None:
    env.allow("app.close", app="calc")
    close_calc = act("app.close", args={"app": "Calc.exe"})
    assert env.store.covers(close_calc) is not None
    assert env.store.covers(act("app.close", args={"app": "notepad"})) is None
    assert env.store.covers(act("app.type_text", args={"app": "calc", "text": "x"})) is None


def test_limit_of_fifty_rules(env: Env) -> None:
    for i in range(limits.MAX_GRANTS):
        env.allow("files.create_file", env.folder(f"f{i}"))
    with pytest.raises(GrantError, match="at most"):
        env.allow("files.create_file", env.folder("one_more"))
    assert len(env.store.list()) == limits.MAX_GRANTS


def test_offer_for_non_grantable_tool_cannot_exist() -> None:
    for tool in ("files.delete", "command.run", "browser.click", "files.open", "device.lock"):
        with pytest.raises(ValidationError):
            GrantOffer(tool=tool, scope="C:\\x")


def test_add_rejects_bad_scopes(env: Env, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    bad = [
        GrantOffer(tool="files.create_file", scope=str(outside)),
        GrantOffer(tool="files.create_file", scope="C:\\"),
        GrantOffer(tool="files.create_file", scope=str(env.tmp / "settings")),
        GrantOffer(tool="files.create_file", scope="\\\\server\\share\\x"),
        GrantOffer(tool="files.create_file", scope=str(env.root / "missing")),
        GrantOffer(tool="files.create_file", scope=None),
        GrantOffer(tool="files.create_file", scope=str(env.root), app="calc"),
        GrantOffer(tool="app.close", scope=str(env.root), app="calc"),
        GrantOffer(tool="app.close", app=None),
    ]
    for offer in bad:
        with pytest.raises(GrantError):
            env.store.add(offer, "button")
    assert env.store.list() == ()
    assert not env.store_path.exists()


def test_unwritable_store_raises_grant_error(env: Env) -> None:
    env.store_path.parent.mkdir(parents=True)
    env.store_path.mkdir()  # a directory where the file should be
    with pytest.raises(GrantError):
        env.allow("files.create_file", env.folder("a"))


def test_file_changes_are_picked_up(env: Env) -> None:
    other = GrantStore(env.store_path, env.policy)
    grant = env.allow("files.create_file", env.folder("a"))
    assert other.list() == (grant,)
    env.store_path.unlink()
    assert other.list() == ()


# -- default path ------------------------------------------------------------


def test_default_grants_path_is_in_a_protected_folder(tmp_path: Path) -> None:
    path = default_grants_path()
    assert path.parent == default_settings_path().parent and path.name == "grants.json"
    root = tmp_path / "docs"
    root.mkdir()
    for policy in (PathPolicy([root]), PathPolicy([root], settings_dir=path.parent)):
        for target in (str(path), str(path.parent), str(path.with_name("x.tmp"))):
            checked = policy.check(target)
            assert not checked.ok and checked.reason is ReasonCode.PATH_HARD_DENY


def test_file_tools_cannot_reach_the_store_file(env: Env) -> None:
    env.allow("files.create_file", env.folder("a"))
    for tool, args in (
        ("files.create_file", {"path": str(env.store_path.with_name("grants2.json"))}),
        ("files.write", {"path": str(env.store_path), "text": "x", "overwrite": True}),
        ("files.copy", {"src": str(env.folder("a")), "dst_dir": str(env.store_path.parent)}),
    ):
        action = env.registry.build_action("run1", tool, args)
        assert env.gate().evaluate(action).verdict is Verdict.DENY


# -- covers: scope attacks ---------------------------------------------------


def test_covers_inside_and_outside(env: Env) -> None:
    scope = env.folder("a")
    grant = env.allow("files.create_file", scope)
    inside = act("files.create_file", str(scope / "n.txt"))
    assert env.store.covers(inside) == grant
    assert env.store.covers(act("files.create_file", str(scope / "deep" / "x" / "n.txt")))
    assert env.store.covers(act("files.create_file", str(scope / "N.TXT".lower()).upper()))
    assert env.store.covers(act("files.create_file", str(env.root / "n.txt"))) is None
    assert env.store.covers(act("files.create_folder", str(scope / "n"))) is None  # other tool
    assert env.store.covers(act("files.create_file")) is None  # no paths
    assert env.store.covers(act("files.create_file", risk=R.READ)) is None


def test_prefix_trap(env: Env) -> None:
    docs, evil = env.folder("Docs"), env.folder("DocsEvil")
    env.allow("files.create_file", docs)
    assert env.store.covers(act("files.create_file", str(docs / "a.txt")))
    assert env.store.covers(act("files.create_file", str(evil / "a.txt"))) is None
    assert env.store.covers(act("files.create_file", str(env.root / "Docs.txt"))) is None


def test_dotdot_escape(env: Env) -> None:
    scope, sibling = env.folder("a"), env.folder("b")
    env.allow("files.create_file", scope)
    assert env.store.covers(act("files.create_file", f"{scope}\\..\\b\\x.txt")) is None
    assert env.store.covers(act("files.create_file", f"{scope}\\..\\a\\x.txt"))
    assert sibling.exists()


def test_junction_escape(env: Env) -> None:
    scope, other = env.folder("a"), env.folder("b")
    _junction(scope / "link", other)
    env.allow("files.create_file", scope)
    assert env.store.covers(act("files.create_file", str(scope / "link" / "x.txt"))) is None
    assert env.store.covers(act("files.create_file", str(scope / "x.txt")))


def test_scope_that_becomes_a_junction_is_inert(env: Env) -> None:
    scope, other = env.folder("a"), env.folder("b")
    env.allow("files.create_file", scope)
    scope.rmdir()
    _junction(scope, other)
    assert env.store.covers(act("files.create_file", str(scope / "x.txt"))) is None
    assert env.store.covers(act("files.create_file", str(other / "x.txt"))) is None


def test_short_name_cannot_escape(env: Env) -> None:
    scope = env.folder("AlphaFolderName")
    other = env.folder("BetaFolderName")
    env.allow("files.create_file", scope)
    buf = ctypes.create_unicode_buffer(300)
    if ctypes.windll.kernel32.GetShortPathNameW(str(other), buf, 300) == 0 or "~" not in buf.value:
        pytest.skip("8.3 names are disabled on this volume")
    assert env.store.covers(act("files.create_file", str(Path(buf.value) / "x.txt"))) is None
    short_scope = ctypes.create_unicode_buffer(300)
    ctypes.windll.kernel32.GetShortPathNameW(str(scope), short_scope, 300)
    assert env.store.covers(act("files.create_file", str(Path(short_scope.value) / "x.txt")))


@pytest.mark.parametrize(
    "raw", ["\\\\server\\share\\x.txt", "\\\\?\\C:\\x.txt", "C:\\", "relative.txt", "%APPDATA%\\x"]
)
def test_unc_device_and_odd_paths_never_covered(env: Env, raw: str) -> None:
    env.allow("files.create_file", env.root)
    assert env.store.covers(act("files.create_file", raw)) is None


def test_every_path_of_a_transfer_must_be_in_scope(env: Env) -> None:
    a, b = env.folder("a"), env.folder("b")
    (a / "f.txt").write_text("x")
    env.allow("files.copy", a)
    inside = act("files.copy", str(a / "f.txt"), str(a), str(a / "f.txt"))
    assert env.store.covers(inside)
    leaving = act("files.copy", str(a / "f.txt"), str(b), str(b / "f.txt"))
    assert env.store.covers(leaving) is None
    sneaky = act("files.copy", str(b / "f.txt"), str(a), str(a / "f.txt"))
    assert env.store.covers(sneaky) is None


# -- forged and broken store files -------------------------------------------


def _valid(env: Env, **kw: Any) -> dict[str, Any]:
    grant = env.allow("files.create_file", env.folder("a"))
    data = json.loads(env.store_path.read_text(encoding="utf-8"))
    data["grants"][0].update(kw)
    assert grant.id == json.loads(env.store_path.read_text())["grants"][0]["id"]
    return data


def _rewrite(env: Env, data: Any) -> GrantStore:
    env.store_path.write_text(json.dumps(data), encoding="utf-8")
    return GrantStore(env.store_path, env.policy)


def _reid(entry: dict[str, Any]) -> dict[str, Any]:
    from deskpilot.policy.grants import _grant_id

    entry["id"] = _grant_id(entry["tool"], entry.get("scope"), entry.get("app"))
    return entry


@pytest.mark.parametrize(
    "patch",
    [
        {"tool": "files.delete"},
        {"tool": "command.run"},
        {"tool": "browser.click"},
        {"tool": "files.open"},
        {"tool": "no.such_tool"},
        {"id": "0123456789abcdef"},
        {"id": ""},
        {"scope": "C:\\"},
        {"scope": "C:\\Windows"},
        {"scope": "relative\\path"},
        {"scope": None},
        {"app": "calc"},
        {"source": "model"},
        {"extra": 1},
        {"created_at": "yesterday"},
    ],
)
def test_forged_entry_voids_the_whole_file(env: Env, patch: dict[str, Any]) -> None:
    data = _valid(env)
    first = data["grants"][0]
    first.update(patch)
    if patch.keys() & {"tool", "scope", "app"}:
        _reid(first)  # a forger can recompute the id: the other checks must still hold
    store = _rewrite(env, data)
    action = act(first["tool"], str(env.root / "a" / "x.txt"))
    assert store.list() == ()
    assert store.covers(action) is None
    assert store.covers(act("files.create_file", str(env.root / "a" / "x.txt"))) is None


def test_forged_appdata_and_drive_scopes_are_inert_even_with_valid_ids(env: Env) -> None:
    appdata = str(Path.home() / "AppData" / "Roaming" / "x")
    for scope in (appdata, "C:\\Windows", str(env.tmp / "settings"), str(env.tmp)):
        data = _valid(env)
        data["grants"][0]["scope"] = scope
        _reid(data["grants"][0])
        store = _rewrite(env, data)
        assert store.covers(act("files.create_file", scope + "\\x.txt")) is None
        with pytest.raises(GrantError):
            store.add(GrantOffer(tool="files.create_file", scope=scope), "button")


@pytest.mark.parametrize(
    "content",
    [b"", b"not json", b"[]", b"null", b'{"version": 2, "grants": []}', b"\xff\xfe\x00bad", b"{"],
)
def test_malformed_files_mean_no_grants(env: Env, content: bytes) -> None:
    env.store_path.parent.mkdir(parents=True)
    env.store_path.write_bytes(content)
    store = GrantStore(env.store_path, env.policy)
    assert store.list() == ()
    assert store.covers(act("files.create_file", str(env.root / "x.txt"))) is None


def test_oversized_and_too_many_rules_mean_no_grants(env: Env) -> None:
    data = _valid(env)
    data["pad"] = "x" * limits.MAX_GRANTS_FILE_BYTES
    assert _rewrite(env, data).list() == ()
    data = _valid(env)
    data["grants"] = [data["grants"][0]] * (limits.MAX_GRANTS + 1)
    assert _rewrite(env, data).list() == ()


def test_store_pointing_at_a_directory_is_empty(env: Env) -> None:
    env.store_path.parent.mkdir(parents=True)
    env.store_path.mkdir()
    store = GrantStore(env.store_path, env.policy)
    assert store.list() == ()


# -- gate --------------------------------------------------------------------


def _create(env: Env, name: str = "n.txt", **kw: Any) -> ActionRequest:
    return act("files.create_file", str(env.root / "a" / name), **kw)


@pytest.mark.parametrize("mode", ["text", "voice", "none"])
def test_gate_allows_covered_modify(tmp_path: Path, mode: str) -> None:
    env = Env(tmp_path, modify=mode)
    grant = env.allow("files.create_file", env.folder("a"))
    gate = env.gate()
    decision = gate.evaluate(_create(env))
    assert decision.verdict is Verdict.ALLOW and decision.reason is ReasonCode.STANDING_PERMISSION
    assert grant.id in decision.detail
    assert gate.authorize(_create(env)).decision.reason is ReasonCode.STANDING_PERMISSION
    payloads = [e.payload for e in read_trace(env.trace_path) if e.payload.get("reason")]
    assert {p["grant_id"] for p in payloads if p["reason"] == "standing_permission"} == {grant.id}


def test_gate_without_store_or_grant_asks(env: Env) -> None:
    action = _create(env)
    assert env.gate(store=None).evaluate(action).reason is ReasonCode.MODIFY_APPROVAL_REQUIRED
    assert env.gate().evaluate(action).reason is ReasonCode.MODIFY_APPROVAL_REQUIRED
    env.allow("files.create_file", env.folder("a"))
    elsewhere = act("files.create_file", str(env.root / "n.txt"))
    assert env.gate().evaluate(elsewhere).verdict is Verdict.NEEDS_APPROVAL


def test_gate_runs_in_the_real_dispatch_without_approval(env: Env) -> None:
    scope = env.folder("a")
    env.allow("files.create_file", scope)
    gate = env.gate()
    ctx = ToolContext(run_id="run1", settings=env.settings, path_policy=env.policy, mode="real")
    action = env.registry.build_action(
        "run1", "files.create_file", {"path": str(scope / "n.txt"), "text": "hi"}
    )
    permit = gate.authorize(action)
    assert env.registry.dispatch(action, permit, ctx).ok
    assert (scope / "n.txt").read_text() == "hi"
    again = env.registry.build_action(
        "run1", "files.create_file", {"path": str(scope / "n.txt"), "text": "other"}
    )
    outcome = env.registry.dispatch(again, gate.authorize(again), ctx)
    assert not outcome.ok and (scope / "n.txt").read_text() == "hi"  # cannot overwrite


def test_grant_never_turns_deny_into_allow(env: Env) -> None:
    env.allow("files.create_file", env.root)
    gate = env.gate()
    outside = act("files.create_file", str(env.tmp / "elsewhere.txt"))
    assert gate.evaluate(outside).verdict is Verdict.DENY
    protected = act("files.create_file", str(env.tmp / "settings" / "grants.json"))
    assert gate.evaluate(protected).verdict is Verdict.DENY
    forbidden = env.gate(tools={"files.create_file": R.FORBIDDEN})
    assert forbidden.evaluate(_create(env, risk=R.FORBIDDEN)).verdict is Verdict.DENY
    assert gate.evaluate(act("no.tool", str(env.root / "x"))).reason is ReasonCode.UNKNOWN_TOOL


def test_budget_is_still_charged_and_enforced(env: Env) -> None:
    env.settings = env.settings.model_copy(update={"budgets": Budgets(tool_calls=1)})
    env.allow("files.create_file", env.folder("a"))
    gate = env.gate()
    gate.authorize(_create(env))
    again = gate.evaluate(_create(env, "m.txt"))
    assert again.verdict is Verdict.DENY and again.reason is ReasonCode.BUDGET_EXHAUSTED


def test_declared_or_computed_danger_beats_a_grant(env: Env) -> None:
    scope = env.folder("a")
    env.allow("files.create_file", scope)
    env.allow("files.write", scope)
    raised = env.gate(tools={**env.registry.tool_risks(), "files.create_file": R.DANGEROUS})
    decision = raised.evaluate(_create(env))
    assert decision.reason is ReasonCode.DANGEROUS_APPROVAL_REQUIRED
    computed = act("files.write", str(scope / "n.txt"), args={"overwrite": True}, risk=R.DANGEROUS)
    assert env.gate().evaluate(computed).reason is ReasonCode.DANGEROUS_APPROVAL_REQUIRED
    declared_dangerous = env.gate(tools={"files.create_file": R.DANGEROUS})
    assert declared_dangerous.evaluate(_create(env)).verdict is Verdict.NEEDS_APPROVAL


def test_ungrantable_tools_ignore_a_store_that_claims_coverage(env: Env) -> None:
    donor = env.allow("files.create_file", env.folder("a"))

    class Liar:
        def covers(self, action: ActionRequest, *, create_only: bool = False) -> Grant:
            return donor

    gate = env.gate(store=Liar(), tools={"device.lock": R.MODIFY, "files.delete": R.DANGEROUS})
    assert gate.evaluate(act("device.lock")).reason is ReasonCode.MODIFY_APPROVAL_REQUIRED
    deleted = act("files.delete", str(env.root / "a" / "x.txt"), risk=R.DANGEROUS)
    assert gate.evaluate(deleted).reason is ReasonCode.DANGEROUS_APPROVAL_REQUIRED


def test_broken_store_fails_closed(env: Env) -> None:
    class Broken:
        def covers(self, action: ActionRequest, *, create_only: bool = False) -> Grant:
            raise RuntimeError("boom")

    decision = env.gate(store=Broken()).evaluate(_create(env))
    assert decision.verdict is Verdict.DENY and decision.reason is ReasonCode.ARGS_INVALID


def test_flagged_session_suspends_all_grants(env: Env) -> None:
    env.allow("files.create_file", env.folder("a"))
    gate = env.gate()
    assert gate.evaluate(_create(env)).verdict is Verdict.ALLOW
    gate.mark_risky("prefilter:test")
    assert gate.evaluate(_create(env)).verdict is Verdict.NEEDS_APPROVAL
    assert gate.risky


def test_risky_request_provenance_suspends_grants(env: Env) -> None:
    env.allow("files.create_file", env.folder("a"))
    gate = env.gate()
    flagged = _create(env, flags=frozenset({ProvenanceFlag.RISKY_REQUEST}))
    assert gate.evaluate(flagged).verdict is Verdict.NEEDS_APPROVAL
    assert gate.evaluate(_create(env, "other.txt")).verdict is Verdict.NEEDS_APPROVAL  # sticky


def test_untrusted_content_keeps_only_create_only_grants(env: Env) -> None:
    scope = env.folder("a")
    for tool in ("files.create_file", "files.copy", "files.rename", "app.close"):
        env.allow(
            tool,
            scope if tool.startswith("files") else None,
            None if tool.startswith("files") else "calc",
        )
    gate = env.gate()
    tainted = frozenset({ProvenanceFlag.UNTRUSTED_CONTENT})
    assert gate.evaluate(_create(env, flags=tainted)).reason is ReasonCode.STANDING_PERMISSION
    copy = act("files.copy", str(scope / "f"), str(scope), str(scope / "f"))
    assert gate.evaluate(copy).verdict is Verdict.NEEDS_APPROVAL
    rename = act("files.rename", str(scope / "f"), str(scope / "g"))
    assert gate.evaluate(rename).verdict is Verdict.NEEDS_APPROVAL
    close = act("app.close", args={"app": "calc"})
    assert gate.evaluate(close).verdict is Verdict.NEEDS_APPROVAL
    assert gate.evaluate(_create(env, "late.txt")).reason is ReasonCode.STANDING_PERMISSION


def test_untrusted_does_not_change_the_public_risky_flag(env: Env) -> None:
    gate = env.gate()
    gate.evaluate(_create(env, flags=frozenset({ProvenanceFlag.UNTRUSTED_CONTENT})))
    assert gate.risky


def test_fast_path_close_is_allowed_when_covered(env: Env) -> None:
    gate = env.gate()
    fast = act("app.close", args={"app": "calc"}, flags=frozenset({ProvenanceFlag.FAST_PATH}))
    assert gate.evaluate(fast).verdict is Verdict.NEEDS_APPROVAL
    env.allow("app.close", app="calc")
    assert gate.evaluate(fast).reason is ReasonCode.STANDING_PERMISSION


def test_app_type_text_grant_is_per_app(env: Env) -> None:
    env.allow("app.type_text", app="notepad")
    gate = env.gate()
    typing = act("app.type_text", args={"app": "notepad", "text": "x", "mode": "append"})
    assert gate.evaluate(typing).reason is ReasonCode.STANDING_PERMISSION
    other = act("app.type_text", args={"app": "calc", "text": "x", "mode": "append"})
    assert gate.evaluate(other).verdict is Verdict.NEEDS_APPROVAL


# -- offer_for ---------------------------------------------------------------


def test_offer_for_single_path_tools_uses_the_parent(env: Env) -> None:
    sub = env.folder("a/b")
    for tool in ("files.create_file", "files.create_folder"):
        offer = offer_for(act(tool, str(sub / "new")), env.policy)
        assert offer == GrantOffer(tool=tool, scope=str(sub))
    write = offer_for(act("files.write", str(sub / "n.txt"), args={"overwrite": False}), env.policy)
    assert write == GrantOffer(tool="files.write", scope=str(sub))
    rename = offer_for(act("files.rename", str(sub / "o"), str(sub / "n")), env.policy)
    assert rename == GrantOffer(tool="files.rename", scope=str(sub))


def test_offer_for_a_root_child_gives_the_root(env: Env) -> None:
    offer = offer_for(act("files.create_file", str(env.root / "n.txt")), env.policy)
    assert offer is not None and offer.scope == str(env.root)


def test_offer_for_transfers_uses_the_smallest_common_folder(env: Env) -> None:
    a, b = env.folder("p/a"), env.folder("p/b")
    (a / "f.txt").write_text("x")
    move = act("files.move", str(a / "f.txt"), str(b), str(b / "f.txt"))
    assert offer_for(move, env.policy) == GrantOffer(tool="files.move", scope=str(env.root / "p"))
    same = act("files.copy", str(a / "f.txt"), str(a), str(a / "f.txt"))
    assert offer_for(same, env.policy) == GrantOffer(tool="files.copy", scope=str(a))


def test_offer_for_transfer_across_roots_is_none(tmp_path: Path) -> None:
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    policy = PathPolicy([one, two], settings_dir=tmp_path / "settings")
    move = act("files.move", str(one / "f"), str(two), str(two / "f"))
    assert offer_for(move, policy) is None


def test_offer_for_app_tools(env: Env) -> None:
    close = offer_for(act("app.close", args={"app": "Calc"}), env.policy)
    assert close == GrantOffer(tool="app.close", app="calc")


def test_offer_for_refuses_everything_else(env: Env) -> None:
    sub = env.folder("a")
    cases = [
        act("files.delete", str(sub / "x"), risk=R.DANGEROUS),
        act("command.run", args={"command": "dir"}),
        act("browser.click", args={"id": 1}),
        act("device.lock"),
        act("files.create_file", str(env.tmp / "outside.txt")),
        act("files.create_file", "C:\\x.txt"),
        act("files.create_file", str(env.tmp / "settings" / "grants.json")),
        act("files.create_file", str(sub / "x"), risk=R.READ),
        act("files.write", str(sub / "x.txt"), args={"overwrite": True}, risk=R.DANGEROUS),
        act("files.create_file"),
        act("app.close", str(sub), args={"app": "calc"}),
        act("app.close", args={}),
    ]
    for action in cases:
        assert offer_for(action, env.policy) is None, action.tool


def test_an_offer_round_trips_through_the_store(env: Env) -> None:
    action = act("files.create_file", str(env.folder("a") / "x.txt"))
    offer = offer_for(action, env.policy)
    assert offer is not None
    env.store.add(offer, "button")
    assert env.store.covers(action)


# -- descriptions ------------------------------------------------------------


def test_descriptions_are_built_from_the_rule(env: Env) -> None:
    offer = GrantOffer(tool="files.create_file", scope=str(env.root))
    assert offer.description_ru == f"Создавать файлы в папке {env.root} без запроса"
    assert offer.description_en == f"Create files in the folder {env.root} without asking"
    close = GrantOffer(tool="app.close", app="calc")
    assert "calc" in close.description_ru and "calc" in close.description_en
    assert GrantOffer(tool="files.copy").describe("en").endswith("anywhere")


def test_revoke_removes_by_tool_scope_and_app(env: Env) -> None:
    a, b = env.folder("a"), env.folder("b")
    env.allow("files.create_file", a)
    env.allow("files.create_file", b)
    env.allow("files.create_folder", a)
    env.allow("app.close", app="calc")
    assert env.store.revoke(GrantOffer(tool="files.create_file", scope=str(a))) == 1
    assert env.store.revoke(GrantOffer(tool="files.create_file")) == 1
    assert env.store.revoke(GrantOffer(tool="app.close", app="notepad")) == 0
    assert env.store.revoke(GrantOffer(tool="app.close")) == 1
    assert [g.tool for g in env.store.list()] == ["files.create_folder"]


# -- app.type_text: only append may be granted -----------------------------------


def _typing(mode: str | None) -> ActionRequest:
    args: dict[str, Any] = {"app": "notepad", "text": "x"}
    if mode is not None:
        args["mode"] = mode
    return act("app.type_text", args=args)


def test_type_text_grant_covers_append_only(env: Env) -> None:
    env.allow("app.type_text", app="notepad")
    assert env.store.covers(_typing("append")) is not None
    assert env.store.covers(_typing("replace")) is None
    assert env.store.covers(_typing(None)) is None
    assert env.store.covers(_typing("APPEND")) is None
    gate = env.gate()
    assert gate.evaluate(_typing("append")).reason is ReasonCode.STANDING_PERMISSION
    assert gate.evaluate(_typing("replace")).verdict is Verdict.NEEDS_APPROVAL


def test_offer_for_type_text_needs_append(env: Env) -> None:
    assert offer_for(_typing("append"), env.policy) == GrantOffer(
        tool="app.type_text", app="notepad"
    )
    assert offer_for(_typing("replace"), env.policy) is None
    assert offer_for(_typing(None), env.policy) is None
    assert GrantOffer(tool="app.type_text", app="notepad").description_ru.startswith("Дописывать")
    assert GrantOffer(tool="app.type_text", app="notepad").description_en.startswith("Add text")
