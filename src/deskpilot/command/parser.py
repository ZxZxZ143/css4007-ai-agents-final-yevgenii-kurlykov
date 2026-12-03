"""PowerShell AST parser: parse only, user text is never evaluated."""

import base64
import json
import os
import subprocess
import tempfile
import threading
import unicodedata
from collections import OrderedDict
from collections.abc import Mapping
from typing import Protocol

from pydantic import ValidationError

from deskpilot.command.astmodel import AstNode, ParseFailed, ParseResult
from deskpilot.command.ceilings import (
    COMMAND_MAX_CHARS,
    COMMAND_PARSE_TIMEOUT_S,
    POWERSHELL_EXE,
)

STDOUT_CAP = 256 * 1024
CACHE_SIZE = 64
# The stdout cap is checked after the run: the fixed script emits a few KB for at most
# COMMAND_MAX_CHARS characters, and the 5 s timeout bounds what a misbehaving child can buffer.
_ENV_KEYS = ("SystemRoot", "SystemDrive", "windir", "TEMP", "TMP", "PATHEXT")

# Fixed script: reads base64(UTF-8) text from stdin and only calls ParseInput.
PARSER_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$b64 = [Console]::In.ReadToEnd().Trim()
$text = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b64))
$tokens = $null
$errs = $null
$ast = [System.Management.Automation.Language.Parser]::ParseInput($text, [ref]$tokens, [ref]$errs)
$all = @($ast.FindAll({ param($n) $true }, $true))
$ids = New-Object 'System.Collections.Generic.Dictionary[object,int]'
for ($i = 0; $i -lt $all.Count; $i++) { $ids[$all[$i]] = $i }
$nodes = for ($i = 0; $i -lt $all.Count; $i++) {
  $n = $all[$i]
  $o = [ordered]@{ index = $i; parent = $null; type = $n.GetType().Name
    start = $n.Extent.StartOffset; end = $n.Extent.EndOffset }
  if ($n.Parent -ne $null -and $ids.ContainsKey($n.Parent)) { $o.parent = $ids[$n.Parent] }
  if ($n -is [System.Management.Automation.Language.CommandAst]) {
    $o.op = $n.InvocationOperator.ToString(); $o.name = $n.GetCommandName() }
  if ($n -is [System.Management.Automation.Language.CommandParameterAst]) {
    $o.name = $n.ParameterName }
  if ($n -is [System.Management.Automation.Language.StringConstantExpressionAst]) {
    $o.value = $n.Value; $o.string_type = $n.StringConstantType.ToString() }
  elseif ($n -is [System.Management.Automation.Language.ConstantExpressionAst]) {
    $o.value = [string]$n.Value }
  if ($n -is [System.Management.Automation.Language.VariableExpressionAst]) {
    $o.name = $n.VariablePath.UserPath; $o.splat = [bool]$n.Splatted }
  [pscustomobject]$o
}
$res = [ordered]@{ errors = @($errs | ForEach-Object { $_.ErrorId }); nodes = @($nodes) }
$json = $res | ConvertTo-Json -Compress -Depth 5
$json = [regex]::Replace($json, '[^\x00-\x7F]', { param($m) '\u{0:x4}' -f [int][char]$m.Value })
[Console]::Out.Write($json)
"""

_ENCODED_SCRIPT = base64.b64encode(PARSER_SCRIPT.encode("utf-16-le")).decode("ascii")
_BAD_CATEGORIES = {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}


class Parser(Protocol):
    def parse(self, text: str) -> ParseResult: ...


def check_input(text: str) -> None:
    """Input gate. Raises ParseFailed with a fixed reason code."""
    if not text.strip():
        raise ParseFailed("empty_input")
    if len(text) > COMMAND_MAX_CHARS:
        raise ParseFailed("too_long")
    if "\x00" in text:
        raise ParseFailed("nul_byte")
    if "\r" in text or "\n" in text:
        raise ParseFailed("newline")
    if any(unicodedata.category(ch) in _BAD_CATEGORIES for ch in text):
        raise ParseFailed("control_character")


class PowerShellParser:
    def __init__(self, cache_size: int = CACHE_SIZE) -> None:
        self._cache: OrderedDict[str, ParseResult] = OrderedDict()
        self._cache_size = cache_size
        self._lock = threading.Lock()

    def parse(self, text: str) -> ParseResult:
        check_input(text)
        with self._lock:
            cached = self._cache.get(text)
            if cached is not None:
                self._cache.move_to_end(text)
                return cached
        result = self._run(text)
        with self._lock:
            self._cache[text] = result
            self._cache.move_to_end(text)
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return result

    def _run(self, text: str) -> ParseResult:
        argv = [
            POWERSHELL_EXE,
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
            _ENCODED_SCRIPT,
        ]
        stdin = base64.b64encode(text.encode("utf-8"))
        try:
            proc = subprocess.run(
                argv,
                input=stdin,
                capture_output=True,
                timeout=COMMAND_PARSE_TIMEOUT_S,
                shell=False,
                check=False,
                cwd=tempfile.gettempdir(),
                env={k: os.environ[k] for k in _ENV_KEYS if k in os.environ},
            )
        except subprocess.TimeoutExpired as exc:
            raise ParseFailed("parse_timeout") from exc
        except OSError as exc:
            raise ParseFailed("parser_unavailable") from exc
        if proc.returncode != 0:
            raise ParseFailed("parser_exit_nonzero")
        if len(proc.stdout) > STDOUT_CAP:
            raise ParseFailed("parser_output_oversize")
        return _decode(text, proc.stdout)


def _decode(text: str, raw: bytes) -> ParseResult:
    try:
        data = json.loads(raw.decode("ascii"))
        nodes = tuple(AstNode.model_validate(n) for n in data["nodes"])
        errors = tuple(str(e) for e in data["errors"])
        return ParseResult(text=text, nodes=nodes, errors=errors)
    except (ValueError, KeyError, TypeError, ValidationError) as exc:
        raise ParseFailed("parser_bad_output") from exc


class FakeParser:
    """Returns recorded results for exact texts; for tests."""

    def __init__(self, fixtures: Mapping[str, ParseResult]) -> None:
        self._fixtures = dict(fixtures)

    def parse(self, text: str) -> ParseResult:
        try:
            return self._fixtures[text]
        except KeyError:
            raise ParseFailed("unknown_fixture") from None
