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
    assert env["PATH"] == os.path.realpath(good)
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
    assert wait_dead(pid)


def wait_dead(pid: int, deadline_s: float = 10.0) -> bool:
    end = time.monotonic() + deadline_s
    while time.monotonic() < end:
        if not psutil.pid_exists(pid):
            return True
        time.sleep(0.05)
    return False


@win
def test_detached_grandchild_holding_pipe_does_not_hang(tmp_path):
    code = (
        "import subprocess,sys;"
        "c=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'],"
        "creationflags=0x00000208);"
        "print('hi',c.pid,flush=True)"
    )
    start = time.monotonic()
    res = RealRunner().run(native(tmp_path, code, timeout=30))
    assert time.monotonic() - start < 15
    assert res.stdout.startswith("hi") and res.exit_code == 0
    assert wait_dead(int(res.stdout.split()[1]))


def test_stderr_heavy_writer_no_deadlock(tmp_path):
    code = "import sys;sys.stderr.write('e'*3000000);sys.stdout.write('ok')"
    res = RealRunner().run(native(tmp_path, code))
    assert res.exit_code == 0 and res.stdout == "ok" and res.truncated
    assert res.stderr.startswith("e")


@win
@pytest.mark.parametrize("name", ["a.bat", "a.cmd", "a.ps1", "a.txt"])
def test_script_suffix_refused(tmp_path, name):
    script = tmp_path / name
    script.write_text("@echo hi", encoding="utf-8")
    plan = ExecPlan(kind="native", text="x", argv=(str(script),), cwd=tmp_path, timeout_s=5)
    res = RealRunner().run(plan)
    assert res.exit_code is None and "refused" in res.stderr


def test_unc_and_directory_refused(tmp_path):
    for exe in ("\\\\host\\share\\a.exe", "//host/share/a.exe", str(tmp_path)):
        plan = ExecPlan(kind="native", text="x", argv=(exe,), cwd=tmp_path, timeout_s=5)
        assert RealRunner().run(plan).exit_code is None


def test_missing_systemroot_refused(tmp_path, monkeypatch):
    for key in [k for k in os.environ if k.lower() == "systemroot"]:
        monkeypatch.delenv(key)
    res = RealRunner().run(native(tmp_path, "print(1)"))
    assert res.exit_code is None and "SystemRoot" in res.stderr


def test_build_env_drops_relative_and_unc_entries(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "rel").mkdir()
    ok = tmp_path / "ok"
    ok.mkdir()
    path = os.pathsep.join(["rel", "\\\\host\\share", str(ok)])
    assert build_env({"PATH": path})["PATH"] == os.path.realpath(ok)


def test_sanitize_bidi_zero_width_osc():
    dirty = "a‮b⁦c​d﻿e f\x1b]0;title\x07g\x1b]8;;http://x\x1b\\h"
    assert sanitize(dirty) == "abcdef" + "gh"


@win
@ps
def test_cmdlet_stdout_starting_with_clixml_preserved(tmp_path):
    res = RealRunner().run(cmdlet(tmp_path, "Write-Output '#< CLIXML hidden'"))
    assert res.stdout.strip() == "#< CLIXML hidden"


def test_clixml_surrogates_and_garbage_never_raise():
    text = '#< CLIXML\n<Objs><S S="Error">a_xD800_b_x000D__x000A_</S></Objs>'
    out = r.clixml_to_text(text)
    assert "\ud800" not in out and out.startswith("a�b")
    assert sanitize("x\ud800y") == "xy"
    for bad in ('#< CLIXML\n<Objs><S S="Error">trunc', "#< CLIXML", '#< CLIXML <S S="Error">_xZZ_'):
        assert isinstance(r.clixml_to_text(bad), str)
    r.decode_output(b"\xff#< CLIXML", "cmdlet", is_stderr=True)


def test_decode_clixml_only_on_stderr():
    raw = b'#< CLIXML\n<Objs><S S="Error">boom</S></Objs>'
    assert r.decode_output(raw, "cmdlet") == raw.decode()
    assert r.decode_output(raw, "cmdlet", is_stderr=True) == "boom"


@win
@ps
def test_cmdlet_error_stream_is_plain_text(tmp_path):
    res = RealRunner().run(cmdlet(tmp_path, f"Get-Item '{tmp_path / 'missing'}'"))
    assert res.exit_code != 0
    assert "CLIXML" not in res.stderr and "missing" in res.stderr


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
