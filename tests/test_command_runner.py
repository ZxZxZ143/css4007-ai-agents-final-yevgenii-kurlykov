import os
import sys
import time
from pathlib import Path

import psutil
import pytest

from deskpilot.command import runner as r
from deskpilot.command.runner import (
    ExecPlan,
    MockRunner,
    RealRunner,
    RunResult,
    build_env,
    sanitize,
    truncate_output,
)

win = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
ps = pytest.mark.skipif(not os.path.isfile(r.POWERSHELL_EXE), reason="no powershell")


def native(tmp_path: Path, code: str, timeout: int = 20) -> ExecPlan:
    return ExecPlan(
        kind="native",
        text=code,
        argv=(sys.executable, "-c", code),
        cwd=tmp_path,
        timeout_s=timeout,
    )


def cmdlet(tmp_path: Path, text: str) -> ExecPlan:
    return ExecPlan(kind="cmdlet", text=text, cwd=tmp_path, timeout_s=30)


def test_env_allowlist_hides_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-fake")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("PIP_INDEX_URL", "http://x")
    res = RealRunner().run(native(tmp_path, "import os;print(','.join(sorted(os.environ)))"))
    keys = {k.lower() for k in res.stdout.strip().split(",")}
    assert res.exit_code == 0
    assert not keys & {"openai_api_key", "pythonpath", "pip_index_url"}
    assert "pythonutf8" in keys


def test_build_env_path_filtering(tmp_path):
    bad = tmp_path / "bad"
    good = tmp_path / "good"
    bad.mkdir()
    good.mkdir()
    src = {"PATH": os.pathsep.join([str(bad), str(good), str(tmp_path / "missing")]), "X": "1"}
    env = build_env(src, [bad])
    assert env["PATH"] == str(good)
    assert "X" not in env
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"


def test_truncate_pure_head_tail_and_lines():
    text, cut = truncate_output("a" * 100, head=10, tail=5)
    assert cut and text.startswith("a" * 10) and text.endswith("a" * 5)
    assert "85 chars omitted" in text
    assert truncate_output("short") == ("short", False)
    many = "\n".join(str(i) for i in range(1000))
    out, cut = truncate_output(many, head=10**6, tail=10**6)
    assert cut and len(out.split("\n")) <= r.COMMAND_OUTPUT_MAX_LINES + 1
    assert out.startswith("0\n") and out.endswith("999")


def test_sanitize_strips_ansi_and_controls():
    assert sanitize("\x1b[31mred\x1b[0m\x00a\tb\r\nc\x07") == "reda\tb\nc"


def test_real_child_large_output_truncated(tmp_path):
    code = "import sys;sys.stdout.write(('y'*79+chr(10))*25000)"
    res = RealRunner().run(native(tmp_path, code))
    assert res.truncated and not res.timed_out and res.exit_code == 0
    assert len(res.stdout) <= r.COMMAND_OUTPUT_HEAD + r.COMMAND_OUTPUT_TAIL + 100


def test_drain_cap_kills_endless_writer(tmp_path):
    code = "import sys\nwhile True: sys.stdout.write('z'*65536); sys.stdout.flush()"
    res = RealRunner().run(native(tmp_path, code, timeout=60))
    assert res.truncated and res.exit_code is None and not res.timed_out


def test_timeout_kills_grandchild(tmp_path):
    code = (
        "import subprocess,sys,time;"
        "c=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
        "print(c.pid,flush=True);time.sleep(60)"
    )
    start = time.monotonic()
    res = RealRunner().run(native(tmp_path, code, timeout=2))
    assert res.timed_out and res.exit_code is None
    assert time.monotonic() - start < 15
    pid = int(res.stdout.split()[0])
    time.sleep(0.3)
    assert not psutil.pid_exists(pid)


def test_native_cyrillic_roundtrip(tmp_path):
    res = RealRunner().run(native(tmp_path, "print('Привет, мир')"))
    assert res.stdout.strip() == "Привет, мир"
    assert res.resolved_exe == sys.executable
    assert res.duration_ms >= 0


def test_native_oem_fallback(monkeypatch):
    monkeypatch.setattr(r, "_oem_codepage", lambda: "cp866")
    assert r.decode_output("Привет".encode("cp866"), "native") == "Привет"


def test_relative_or_missing_argv_refused(tmp_path):
    for argv in (("python", "-c", "1"), (str(tmp_path / "nope.exe"),), ()):
        plan = ExecPlan(kind="native", text="x", argv=argv, cwd=tmp_path, timeout_s=5)
        res = RealRunner().run(plan)
        assert res.exit_code is None and "refused" in res.stderr


@win
@ps
def test_cmdlet_smoke_and_cyrillic(tmp_path):
    (tmp_path / "файл.txt").write_text("x", encoding="utf-8")
    res = RealRunner().run(cmdlet(tmp_path, f"Get-ChildItem '{tmp_path}'"))
    assert res.exit_code == 0, res.stderr
    assert "файл.txt" in res.stdout
    assert res.resolved_exe == r.POWERSHELL_EXE


@win
@ps
def test_cmdlet_constrained_language_active(tmp_path):
    res = RealRunner().run(cmdlet(tmp_path, "$ExecutionContext.SessionState.LanguageMode"))
    assert res.stdout.strip() == "ConstrainedLanguage", (res.stdout, res.stderr)
    blocked = RealRunner().run(cmdlet(tmp_path, "[Console]::WriteLine(1)"))
    assert blocked.exit_code != 0 or blocked.stderr.strip(), blocked


def test_mock_runner(tmp_path):
    plan = native(tmp_path, "1")
    scripted = RunResult(
        exit_code=3,
        stdout="o",
        stderr="",
        truncated=False,
        timed_out=False,
        duration_ms=1,
        resolved_exe=None,
    )
    mock = MockRunner([scripted])
    assert mock.run(plan) == scripted
    default = mock.run(plan)
    assert default.exit_code == 0 and default.stdout == ""
    assert mock.calls == [plan, plan]
