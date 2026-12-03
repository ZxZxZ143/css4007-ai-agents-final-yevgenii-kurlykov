"""Safe execution of an already classified ExecPlan. The runner never decides policy."""

from __future__ import annotations

import base64
import contextlib
import ctypes
import html
import logging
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

_log = logging.getLogger(__name__)
_JOB_KILL_ON_CLOSE = 0x2000
_CHUNK = 8192
_JOIN_TIMEOUT_S = 2.0
_REFUSED_STDERR = (
    "refused: argv[0] must be an absolute local .exe/.com file and SystemRoot must be set"
)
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

_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?")
_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_CONTROL_RE = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2066-\u2069\ufeff\ud800-\udfff]"
)
_NATIVE_SUFFIXES = (".exe", ".com")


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


def _is_unc(path: str) -> bool:
    return path.startswith(("\\\\", "//"))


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
        if not entry or _is_unc(entry) or not os.path.isabs(entry) or not os.path.isdir(entry):
            continue
        real = os.path.realpath(entry)
        if _is_unc(real):
            continue
        if not any(_inside(os.path.normcase(real), root) for root in roots):
            kept.append(real)
    env["PATH"] = os.pathsep.join(kept)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def sanitize(text: str) -> str:
    """Strip ANSI CSI/OSC sequences, control, bidi and zero-width chars (keeps newline, tab)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return _CONTROL_RE.sub("", _ANSI_RE.sub("", _OSC_RE.sub("", text)))


class _BasicLimits(ctypes.Structure):
    _fields_ = (
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    )


class _IoCounters(ctypes.Structure):
    _fields_ = tuple((n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob"))


class _ExtendedLimits(ctypes.Structure):
    _fields_ = (
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    )


class _Job:
    """Windows job object (kill-on-close): terminating it kills every descendant.

    Residual window: the child runs briefly before it is assigned to the job
    (CREATE_SUSPENDED is not available through subprocess). A descendant spawned in
    that window is not in the job; kill_tree covers it while its parent is alive.
    If assignment fails, the psutil fallback remains and the failure is logged.
    """

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self._handle: int | None = None
        if os.name != "nt":
            return
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = ctypes.c_void_p
        k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        k32.SetInformationJobObject.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        k32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        self._k32 = k32
        handle = k32.CreateJobObjectW(None, None)
        if not handle:
            _log.debug("CreateJobObjectW failed: %s", ctypes.get_last_error())
            return
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = _JOB_KILL_ON_CLOSE
        ok = k32.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits))
        ok = ok and k32.AssignProcessToJobObject(handle, int(proc._handle))  # type: ignore[attr-defined]
        if ok:
            self._handle = handle
        else:
            _log.debug("job setup failed: %s", ctypes.get_last_error())
            k32.CloseHandle(handle)

    def terminate(self) -> None:
        if self._handle:
            self._k32.TerminateJobObject(self._handle, 1)

    def close(self) -> None:
        if self._handle:
            self._k32.CloseHandle(self._handle)
            self._handle = None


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


def _unescape_xml_char(match: re.Match[str]) -> str:
    code = int(match.group(1), 16)
    return "\ufffd" if 0xD800 <= code <= 0xDFFF else chr(code)


def clixml_to_text(text: str) -> str:
    """PowerShell wraps stderr in CLIXML under -EncodedCommand; keep only error/warning text.

    Never raises: on any failure the input is returned unchanged.
    """
    try:
        if not text.startswith("#< CLIXML"):
            return text
        pattern = r'<S S="(?:Error|warning|verbose|debug)">(.*?)</S>'
        joined = "".join(re.findall(pattern, text, re.DOTALL))
        return html.unescape(re.sub(r"_x([0-9A-Fa-f]{4})_", _unescape_xml_char, joined))
    except Exception:
        return text


def decode_output(
    data: bytes, kind: Literal["native", "cmdlet"], *, is_stderr: bool = False
) -> str:
    if kind == "cmdlet":
        text = data.decode("utf-8", errors="replace")
        return clixml_to_text(text) if is_stderr else text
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
    """Executes a classified plan with hard bounds; the caller validates cwd.

    Invalid native argv[0] (relative, UNC, not .exe/.com, not a file), a missing
    powershell or a missing SystemRoot gives exit_code None and a fixed stderr;
    nothing is executed.
    """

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
            argv = [
                POWERSHELL_EXE,
                "-NoProfile",
                "-NonInteractive",
                "-EncodedCommand",
                encoded,
            ]
            return argv, POWERSHELL_EXE
        exe = plan.argv[0] if plan.argv else ""
        if _is_unc(exe) or not os.path.isabs(exe) or not os.path.isfile(exe):
            return None
        if not exe.lower().endswith(_NATIVE_SUFFIXES):
            return None
        return list(plan.argv), exe

    def run(self, plan: ExecPlan) -> RunResult:
        built = self._command_line(plan)
        if built is None:
            return self._refuse(plan)
        argv, resolved = built
        env = build_env(os.environ, self._forbidden_roots)
        if "SystemRoot" not in env:
            return self._refuse(plan)
        timeout = max(1, min(plan.timeout_s, COMMAND_HARD_TIMEOUT_S))
        started = time.monotonic()
        proc = subprocess.Popen(
            argv,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=plan.cwd,
            env=env,
            creationflags=_CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP,
        )
        assert proc.stdout is not None and proc.stderr is not None
        job = _Job(proc)
        overflow = threading.Event()
        readers = (_Reader(proc.stdout, overflow), _Reader(proc.stderr, overflow))
        timed_out = False
        try:
            for reader in readers:
                reader.start()
            while proc.poll() is None and not overflow.is_set():
                if time.monotonic() - started >= timeout:
                    timed_out = True
                    break
                time.sleep(0.02)
        finally:
            job.terminate()
            kill_tree(proc)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=_JOIN_TIMEOUT_S)
            for reader in readers:
                if reader.is_alive():
                    reader.join(_JOIN_TIMEOUT_S)
            job.close()
            if not any(reader.is_alive() for reader in readers):
                proc.stdout.close()
                proc.stderr.close()
        out_raw = decode_output(bytes(readers[0].data), plan.kind)
        err_raw = decode_output(bytes(readers[1].data), plan.kind, is_stderr=True)
        out, out_cut = truncate_output(sanitize(out_raw))
        err, err_cut = truncate_output(sanitize(err_raw))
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
