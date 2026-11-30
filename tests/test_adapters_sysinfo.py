from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psutil
import pytest

from deskpilot.adapters import ToolContext, ToolOutcome, ToolRegistry
from deskpilot.adapters import sysinfo as si
from deskpilot.adapters.conformance import check_adapter
from deskpilot.adapters.sysinfo import PsutilProvider, register_sysinfo_tools
from deskpilot.policy import (
    ActionGate,
    ApprovalStore,
    BudgetTracker,
    PathPolicy,
    RiskClass,
    Verdict,
)
from deskpilot.settings import Settings

TOOLS = {"system.processes", "system.disk", "system.network", "system.battery"}


class Env:
    def __init__(self, tmp: Path) -> None:
        root = tmp / "sandbox"
        root.mkdir()
        self.settings = Settings(allowed_roots=(root,))
        policy = PathPolicy([root], settings_dir=tmp / "settings")
        self.registry = ToolRegistry()
        register_sysinfo_tools(self.registry)
        self.gate = ActionGate(
            self.settings,
            tool_risks=self.registry.tool_risks(),
            paths=policy,
            budgets=BudgetTracker(self.settings.budgets),
            approvals=ApprovalStore(),
            file_ops=self.registry.file_ops,
        )
        self.ctx = ToolContext(
            run_id="run1", settings=self.settings, path_policy=policy, mode="mock", sandbox_dir=root
        )

    def run(self, tool: str, **args: object) -> ToolOutcome:
        action = self.registry.build_action("run1", tool, args)
        assert self.gate.evaluate(action).verdict is Verdict.ALLOW
        return self.registry.dispatch(action, self.gate.authorize(action), self.ctx)


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def test_four_read_tools_registered(env: Env) -> None:
    assert set(env.registry.names()) == TOOLS
    for name in TOOLS:
        spec = env.registry.get(name)
        assert spec is not None
        assert spec.risk is RiskClass.READ
        assert spec.description


def test_processes_top_n_sorted_and_untrusted(env: Env) -> None:
    out = env.run("system.processes", limit=3, sort_by="memory")
    assert out.ok and out.untrusted and out.verify is not None and out.verify.ok
    procs = out.data["processes"]
    assert [p["memory_mb"] for p in procs] == [600.0, 590.0, 580.0]
    assert set(procs[0]) == {"pid", "name", "memory_mb", "cpu_percent"}
    assert out.data["truncated"] is True


def test_processes_sort_by_cpu(env: Env) -> None:
    procs = env.run("system.processes", limit=2, sort_by="cpu").data["processes"]
    assert procs[0]["cpu_percent"] >= procs[1]["cpu_percent"]


@pytest.mark.parametrize("bad", [{"limit": 0}, {"limit": 51}, {"sort_by": "name"}, {"x": 1}])
def test_processes_args_are_strict(env: Env, bad: dict[str, Any]) -> None:
    with pytest.raises(Exception):  # noqa: B017 - invalid args rejected before the gate
        env.registry.build_action("run1", "system.processes", bad)


def test_no_arg_tools_reject_extra_args(env: Env) -> None:
    for name in ("system.disk", "system.network", "system.battery"):
        with pytest.raises(Exception):  # noqa: B017
            env.registry.build_action("run1", name, {"path": "C:\\"})


def test_disk_network_battery_mock(env: Env) -> None:
    disk = env.run("system.disk").data["disks"][0]
    assert disk["total_gb"] == disk["used_gb"] + disk["free_gb"]
    net = env.run("system.network")
    assert net.untrusted and {"name", "is_up", "bytes_sent", "bytes_recv"} == set(
        net.data["interfaces"][0]
    )
    bat = env.run("system.battery").data
    assert bat["has_battery"] and bat["percent"] == 80.0 and bat["secs_left"] == 7200


def test_no_pii_fields_in_any_output(env: Env) -> None:
    text = " ".join(
        str(env.run(t).data) for t in ("system.processes", "system.disk", "system.network")
    ).lower()
    for word in ("cmdline", "username", "environ", "mac", "ip"):
        assert f"'{word}" not in text


def test_long_process_name_is_truncated() -> None:
    class Long(si.MockProvider):
        def processes(self, sort_by: si.SortBy) -> list[si.ProcessInfo]:
            return [si.ProcessInfo(pid=1, name="x" * 5000, memory_mb=1, cpu_percent=0)]

    result = si._processes(Long())(si.ProcessesArgs(), None)  # type: ignore[arg-type]
    assert len(result.processes[0].name) == si.MAX_NAME_CHARS


class _FakeProc:
    def __init__(self, info: dict[str, Any] | Exception, cpu: float = 1.0) -> None:
        self._info, self._cpu = info, cpu

    @property
    def info(self) -> dict[str, Any]:
        if isinstance(self._info, Exception):
            raise self._info
        return self._info

    def cpu_percent(self, interval: float | None = None) -> float:
        return self._cpu


def test_psutil_per_process_errors_are_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    good = {"pid": 1, "name": "ok.exe", "memory_info": SimpleNamespace(rss=2 * 1024**2)}
    procs = [
        _FakeProc(psutil.AccessDenied(1)),
        _FakeProc(psutil.NoSuchProcess(2)),
        _FakeProc({"pid": 3, "name": None, "memory_info": None}),
        _FakeProc(good),
    ]
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: iter(procs))
    monkeypatch.setattr(si.time, "sleep", lambda _s: None)
    for sort_by in ("memory", "cpu"):
        found = PsutilProvider().processes(sort_by)  # type: ignore[arg-type]
        assert [p.pid for p in found] == [1]
        assert found[0].memory_mb == 2.0


def test_psutil_battery_variants(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(psutil, "sensors_battery", lambda: None)
    assert PsutilProvider().battery() == si.BatteryResult(has_battery=False)
    unlimited = SimpleNamespace(
        percent=100.0, secsleft=psutil.POWER_TIME_UNLIMITED, power_plugged=True
    )
    monkeypatch.setattr(psutil, "sensors_battery", lambda: unlimited)
    assert PsutilProvider().battery().secs_left is None


def test_psutil_disk_skips_failing_and_cdrom(monkeypatch: pytest.MonkeyPatch) -> None:
    parts = [
        SimpleNamespace(mountpoint="D:\\", opts="cdrom", fstype=""),
        SimpleNamespace(mountpoint="E:\\", opts="rw,fixed", fstype="NTFS"),
        SimpleNamespace(mountpoint="C:\\", opts="rw,fixed", fstype="NTFS"),
    ]

    def usage(mount: str) -> SimpleNamespace:
        if mount == "E:\\":
            raise PermissionError
        return SimpleNamespace(total=2 * 1024**3, used=1024**3, free=1024**3)

    monkeypatch.setattr(psutil, "disk_partitions", lambda all=False: parts)
    monkeypatch.setattr(psutil, "disk_usage", usage)
    disks = PsutilProvider().disks()
    assert [(d.drive, d.total_gb) for d in disks] == [("C:\\", 2.0)]


def test_real_provider_smoke_types_only() -> None:
    provider = PsutilProvider()
    assert all(isinstance(p.pid, int) for p in provider.processes("memory")[:5])
    assert all(isinstance(d.total_gb, float) for d in provider.disks())
    assert all(isinstance(i.is_up, bool) for i in provider.interfaces())
    assert isinstance(provider.battery().has_battery, bool)


def test_conformance(env: Env) -> None:
    samples = {
        "system.processes": [{"limit": 5, "sort_by": "memory"}, {"limit": 50, "sort_by": "cpu"}],
        "system.disk": [{}],
        "system.network": [{}],
        "system.battery": [{}],
    }
    report = check_adapter(register_sysinfo_tools, ctx=env.ctx, samples=samples)
    assert report.ok, "\n".join(map(str, report.findings))
