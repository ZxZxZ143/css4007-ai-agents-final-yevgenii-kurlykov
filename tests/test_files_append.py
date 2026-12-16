"""FX-10.1: files.append adds to the end of an existing text file and never rewrites it."""

import os
import sys
from pathlib import Path

import pytest

from deskpilot import limits
from deskpilot.adapters import ToolContext, ToolOutcome, ToolRegistry, register_file_tools
from deskpilot.policy import (
    ActionGate,
    ApprovalStore,
    BudgetTracker,
    GrantOffer,
    GrantStore,
    PathPolicy,
    ProvenanceFlag,
    ReasonCode,
    RiskClass,
    Verdict,
    offer_for,
)
from deskpilot.policy.grant_phrases import parse_grant_phrase
from deskpilot.settings import Settings

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")


class Env:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.root = tmp / "sandbox"
        self.root.mkdir()
        self.settings = Settings(allowed_roots=(self.root,))
        self.policy = PathPolicy([self.root], settings_dir=tmp / "settings")
        self.registry = ToolRegistry()
        register_file_tools(self.registry)
        self.approvals = ApprovalStore()
        self.grants = GrantStore(tmp / "settings" / "grants.json", self.policy)
        self.gate = ActionGate(
            self.settings,
            tool_risks=self.registry.tool_risks(),
            paths=self.policy,
            budgets=BudgetTracker(self.settings.budgets),
            approvals=self.approvals,
            file_ops=self.registry.file_ops,
            grants=self.grants,
        )
        self.ctx = ToolContext(
            run_id="run1",
            settings=self.settings,
            path_policy=self.policy,
            mode="mock",
            sandbox_dir=self.root,
        )

    def action(self, tool: str, **args: object):  # noqa: ANN201
        return self.registry.build_action("run1", tool, args)

    def run(self, tool: str, **args: object) -> ToolOutcome:
        action = self.action(tool, **args)
        decision = self.gate.evaluate(action)
        approval_id = None
        if decision.verdict is Verdict.NEEDS_APPROVAL:
            request = self.gate.request_approval(action, decision)
            self.approvals.resolve_text(request.approval_id, True)
            approval_id = request.approval_id
        permit = self.gate.authorize(action, approval_id=approval_id)
        return self.registry.dispatch(action, permit, self.ctx)

    def put(self, name: str, data: bytes) -> Path:
        path = self.root / name
        path.write_bytes(data)
        return path


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def err(outcome: ToolOutcome) -> str | None:
    return outcome.error.kind if outcome.error else None


# -- behaviour ---------------------------------------------------------------------------


def test_appends_after_missing_final_newline(env: Env) -> None:
    f = env.put("a.txt", b"one")
    out = env.run("files.append", path=str(f), text="two")
    assert out.ok and out.verify is not None and out.verify.ok
    assert f.read_bytes() == b"one\ntwo"
    assert out.data["bytes"] == 4 and out.data["size"] == 7


def test_keeps_old_bytes_and_adds_no_break_after_final_newline(env: Env) -> None:
    f = env.put("a.txt", b"one\n")
    assert env.run("files.append", path=str(f), text="two\n").ok
    assert f.read_bytes() == b"one\ntwo\n"


@pytest.mark.parametrize("text", ["final", "\nfinal", "\r\nfinal"])
def test_leading_break_in_the_text_gives_no_blank_line(env: Env, text: str) -> None:
    path = env.put("a.txt", b"draft")
    assert env.run("files.append", path=str(path), text=text).ok
    assert path.read_bytes().replace(b"\r\n", b"\n") == b"draft\nfinal"


def test_crlf_file_gets_crlf_without_doubling(env: Env) -> None:
    f = env.put("a.txt", b"one\r\ntwo")
    out = env.run("files.append", path=str(f), text="x\r\ny\nz")
    assert out.ok and out.verify is not None and out.verify.ok
    assert f.read_bytes() == b"one\r\ntwo\r\nx\r\ny\r\nz"


def test_lf_file_stays_lf_when_text_has_crlf(env: Env) -> None:
    f = env.put("a.txt", b"one\ntwo\n")
    assert env.run("files.append", path=str(f), text="x\r\ny").ok
    assert f.read_bytes() == b"one\ntwo\nx\ny"


def test_empty_file_gets_text_as_is(env: Env) -> None:
    f = env.put("a.txt", b"")
    out = env.run("files.append", path=str(f), text="first")
    assert out.ok and f.read_bytes() == b"first"


def test_utf8_bom_file_is_accepted(env: Env) -> None:
    f = env.put("a.txt", "﻿привет".encode())
    assert env.run("files.append", path=str(f), text="мир").ok
    assert f.read_bytes() == "﻿привет\nмир".encode()


@pytest.mark.parametrize(
    "data",
    [
        "hello\nworld".encode("utf-16"),
        "привет мир".encode("cp1251"),
        b"abc\x00def",
    ],
)
def test_non_utf8_file_is_refused_and_untouched(env: Env, data: bytes) -> None:
    f = env.put("a.txt", data)
    out = env.run("files.append", path=str(f), text="more")
    assert err(out) == "unsupported"
    assert f.read_bytes() == data


def test_missing_file_is_not_created(env: Env) -> None:
    out = env.run("files.append", path=str(env.root / "new.txt"), text="x")
    assert err(out) == "not_found"
    assert out.error is not None and "files.create_file" in out.error.message
    assert not (env.root / "new.txt").exists()


def test_folder_is_refused(env: Env) -> None:
    (env.root / "d.txt").mkdir()
    assert err(env.run("files.append", path=str(env.root / "d.txt"), text="x")) == "unsupported"


def test_hard_link_to_an_outside_file_is_refused(env: Env) -> None:
    outside = env.tmp / "outside.txt"
    outside.write_bytes(b"old")
    try:
        os.link(outside, env.root / "a.txt")
    except OSError:
        pytest.skip("hard links are not supported here")
    assert err(env.run("files.append", path=str(env.root / "a.txt"), text="x")) == "unsupported"
    assert outside.read_bytes() == b"old"


def test_symlink_is_refused(env: Env) -> None:
    target = env.put("real.txt", b"keep")
    link = env.root / "link.txt"
    try:
        os.symlink(target, link)
    except OSError:
        pytest.skip("symlinks are not permitted here")
    assert err(env.run("files.append", path=str(link), text="x")) == "unsupported"
    assert target.read_bytes() == b"keep"


@pytest.mark.parametrize(("name", "kind"), [("a.exe", "unsupported"), ("a.docx", "unsupported")])
def test_forbidden_suffix(env: Env, name: str, kind: str) -> None:
    f = env.put(name, b"x")
    assert err(env.run("files.append", path=str(f), text="y")) == kind
    assert f.read_bytes() == b"x"


def test_too_large_existing_file_is_refused(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("deskpilot.adapters.files.MAX_APPEND_FILE_BYTES", 3)
    f = env.put("a.txt", b"abcd")
    assert err(env.run("files.append", path=str(f), text="x")) == "unsupported"


def test_path_outside_allowed_roots_is_denied_by_the_gate(env: Env) -> None:
    outside = env.tmp / "outside.txt"
    outside.write_bytes(b"x")
    decision = env.gate.evaluate(env.action("files.append", path=str(outside), text="y"))
    assert decision.verdict is Verdict.DENY
    assert outside.read_bytes() == b"x"


def test_empty_and_overlong_text_are_invalid(env: Env) -> None:
    f = env.put("a.txt", b"x")
    with pytest.raises(Exception, match="validation"):
        env.action("files.append", path=str(f), text="")
    with pytest.raises(Exception, match="validation"):
        env.action("files.append", path=str(f), text="x" * 100_001)


def test_verify_detects_a_changed_end(env: Env) -> None:
    f = env.put("a.txt", b"one")
    out = env.run("files.append", path=str(f), text="two")
    assert out.verify is not None and out.verify.ok
    spec = env.registry.get("files.append")
    args = spec.args_model(path=str(f), text="two")
    result = spec.result_model(**out.data)
    f.write_bytes(b"one\nXXX")
    assert spec.verify is not None and not spec.verify(args, result, env.ctx).ok
    f.write_bytes(b"one\ntwo!")
    assert not spec.verify(args, result, env.ctx).ok


# -- risk, approval text, conformance ---------------------------------------------------------


def test_risk_is_modify_and_approval_summary_has_text(env: Env) -> None:
    f = env.put("a.txt", b"x")
    action = env.action("files.append", path=str(f), text="secret line")
    assert action.risk_class is RiskClass.MODIFY
    decision = env.gate.evaluate(action)
    assert decision.verdict is Verdict.NEEDS_APPROVAL
    spec = env.registry.get("files.append")
    assert spec.summary is not None
    args = spec.args_model(**action.args)
    ru, en = spec.summary(args, "ru"), spec.summary(args, "en")
    assert "Дописать в конец файла" in ru and "старое содержимое сохраняется" in ru
    assert "secret line" in ru and "secret line" in en and "old content is kept" in en


# -- grants --------------------------------------------------------------------------------


def test_constants() -> None:
    assert "files.append" in limits.GRANTABLE_TOOLS
    assert "files.append" not in limits.CREATE_ONLY_TOOLS


def _append(env: Env, name: str = "a.txt", flags: frozenset[ProvenanceFlag] = frozenset()):  # noqa: ANN202
    action = env.action("files.append", path=str(env.root / name), text="more")
    return action.model_copy(update={"provenance": flags})


def test_gate_asks_without_grant_and_allows_with_one(env: Env) -> None:
    env.put("a.txt", b"x")
    assert env.gate.evaluate(_append(env)).verdict is Verdict.NEEDS_APPROVAL
    offer = offer_for(_append(env), env.policy)
    assert offer is not None and offer.tool == "files.append"
    env.grants.add(offer, "button")
    decision = env.gate.evaluate(_append(env))
    assert decision.verdict is Verdict.ALLOW and decision.reason is ReasonCode.STANDING_PERMISSION


def test_grant_is_suspended_after_untrusted_content(env: Env) -> None:
    env.grants.add(GrantOffer(tool="files.append", scope=str(env.root)), "button")
    assert env.gate.evaluate(_append(env)).reason is ReasonCode.STANDING_PERMISSION
    tainted = frozenset({ProvenanceFlag.UNTRUSTED_CONTENT})
    assert env.gate.evaluate(_append(env, flags=tainted)).verdict is Verdict.NEEDS_APPROVAL
    assert env.gate.evaluate(_append(env)).verdict is Verdict.NEEDS_APPROVAL  # stays suspended


@pytest.mark.parametrize("other", ["files.write", "files.create_file"])
def test_other_file_grants_do_not_cover_append(env: Env, other: str) -> None:
    env.grants.add(GrantOffer(tool=other, scope=str(env.root)), "button")
    assert env.gate.evaluate(_append(env)).verdict is Verdict.NEEDS_APPROVAL


def test_append_grant_does_not_cover_write_or_create(env: Env) -> None:
    env.grants.add(GrantOffer(tool="files.append", scope=str(env.root)), "button")
    for tool in ("files.write", "files.create_file"):
        action = env.action(tool, path=str(env.root / "n.txt"), text="x")
        assert env.gate.evaluate(action).verdict is Verdict.NEEDS_APPROVAL


# -- grant phrases ---------------------------------------------------------------------------


@pytest.fixture
def phrase_settings(tmp_path: Path) -> Settings:
    docs = tmp_path / "Documents"
    docs.mkdir()
    return Settings(allowed_roots=(docs,), app_allowlist=("notepad", "calc"))


def _tools(text: str, settings: Settings) -> set[str]:
    offers = parse_grant_phrase(text, settings)
    assert offers is not None
    return {o.tool for o in offers}


@pytest.mark.parametrize(
    "text",
    [
        "можно дописывать в файлы без запроса",
        "можно добавлять текст в файлы без запроса",
        "дописывать текст в файлы можно без подтверждения",
        "you can append to files without asking",
        "append to files without asking",
    ],
)
def test_append_phrases(phrase_settings: Settings, text: str) -> None:
    assert _tools(text, phrase_settings) == {"files.append"}


def test_create_and_write_phrases_do_not_include_append(phrase_settings: Settings) -> None:
    assert "files.append" not in _tools("файлы можно создавать без запроса", phrase_settings)
    assert _tools("можно записывать в файлы без запроса", phrase_settings) == {"files.write"}
