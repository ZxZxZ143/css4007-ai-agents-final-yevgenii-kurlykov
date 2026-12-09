import subprocess
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from deskpilot.adapters import ToolContext, ToolError, ToolOutcome, ToolRegistry
from deskpilot.adapters import device as dv
from deskpilot.adapters.conformance import check_adapter
from deskpilot.adapters.device import (
    MEDIA_KEYS,
    MockDeviceLayer,
    RadioInfo,
    Win32DeviceLayer,
    register_device_tools,
)
from deskpilot.policy import (
    ActionGate,
    ApprovalStore,
    BudgetTracker,
    PathPolicy,
    RiskClass,
    Verdict,
)
from deskpilot.settings import Settings

TOOLS = {
    "device.volume": RiskClass.MODIFY,
    "device.brightness": RiskClass.MODIFY,
    "device.media": RiskClass.MODIFY,
    "device.power_plan": RiskClass.MODIFY,
    "device.radio_on": RiskClass.MODIFY,
    "device.radio_off": RiskClass.MODIFY,
    "device.lock": RiskClass.MODIFY,
    "device.sleep": RiskClass.DANGEROUS,
    "device.shutdown": RiskClass.DANGEROUS,
    "device.cancel_shutdown": RiskClass.MODIFY,
}


class Env:
    def __init__(self, tmp: Path) -> None:
        root = tmp / "sandbox"
        root.mkdir()
        self.settings = Settings(allowed_roots=(root,))
        policy = PathPolicy([root], settings_dir=tmp / "settings")
        self.layer = MockDeviceLayer()
        self.approvals = ApprovalStore()
        self.registry = ToolRegistry()
        register_device_tools(self.registry, mock_layer=self.layer)
        self.gate = ActionGate(
            self.settings,
            tool_risks=self.registry.tool_risks(),
            paths=policy,
            budgets=BudgetTracker(self.settings.budgets),
            approvals=self.approvals,
            file_ops=self.registry.file_ops,
        )
        self.ctx = ToolContext(
            run_id="run1", settings=self.settings, path_policy=policy, mode="mock", sandbox_dir=root
        )

    def run(self, tool: str, **args: object) -> ToolOutcome:
        action = self.registry.build_action("run1", tool, args)
        return self.registry.dispatch(action, self.permit(action), self.ctx)

    def permit(self, action: Any) -> Any:
        decision = self.gate.evaluate(action)
        approval_id = None
        if decision.verdict is Verdict.NEEDS_APPROVAL:
            request = self.gate.request_approval(action, decision)
            self.approvals.resolve_text(request.approval_id, True)
            approval_id = request.approval_id
        return self.gate.authorize(action, approval_id=approval_id)

    def decision(self, tool: str, **args: object) -> Verdict:
        return self.gate.evaluate(self.registry.build_action("run1", tool, args)).verdict


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def test_registered_with_fixed_risks(env: Env) -> None:
    assert set(env.registry.names()) == set(TOOLS)
    for name, risk in TOOLS.items():
        spec = env.registry.get(name)
        assert spec is not None
        assert spec.declared_risk() is risk


def test_conformance(env: Env) -> None:
    samples: dict[str, Any] = {
        "device.volume": [{"action": "set", "level": 30}, {"action": "mute"}],
        "device.brightness": [{"action": "set", "level": 50}],
        "device.media": [{"action": "play_pause"}],
        "device.power_plan": [{"plan": "balanced"}],
        "device.radio_on": [{"radio": "wifi"}],
        "device.radio_off": [{"radio": "all"}],
        "device.lock": [{}],
        "device.sleep": [{}],
        "device.shutdown": [{"mode": "restart", "delay_s": 60}],
        "device.cancel_shutdown": [{}],
    }
    report = check_adapter(
        lambda r: register_device_tools(r, mock_layer=env.layer),
        ctx=env.ctx,
        samples=samples,
        reset=env.layer.reset,
    )
    assert report.ok, "\n".join(map(str, report.findings))


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("device.volume", {"action": "set"}),
        ("device.volume", {"action": "up", "level": 5}),
        ("device.volume", {"action": "set", "level": 101}),
        ("device.volume", {"action": "up", "step": 0}),
        ("device.volume", {"action": "up", "step": 51}),
        ("device.volume", {"action": "explode"}),
        ("device.brightness", {"action": "set", "level": 0}),
        ("device.brightness", {"action": "mute"}),
        ("device.media", {"action": "volume_up"}),
        ("device.media", {"action": "stop", "key": 5}),
        ("device.power_plan", {"plan": "SCHEME_MIN; calc"}),
        ("device.radio_on", {"radio": "nfc"}),
        ("device.shutdown", {"mode": "shutdown", "delay_s": 5}),
        ("device.shutdown", {"mode": "shutdown", "delay_s": 601}),
        ("device.shutdown", {"mode": "force"}),
        ("device.lock", {"x": 1}),
    ],
)
def test_bad_args_rejected(env: Env, tool: str, args: dict[str, object]) -> None:
    spec = env.registry.get(tool)
    assert spec is not None
    with pytest.raises(ValidationError):
        spec.args_model.model_validate(args)


def test_volume_actions_and_verify(env: Env) -> None:
    out = env.run("device.volume", action="set", level=25)
    assert out.ok and out.data == {"level": 25, "muted": False}
    assert out.verify is not None and out.verify.ok
    assert env.run("device.volume", action="up", step=50).data["level"] == 75
    assert env.run("device.volume", action="down", step=50).data["level"] == 25
    env.run("device.volume", action="set", level=95)
    assert env.run("device.volume", action="up", step=50).data["level"] == 100
    assert env.run("device.volume", action="mute").data["muted"] is True
    assert env.run("device.volume", action="toggle_mute").data["muted"] is False
    unmuted = env.run("device.volume", action="unmute")
    assert unmuted.data["muted"] is False
    assert unmuted.verify is not None and unmuted.verify.ok


def test_volume_verify_detects_drift(env: Env) -> None:
    spec = env.registry.get("device.volume")
    assert spec is not None and spec.verify is not None
    env.run("device.volume", action="set", level=30)
    env.layer.set_volume(80)  # something else changed it afterwards
    args = spec.args_model(action="set", level=30)
    result = spec.result_model(level=30, muted=False)
    assert not spec.verify(args, result, env.ctx).ok


def test_brightness_clamps_and_verifies(env: Env) -> None:
    out = env.run("device.brightness", action="set", level=40)
    assert out.data["level"] == 40 and out.verify is not None and out.verify.ok
    assert env.run("device.brightness", action="down", step=50).data["level"] == 1
    assert env.run("device.brightness", action="up", step=50).data["level"] == 51


def test_media_sends_only_table_keys(env: Env) -> None:
    for action in MEDIA_KEYS:
        assert env.run("device.media", action=action).ok
    assert [c[1] for c in env.layer.calls] == list(MEDIA_KEYS)
    assert MEDIA_KEYS == {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1, "stop": 0xB2}


def test_power_plan_and_radios(env: Env) -> None:
    out = env.run("device.power_plan", plan="power_saver")
    assert out.data["plan"] == "power_saver" and out.verify is not None and out.verify.ok
    off = env.run("device.radio_off", radio="all")
    assert {r["state"] for r in off.data["radios"]} == {"off"}
    assert off.verify is not None and off.verify.ok
    on = env.run("device.radio_on", radio="bluetooth")
    assert [r["radio"] for r in on.data["radios"]] == ["bluetooth"]
    assert on.verify is not None and on.verify.ok


def test_radio_access_denied_is_permission_error(env: Env) -> None:
    class Denied(MockDeviceLayer):
        def radios(self, radio: str, state: Any) -> list[RadioInfo]:
            return [RadioInfo(radio="wifi", state="on", access="deniedbyuser")]

    reg = ToolRegistry()
    register_device_tools(reg, mock_layer=Denied())
    action = reg.build_action("run1", "device.radio_off", {"radio": "wifi"})
    out = reg.dispatch(action, env.permit(action), env.ctx)
    assert not out.ok and out.error is not None and out.error.kind == "permission"


def test_dangerous_tools_need_approval(env: Env) -> None:
    assert env.decision("device.shutdown", mode="shutdown") is not Verdict.ALLOW
    assert env.decision("device.sleep") is not Verdict.ALLOW


def test_shutdown_and_cancel(env: Env) -> None:
    spec = env.registry.get("device.shutdown")
    assert spec is not None and spec.summary is not None
    assert "restart" in spec.summary(spec.args_model(mode="restart", delay_s=90)).lower()
    out = env.run("device.shutdown", mode="restart", delay_s=90)
    assert out.data == {"mode": "restart", "delay_s": 90}
    assert env.run("device.cancel_shutdown").ok
    again = env.run("device.cancel_shutdown")
    assert not again.ok and again.error is not None and again.error.kind == "not_found"
    assert env.run("device.lock").ok
    assert ("lock",) in env.layer.calls


# -- real layer with a faked subprocess (no real device is touched) --------------------


class FakeRun:
    def __init__(self, code: int = 0, out: str = "") -> None:
        self.calls: list[list[str]] = []
        self.code, self.out = code, out

    def __call__(self, argv: list[str], timeout: float = 0) -> tuple[int, str]:
        self.calls.append(argv)
        return self.code, self.out


def _real(monkeypatch: pytest.MonkeyPatch, code: int = 0, out: str = "") -> tuple[Any, FakeRun]:
    fake = FakeRun(code, out)
    monkeypatch.setattr(dv, "_run", fake)
    return Win32DeviceLayer(), fake


def test_real_shutdown_argv_never_forces(monkeypatch: pytest.MonkeyPatch) -> None:
    layer, fake = _real(monkeypatch)
    layer.shutdown("shutdown", 60)
    layer.shutdown("restart", 30)
    layer.cancel_shutdown()
    names = [[Path(c[0]).name.lower(), *c[1:]] for c in fake.calls]
    assert names == [
        ["shutdown.exe", "/s", "/t", "60"],
        ["shutdown.exe", "/r", "/t", "30"],
        ["shutdown.exe", "/a"],
    ]
    assert all("/f" not in c for c in fake.calls)


def test_real_power_plan_argv_and_parse(monkeypatch: pytest.MonkeyPatch) -> None:
    out = "Power Scheme GUID: 381B4222-F694-41F0-9685-FF5BB260DF2E  (Balanced)"
    layer, fake = _real(monkeypatch, out=out)
    layer.set_power_plan("power_saver")
    layer.set_power_plan("high_performance")
    assert [c[1:] for c in fake.calls] == [
        ["/setactive", "SCHEME_MAX"],
        ["/setactive", "SCHEME_MIN"],
    ]
    assert layer.power_plan() == "balanced"
    other, _ = _real(monkeypatch, out="Power Scheme GUID: 11111111-2222-3333-4444-555555555555")
    assert other.power_plan() == "other"
    broken, _ = _real(monkeypatch, code=1)
    with pytest.raises(ToolError):
        broken.power_plan()


def test_real_brightness_passes_int_as_separate_argument(monkeypatch: pytest.MonkeyPatch) -> None:
    layer, fake = _real(monkeypatch, out="73\r\n")
    assert layer.brightness() == 73
    layer.set_brightness(55)
    argv = fake.calls[-1]
    assert argv[-1] == "55"
    assert argv[-2] == "& {" + dv._BRIGHTNESS_SET + "}"
    unsupported, _ = _real(monkeypatch, out="")
    with pytest.raises(ToolError) as exc:
        unsupported.brightness()
    assert exc.value.kind == "unsupported"


def test_real_radios_parse_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    layer, fake = _real(monkeypatch, out="WiFi:Off:Allowed\r\nBluetooth:Off:Allowed\r\n")
    got = layer.radios("all", "Off")
    assert [(r.radio, r.state, r.access) for r in got] == [
        ("wifi", "off", "allowed"),
        ("bluetooth", "off", "allowed"),
    ]
    assert fake.calls[-1][-2:] == ["all", "Off"]
    layer.radios("wifi", "On")
    assert fake.calls[-1][-2:] == ["WiFi", "On"]
    denied, _ = _real(monkeypatch, out="DENIED:DeniedByUser")
    with pytest.raises(ToolError) as exc:
        denied.radios("wifi", "Off")
    assert exc.value.kind == "permission"
    none, _ = _real(monkeypatch, out="garbage; calc.exe")
    with pytest.raises(ToolError) as exc2:
        none.radios("wifi", "Read")
    assert exc2.value.kind == "not_found"


def test_run_uses_no_shell_and_maps_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_run(argv: list[str], **kw: Any) -> Any:
        seen.update(kw)
        raise subprocess.TimeoutExpired(argv, kw["timeout"])

    monkeypatch.setattr(dv.subprocess, "run", fake_run)
    with pytest.raises(ToolError) as exc:
        dv._run(["x.exe"])
    assert exc.value.kind == "timeout"
    assert seen["shell"] is False and seen["timeout"] > 0


@pytest.mark.parametrize("bad", ["55; calc", "a b", "", "x\n", "$(calc)", "-1"])
def test_powershell_rejects_unsafe_arguments(monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    fake = FakeRun()
    monkeypatch.setattr(dv, "_run", fake)
    with pytest.raises(ToolError) as exc:
        dv._powershell("param($a)", bad)
    assert exc.value.kind == "internal"
    assert fake.calls == []
