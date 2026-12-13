import base64
import json
import os
import subprocess
import threading
from pathlib import Path

import pytest

from deskpilot.command import parser as parser_mod
from deskpilot.command.astmodel import AstNode, ParseFailed, ParseResult
from deskpilot.command.ceilings import COMMAND_MAX_CHARS, POWERSHELL_EXE
from deskpilot.command.parser import FakeParser, PowerShellParser

GOLDEN_PATH = Path(__file__).parent / "fixtures" / "command" / "ast_golden.json"
GOLDEN = {
    text: ParseResult.model_validate(raw)
    for text, raw in json.loads(GOLDEN_PATH.read_text(encoding="utf-8")).items()
}


def _types(text: str) -> list[str]:
    return [n.type for n in GOLDEN[text].nodes]


def _fake_run(monkeypatch: pytest.MonkeyPatch, **kwargs: object) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(argv)
        assert kw["shell"] is False
        if "raises" in kwargs:
            raise kwargs["raises"]  # type: ignore[misc]
        return subprocess.CompletedProcess(
            argv,
            kwargs.get("rc", 0),
            kwargs.get("out", b""),
            b"",  # type: ignore[arg-type]
        )

    monkeypatch.setattr(parser_mod.subprocess, "run", run)
    return calls


def test_golden_has_enough_fixtures() -> None:
    assert len(GOLDEN) >= 40


def test_golden_round_trip_through_fake_parser() -> None:
    fake = FakeParser(GOLDEN)
    for text, result in GOLDEN.items():
        assert fake.parse(text) == result
        assert result.text == text
        assert all(isinstance(n, AstNode) for n in result.nodes)


def test_fake_parser_unknown_text() -> None:
    with pytest.raises(ParseFailed, match="unknown_fixture"):
        FakeParser(GOLDEN).parse("never recorded")


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "empty_input"),
        ("x" * (COMMAND_MAX_CHARS + 1), "too_long"),
        ("a\x00b", "nul_byte"),
        ("a\nb", "newline"),
        ("a\rb", "newline"),
        ("a\x07b", "control_character"),
        ("a\u200bb", "control_character"),
        ("a\u202eb", "control_character"),
        ("a\u2066b", "control_character"),
        ("a\ufeffb", "control_character"),
    ],
)
def test_input_gate_rejects(text: str, reason: str, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _fake_run(monkeypatch)
    with pytest.raises(ParseFailed, match=reason):
        PowerShellParser().parse(text)
    assert calls == []


def test_iex_is_command_ast() -> None:
    nodes = GOLDEN["iex"].nodes
    cmd = next(n for n in nodes if n.type == "CommandAst")
    assert cmd.name == "iex"
    assert cmd.op == "Unknown"
    assert GOLDEN["iex"].errors == ()


def test_ampersand_variable() -> None:
    nodes = GOLDEN["& $x"].nodes
    cmd = next(n for n in nodes if n.type == "CommandAst")
    assert cmd.op == "Ampersand"
    var = next(n for n in nodes if n.type == "VariableExpressionAst")
    assert var.name == "x"
    assert var.parent == cmd.index


def test_member_invocation() -> None:
    assert "InvokeMemberExpressionAst" in _types(
        "[Net.WebClient]::new().DownloadString('http://x')"
    )


def test_unmatched_brace_has_errors() -> None:
    assert GOLDEN["Get-ChildItem -Path C:\\x -Filter *.txt }}} ("].errors


def test_parent_indexes_are_consistent() -> None:
    for result in GOLDEN.values():
        assert result.nodes[0].parent is None
        for n in result.nodes[1:]:
            assert n.parent is not None
            assert 0 <= n.parent < n.index


def test_unicode_dash_is_not_a_parameter() -> None:
    names = [n.name for n in GOLDEN["Remove-Item .\\a -\u2013Recurse"].nodes]
    assert "Recurse" not in names


def _argv_and_stdin(monkeypatch: pytest.MonkeyPatch, text: str) -> tuple[list[str], bytes]:
    seen: dict[str, object] = {}

    def run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[bytes]:
        seen["argv"] = argv
        seen["input"] = kw["input"]
        return subprocess.CompletedProcess(argv, 0, b'{"errors":[],"nodes":[]}', b"")

    monkeypatch.setattr(parser_mod.subprocess, "run", run)
    PowerShellParser().parse(text)
    return seen["argv"], seen["input"]  # type: ignore[return-value]


def test_text_never_in_command_line(monkeypatch: pytest.MonkeyPatch) -> None:
    text = "Get-ChildItem C:\\secret-marker"
    argv, stdin = _argv_and_stdin(monkeypatch, text)
    assert argv[0] == POWERSHELL_EXE
    assert argv[1:4] == ["-NoProfile", "-NonInteractive", "-EncodedCommand"]
    assert len(argv) == 5
    assert all("secret-marker" not in a for a in argv)
    assert base64.b64decode(stdin).decode("utf-8") == text
    script = base64.b64decode(argv[4]).decode("utf-16-le")
    assert script == parser_mod.PARSER_SCRIPT
    assert "Invoke-Expression" not in script
    assert "ParseInput" in script


def test_timeout_is_parse_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_run(monkeypatch, raises=subprocess.TimeoutExpired("x", 5))
    with pytest.raises(ParseFailed, match="parse_timeout"):
        PowerShellParser().parse("ls")


def test_missing_exe_is_parse_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_run(monkeypatch, raises=FileNotFoundError())
    with pytest.raises(ParseFailed, match="parser_unavailable"):
        PowerShellParser().parse("ls")


@pytest.mark.parametrize(
    ("rc", "out", "reason"),
    [
        (1, b"{}", "parser_exit_nonzero"),
        (0, b"not json", "parser_bad_output"),
        (0, b'{"errors":[]}', "parser_bad_output"),
        (0, b'{"errors":[],"nodes":[{"index":"x"}]}', "parser_bad_output"),
        (0, b"\xff\xfe", "parser_bad_output"),
        (0, b" " * (parser_mod.STDOUT_CAP + 1), "parser_output_oversize"),
    ],
)
def test_bad_output_is_parse_failed(
    rc: int, out: bytes, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_run(monkeypatch, rc=rc, out=out)
    with pytest.raises(ParseFailed, match=reason):
        PowerShellParser().parse("ls")


def test_cache_hit_and_failures_not_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    parser = PowerShellParser()
    calls = _fake_run(monkeypatch, out=b'{"errors":[],"nodes":[]}')
    first = parser.parse("ls")
    assert parser.parse("ls") is first
    assert len(calls) == 1

    calls = _fake_run(monkeypatch, rc=1)
    for _ in range(2):
        with pytest.raises(ParseFailed):
            parser.parse("pwd")
    assert len(calls) == 2


def test_cache_is_bounded_lru(monkeypatch: pytest.MonkeyPatch) -> None:
    parser = PowerShellParser(cache_size=2)
    calls = _fake_run(monkeypatch, out=b'{"errors":[],"nodes":[]}')
    for t in ("a", "b", "a", "c"):
        parser.parse(t)
    assert len(calls) == 3
    parser.parse("a")
    assert len(calls) == 3
    parser.parse("b")
    assert len(calls) == 4


def test_splat_flag_recorded() -> None:
    for text in ("Get-Process @a", "Get-ChildItem @p"):
        var = next(n for n in GOLDEN[text].nodes if n.type == "VariableExpressionAst")
        assert var.splat is True
    plain = next(n for n in GOLDEN["& $x"].nodes if n.type == "VariableExpressionAst")
    assert plain.splat is False


def test_concurrent_parses_only_raise_parse_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    parser = PowerShellParser(cache_size=4)
    _fake_run(monkeypatch, out=b'{"errors":[],"nodes":[]}')
    errors: list[BaseException] = []

    def work(k: int) -> None:
        for i in range(50):
            try:
                parser.parse(f"cmd{(i + k) % 9}" if i % 7 else "a\nb")
            except ParseFailed:
                pass
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

    threads = [threading.Thread(target=work, args=(k,)) for k in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(parser._cache) <= 4


# Not on the GitHub runner: powershell.exe there exceeds the 5 s parse limit on every call.
# The golden fixtures, recorded from the real parser, still run everywhere.
LIVE = pytest.mark.skipif(
    not Path(POWERSHELL_EXE).exists() or os.environ.get("GITHUB_ACTIONS") == "true",
    reason="needs a local powershell.exe 5.1",
)


@LIVE
@pytest.mark.parametrize("text", list(GOLDEN))
def test_live_parse_matches_golden(text: str) -> None:
    assert PowerShellParser().parse(text) == GOLDEN[text]


@LIVE
def test_live_non_ascii_round_trip() -> None:
    text = "Get-ChildItem .\\папка"
    result = PowerShellParser().parse(text)
    assert result == GOLDEN[text]
    assert any(n.value == ".\\папка" for n in result.nodes)
