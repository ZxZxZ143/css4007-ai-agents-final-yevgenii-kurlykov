"""Safe execution of an already classified ExecPlan. The runner never decides policy."""

from __future__ import annotations

import base64
import contextlib
import ctypes
import os
import re
import subprocess
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import IO, Literal, Protocol

import psutil
from pydantic import BaseModel, ConfigDict

# TODO(SY-03.4): import from ceilings
COMMAND_HARD_TIMEOUT_S = 120
COMMAND_OUTPUT_HEAD = 2500
COMMAND_OUTPUT_TAIL = 1400
COMMAND_OUTPUT_MAX_LINES = 200
COMMAND_DRAIN_MAX_BYTES = 4 * 1024 * 1024
POWERSHELL_EXE = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"

_CHUNK = 8192
_JOIN_TIMEOUT_S = 2.0
_REFUSED_STDERR = "refused: argv[0] must be an absolute path to an existing file"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

FIXED_PREFIX = (
    "$ProgressPreference='SilentlyContinue'\n"
    "[Console]::OutputEncoding=[Text.Encoding]::UTF8\n"
    "$OutputEncoding=[Text.Encoding]::UTF8\n"
    "$ExecutionContext.SessionState.LanguageMode='ConstrainedLanguage'"
)

ENV_ALLOWLIST = (
    "SystemRoot",
    "SystemDrive",
    "windir",
    "PATHEXT",
    "USERPROFILE",
    "LOCALAPPDATA",
    "APPDATA",
    "TEMP",
    "TMP",
    "OS",
    "PROCESSOR_ARCHITECTURE",
)

_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


class ExecPlan(BaseModel):
    model_config = ConfigDict(frozen=True)
    kind: Literal["native", "cmdlet"]
    text: str
    argv: tuple[str, ...] = ()
    cwd: Path
    timeout_s: int


class RunResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    exit_code: int | None
    stdout: str
    stderr: str
    truncated: bool
    timed_out: bool
    duration_ms: int
    resolved_exe: str | None


class Runner(Protocol):
    def run(self, plan: ExecPlan) -> RunResult: ...


def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("\\/") + os.sep)


def build_env(
    source: Mapping[str, str], forbidden_path_roots: Sequence[Path] = ()
) -> dict[str, str]:
    """Allowlisted environment; PATH keeps existing entries outside forbidden roots."""
    lowered = {k.lower(): v for k, v in source.items()}
    env = {name: lowered[name.lower()] for name in ENV_ALLOWLIST if name.lower() in lowered}
    roots = [_norm(str(r)) for r in forbidden_path_roots]
    kept: list[str] = []
    for entry in lowered.get("path", "").split(os.pathsep):
        if not entry or not os.path.isdir(entry):
            continue
        real = _norm(entry)
        if not any(_inside(real, root) for root in roots):
            kept.append(entry)
    env["PATH"] = os.pathsep.join(kept)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def sanitize(text: str) -> str:
    """Strip ANSI CSI sequences and control characters except newline and tab."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return _CONTROL_RE.sub("", _ANSI_RE.sub("", text))


def truncate_output(
    text: str,
    head: int = COMMAND_OUTPUT_HEAD,
    tail: int = COMMAND_OUTPUT_TAIL,
    max_lines: int = COMMAND_OUTPUT_MAX_LINES,
) -> tuple[str, bool]:
    """Cap lines, then keep head and tail characters. Returns (text, truncated)."""
    truncated = False
    lines = text.split("\n")
    if len(lines) > max_lines:
        half = max_lines // 2
        omitted = len(lines) - 2 * half
        lines = [*lines[:half], f"…[{omitted} lines omitted]…", *lines[len(lines) - half :]]
        text = "\n".join(lines)
        truncated = True
    if len(text) > head + tail:
        omitted = len(text) - head - tail
        text = f"{text[:head]}\n…[{omitted} chars omitted]…\n{text[len(text) - tail :]}"
        truncated = True
    return text, truncated


def _oem_codepage() -> str:
    try:
        return f"cp{ctypes.windll.kernel32.GetOEMCP()}"  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return "utf-8"


def decode_output(data: bytes, kind: Literal["native", "cmdlet"]) -> str:
    if kind == "cmdlet":
        return data.decode("utf-8", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode(_oem_codepage(), errors="replace")


def kill_tree(proc: subprocess.Popen[bytes]) -> None:
    """Kill all descendants, then the process itself; bounded retries."""
    try:
        root = psutil.Process(proc.pid)
    except psutil.NoSuchProcess:
        return
    for _ in range(10):
        try:
            victims = [*root.children(recursive=True), root]
        except psutil.NoSuchProcess:
            victims = [root]
        for victim in victims:
            with contextlib.suppress(psutil.NoSuchProcess):
                victim.kill()
        _, alive = psutil.wait_procs(victims, timeout=0.5)
        if not alive:
            return


class _Reader(threading.Thread):
    """Drains one pipe, keeping at most COMMAND_DRAIN_MAX_BYTES."""

    def __init__(self, stream: IO[bytes], overflow: threading.Event) -> None:
        super().__init__(daemon=True)
        self._stream = stream
        self._overflow = overflow
        self.data = bytearray()

    def run(self) -> None:
        read = getattr(self._stream, "read1", self._stream.read)
        try:
            while chunk := read(_CHUNK):
                room = COMMAND_DRAIN_MAX_BYTES - len(self.data)
                self.data += chunk[:room]
                if len(chunk) > room:
                    self._overflow.set()
                    return
        except (OSError, ValueError):
            return


class RealRunner:
    """Refuses (exit_code None, fixed stderr, nothing executed) invalid native argv[0]."""

    def __init__(self, forbidden_path_roots: Sequence[Path] = ()) -> None:
        self._forbidden_roots = tuple(forbidden_path_roots)

    @staticmethod
    def _refuse(plan: ExecPlan) -> RunResult:
        return RunResult(
            exit_code=None,
            stdout="",
            stderr=_REFUSED_STDERR,
            truncated=False,
            timed_out=False,
            duration_ms=0,
            resolved_exe=plan.argv[0] if plan.argv else None,
        )

    @staticmethod
    def _command_line(plan: ExecPlan) -> tuple[list[str], str] | None:
        if plan.kind == "cmdlet":
            if not os.path.isfile(POWERSHELL_EXE):
                return None
            script = FIXED_PREFIX + "\n" + plan.text
            encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
            argv = [POWERSHELL_EXE, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
            return argv, POWERSHELL_EXE
        exe = plan.argv[0] if plan.argv else ""
        if not (os.path.isabs(exe) and os.path.isfile(exe)):
            return None
        return list(plan.argv), exe

    def run(self, plan: ExecPlan) -> RunResult:
        built = self._command_line(plan)
        if built is None:
            return self._refuse(plan)
        argv, resolved = built
        timeout = max(1, min(plan.timeout_s, COMMAND_HARD_TIMEOUT_S))
        started = time.monotonic()
        proc = subprocess.Popen(
            argv,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=plan.cwd,
            env=build_env(os.environ, self._forbidden_roots),
            creationflags=_CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP,
        )
        assert proc.stdout is not None and proc.stderr is not None
        overflow = threading.Event()
        readers = (_Reader(proc.stdout, overflow), _Reader(proc.stderr, overflow))
        for reader in readers:
            reader.start()
        timed_out = False
        while proc.poll() is None and not overflow.is_set():
            if time.monotonic() - started >= timeout:
                timed_out = True
                break
            time.sleep(0.02)
        if proc.poll() is None:
            kill_tree(proc)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=_JOIN_TIMEOUT_S)
        for reader in readers:
            reader.join(_JOIN_TIMEOUT_S)
        proc.stdout.close()
        proc.stderr.close()
        out, out_cut = truncate_output(sanitize(decode_output(bytes(readers[0].data), plan.kind)))
        err, err_cut = truncate_output(sanitize(decode_output(bytes(readers[1].data), plan.kind)))
        killed = timed_out or overflow.is_set()
        return RunResult(
            exit_code=None if killed else proc.returncode,
            stdout=out,
            stderr=err,
            truncated=out_cut or err_cut or overflow.is_set(),
            timed_out=timed_out,
            duration_ms=int((time.monotonic() - started) * 1000),
            resolved_exe=resolved,
        )


class MockRunner:
    """Records plans and returns scripted results (default: exit 0, no output)."""

    def __init__(self, results: Sequence[RunResult] = ()) -> None:
        self._results = list(results)
        self.calls: list[ExecPlan] = []

    def run(self, plan: ExecPlan) -> RunResult:
        self.calls.append(plan)
        if self._results:
            return self._results.pop(0)
        return RunResult(
            exit_code=0,
            stdout="",
            stderr="",
            truncated=False,
            timed_out=False,
            duration_ms=0,
            resolved_exe=plan.argv[0] if plan.argv else None,
        )
