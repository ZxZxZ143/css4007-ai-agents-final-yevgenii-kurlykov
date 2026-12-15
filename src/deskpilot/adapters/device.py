"""Device control: volume, brightness, media keys, power plan, radios, lock/sleep/shutdown.

Everything goes through the `DeviceLayer` protocol: `Win32DeviceLayer` for real mode and
`MockDeviceLayer` (in memory) for mock mode. Subprocesses use fixed argv without a shell: the
PowerShell scripts are constants and receive only validated integers or enum words as separate
arguments. Keys are only ever sent from fixed tables (`MEDIA_KEYS` here, chords in window.py).
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from typing import Any, Final, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from deskpilot.adapters.apps import _GUID, _windows_dir
from deskpilot.adapters.base import Lang, ToolContext, ToolError, ToolSpec, VerifyResult, tr
from deskpilot.adapters.registry import ToolRegistry
from deskpilot.policy.types import RiskClass

_TIMEOUT_S: Final = 20.0
_MAX_OUTPUT_CHARS: Final = 2000
_VERIFY_ATTEMPTS: Final = 6
_VERIFY_PAUSE_S: Final = 0.3
_CREATE_NO_WINDOW: Final = 0x08000000

VolumeAction = Literal["mute", "unmute", "toggle_mute", "set", "up", "down"]
LevelAction = Literal["set", "up", "down"]
MediaAction = Literal["play_pause", "next", "previous", "stop"]
PlanName = Literal["balanced", "power_saver", "high_performance"]
RadioName = Literal["wifi", "bluetooth", "all"]
ShutdownMode = Literal["shutdown", "restart"]
RadioState = Literal["On", "Off", "Read"]

# Fixed virtual-key table; nothing else can be sent by the media tool.
MEDIA_KEYS: Final[dict[str, int]] = {
    "play_pause": 0xB3,
    "next": 0xB0,
    "previous": 0xB1,
    "stop": 0xB2,
}

_PLAN_ALIASES: Final[dict[str, str]] = {
    "balanced": "SCHEME_BALANCED",
    "power_saver": "SCHEME_MAX",  # maximum power saving
    "high_performance": "SCHEME_MIN",  # minimum power saving
}
_PLAN_GUIDS: Final[dict[str, str]] = {
    "381b4222-f694-41f0-9685-ff5bb260df2e": "balanced",
    "a1841308-3541-4fab-bc81-f71556f20b4a": "power_saver",
    "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c": "high_performance",
}
_GUID_RE: Final = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")

_BRIGHTNESS_READ: Final = (
    "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness"
    " | Select-Object -First 1).CurrentBrightness"
)
_BRIGHTNESS_SET: Final = (
    "param([int]$Level)\n"
    "Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods"
    " | ForEach-Object { Invoke-CimMethod -InputObject $_ -MethodName WmiSetBrightness"
    " -Arguments @{Timeout=[uint32]1;Brightness=[byte]$Level} | Out-Null }"
)
# Windows.Devices.Radios from Windows PowerShell 5.1. Prints one `Kind:State:Access` line per
# radio of the requested kind. State is On, Off or Read (no change).
_RADIO_SCRIPT: Final = """param([string]$Kind,[string]$State)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) { $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(-1) | Out-Null; $t.Result }
[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
[Windows.Devices.Radios.RadioAccessStatus,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
[Windows.Devices.Radios.RadioState,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
$access = Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])
if ($access -ne 'Allowed') { Write-Output ('DENIED:' + $access); exit 0 }
$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
foreach ($r in $radios) {
  if ($Kind -ne 'all' -and $r.Kind.ToString() -ne $Kind) { continue }
  $status = 'Allowed'
  if ($State -ne 'Read') { $status = (Await ($r.SetStateAsync([Windows.Devices.Radios.RadioState]$State)) ([Windows.Devices.Radios.RadioAccessStatus])).ToString() }
  Write-Output ($r.Kind.ToString() + ':' + $r.State.ToString() + ':' + $status)
}"""  # noqa: E501 (one constant script, kept verbatim)
_SAFE_ARG: Final = re.compile(r"[A-Za-z0-9_]+")
_RADIO_LINE: Final = re.compile(r"^([A-Za-z]{2,20}):([A-Za-z]{2,20}):([A-Za-z]{2,20})$")
_RADIO_KIND: Final = {"wifi": "WiFi", "bluetooth": "Bluetooth", "all": "all"}


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EmptyArgs(_Args):
    pass


class VolumeArgs(_Args):
    action: VolumeAction
    level: int | None = Field(default=None, ge=0, le=100)
    step: int = Field(default=10, ge=1, le=50)

    @model_validator(mode="after")
    def _level_matches_action(self) -> VolumeArgs:
        if (self.action == "set") != (self.level is not None):
            raise ValueError("level is required for set and not allowed for other actions")
        return self


class BrightnessArgs(_Args):
    action: LevelAction
    level: int | None = Field(default=None, ge=1, le=100)
    step: int = Field(default=10, ge=1, le=50)

    @model_validator(mode="after")
    def _level_matches_action(self) -> BrightnessArgs:
        if (self.action == "set") != (self.level is not None):
            raise ValueError("level is required for set and not allowed for other actions")
        return self


class MediaArgs(_Args):
    action: MediaAction


class PowerPlanArgs(_Args):
    plan: PlanName


class RadioArgs(_Args):
    radio: RadioName


class ShutdownArgs(_Args):
    mode: ShutdownMode
    delay_s: int = Field(default=60, ge=30, le=600)


class VolumeResult(BaseModel):
    level: int
    muted: bool


class BrightnessResult(BaseModel):
    level: int


class MediaResult(BaseModel):
    action: str


class PowerPlanResult(BaseModel):
    plan: Literal["balanced", "power_saver", "high_performance", "other"]


class RadioInfo(BaseModel):
    radio: str
    state: str
    access: str


class RadioResult(BaseModel):
    radios: list[RadioInfo] = Field(max_length=8)


class DoneResult(BaseModel):
    done: bool = True


class ShutdownResult(BaseModel):
    mode: str
    delay_s: int


class DeviceLayer(Protocol):
    def volume(self) -> tuple[int, bool]: ...
    def set_volume(self, level: int) -> None: ...
    def set_muted(self, muted: bool) -> None: ...
    def brightness(self) -> int: ...
    def set_brightness(self, level: int) -> None: ...
    def power_plan(self) -> str: ...
    def set_power_plan(self, plan: str) -> None: ...
    def radios(self, radio: str, state: RadioState) -> list[RadioInfo]: ...
    def media_key(self, action: str) -> None: ...
    def lock(self) -> None: ...
    def sleep(self) -> None: ...
    def shutdown(self, mode: str, delay_s: int) -> None: ...
    def cancel_shutdown(self) -> None: ...
    def pause(self, seconds: float) -> None: ...


# -- real layer ------------------------------------------------------------------


def _system32(*parts: str) -> str:
    return os.path.join(_windows_dir(), "System32", *parts)


def _run(argv: list[str], timeout: float = _TIMEOUT_S) -> tuple[int, str]:
    """Run a fixed argv without a shell: bounded time and bounded output."""
    try:
        proc = subprocess.run(  # noqa: S603
            argv,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            shell=False,
            creationflags=_CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
    except subprocess.TimeoutExpired as exc:
        raise ToolError("timeout", "the system command timed out") from exc
    except OSError as exc:
        raise ToolError("unsupported", "the system command is not available") from exc
    return proc.returncode, proc.stdout[:_MAX_OUTPUT_CHARS]


def _powershell(script: str, *args: str) -> tuple[int, str]:
    """Run a constant script block; `args` are validated ints or enum words only."""
    if not all(_SAFE_ARG.fullmatch(a) for a in args):
        raise ToolError("internal", "unsafe argument for a system command")
    exe = _system32("WindowsPowerShell", "v1.0", "powershell.exe")
    base = [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command"]
    return _run([*base, "& {" + script + "}", *args])


def _vcall(ptr: int, index: int, argtypes: tuple[Any, ...], *args: Any) -> None:
    """Call COM vtable slot `index` of the interface at `ptr`; a failed HRESULT raises."""
    table = ctypes.cast(ctypes.c_void_p(ptr), ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(table.contents[index])
    if fn(ptr, *args) < 0:
        raise OSError("COM call failed")


@contextlib.contextmanager
def _endpoint_volume() -> Iterator[int]:
    """The default render endpoint's IAudioEndpointVolume; every interface is released."""
    ole32 = ctypes.WinDLL("ole32")
    initialised = ole32.CoInitializeEx(None, 0) in (0, 1)  # S_OK or S_FALSE
    held: list[int] = []
    ptr_t = ctypes.POINTER(ctypes.c_void_p)
    guid_t = ctypes.POINTER(_GUID)
    ole32.CoCreateInstance.argtypes = [guid_t, ctypes.c_void_p, ctypes.c_ulong, guid_t, ptr_t]
    try:
        enum, dev, vol = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        clsid = _GUID.parse("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
        iid = _GUID.parse("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        hr = ole32.CoCreateInstance(
            ctypes.byref(clsid), None, 23, ctypes.byref(iid), ctypes.byref(enum)
        )
        if hr < 0 or not enum.value:
            raise OSError("no audio enumerator")
        held.append(enum.value)
        _vcall(enum.value, 4, (ctypes.c_int, ctypes.c_int, ptr_t), 0, 1, ctypes.byref(dev))
        held.append(dev.value or 0)
        vid = _GUID.parse("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        _vcall(
            dev.value or 0,
            3,
            (guid_t, ctypes.c_ulong, ctypes.c_void_p, ptr_t),
            ctypes.byref(vid),
            23,
            None,
            ctypes.byref(vol),
        )
        held.append(vol.value or 0)
        endpoint = vol.value or 0
        yield endpoint
    except OSError as exc:
        raise ToolError("unsupported", "no audio output device is available") from exc
    finally:
        _release(held)
        if initialised:
            ole32.CoUninitialize()


def _release(held: list[int]) -> None:
    for ptr in reversed(held):
        if ptr:
            with contextlib.suppress(OSError):
                _vcall(ptr, 2, ())  # IUnknown::Release


class Win32DeviceLayer:
    """Real device access. Only usable on Windows."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise ToolError("unsupported", "real device control needs Windows")

    def volume(self) -> tuple[int, bool]:
        with _endpoint_volume() as vol:
            level, muted = ctypes.c_float(), ctypes.c_int()
            try:
                _vcall(vol, 9, (ctypes.POINTER(ctypes.c_float),), ctypes.byref(level))
                _vcall(vol, 15, (ctypes.POINTER(ctypes.c_int),), ctypes.byref(muted))
            except OSError as exc:
                raise ToolError("transient", "the volume could not be read") from exc
        return round(level.value * 100), bool(muted.value)

    def set_volume(self, level: int) -> None:
        with _endpoint_volume() as vol:
            try:
                _vcall(vol, 7, (ctypes.c_float, ctypes.c_void_p), ctypes.c_float(level / 100), None)
            except OSError as exc:
                raise ToolError("transient", "the volume could not be changed") from exc

    def set_muted(self, muted: bool) -> None:
        with _endpoint_volume() as vol:
            try:
                _vcall(vol, 14, (ctypes.c_int, ctypes.c_void_p), int(muted), None)
            except OSError as exc:
                raise ToolError("transient", "the mute state could not be changed") from exc

    def brightness(self) -> int:
        code, out = _powershell(_BRIGHTNESS_READ)
        text = out.strip()
        if code != 0 or not text.isdigit():
            raise ToolError("unsupported", "brightness control is not available on this display")
        return min(100, int(text))

    def set_brightness(self, level: int) -> None:
        code, _ = _powershell(_BRIGHTNESS_SET, str(int(level)))
        if code != 0:
            raise ToolError("unsupported", "brightness control is not available on this display")

    def power_plan(self) -> str:
        code, out = _run([_system32("powercfg.exe"), "/getactivescheme"])
        found = _GUID_RE.search(out)
        if code != 0 or not found:
            raise ToolError("unsupported", "the active power plan could not be read")
        return _PLAN_GUIDS.get(found.group(0).lower(), "other")

    def set_power_plan(self, plan: str) -> None:
        code, _ = _run([_system32("powercfg.exe"), "/setactive", _PLAN_ALIASES[plan]])
        if code != 0:
            raise ToolError("unsupported", "this power plan is not available on this device")

    def radios(self, radio: str, state: RadioState) -> list[RadioInfo]:
        code, out = _powershell(_RADIO_SCRIPT, _RADIO_KIND[radio], state)
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        if lines and lines[0].startswith("DENIED:"):
            raise ToolError("permission", "Windows denied access to radio control")
        found = [m for ln in lines if (m := _RADIO_LINE.match(ln))]
        if code != 0 or not found:
            raise ToolError("not_found", "no matching radio was found")
        return [
            RadioInfo(radio=m[1].lower(), state=m[2].lower(), access=m[3].lower()) for m in found
        ]

    def media_key(self, action: str) -> None:
        from deskpilot.adapters.window import Win32KeySender

        Win32KeySender().send((MEDIA_KEYS[action],))

    def lock(self) -> None:
        if not ctypes.WinDLL("user32").LockWorkStation():
            raise ToolError("transient", "the workstation could not be locked")

    def sleep(self) -> None:
        if not ctypes.WinDLL("powrprof").SetSuspendState(0, 0, 0):
            raise ToolError("transient", "the computer could not be put to sleep")

    def shutdown(self, mode: str, delay_s: int) -> None:
        flag = "/s" if mode == "shutdown" else "/r"  # never /f: apps get to save their work
        code, _ = _run([_system32("shutdown.exe"), flag, "/t", str(int(delay_s))])
        if code != 0:
            raise ToolError("internal", "shutdown could not be scheduled")

    def cancel_shutdown(self) -> None:
        code, _ = _run([_system32("shutdown.exe"), "/a"])
        if code != 0:
            raise ToolError("not_found", "no shutdown is pending")

    def pause(self, seconds: float) -> None:
        time.sleep(seconds)


# -- mock layer --------------------------------------------------------------------


class MockDeviceLayer:
    """In-memory device. `calls` records every state-changing call for tests."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self._level, self._muted = 40, False
        self._brightness = 70
        self._plan = "balanced"
        self._radio_on = {"wifi": True, "bluetooth": True}
        self.pending_shutdown = True

    def volume(self) -> tuple[int, bool]:
        return self._level, self._muted

    def set_volume(self, level: int) -> None:
        self.calls.append(("set_volume", level))
        self._level = level

    def set_muted(self, muted: bool) -> None:
        self.calls.append(("set_muted", muted))
        self._muted = muted

    def brightness(self) -> int:
        return self._brightness

    def set_brightness(self, level: int) -> None:
        self.calls.append(("set_brightness", level))
        self._brightness = level

    def power_plan(self) -> str:
        return self._plan

    def set_power_plan(self, plan: str) -> None:
        self.calls.append(("set_power_plan", plan))
        self._plan = plan

    def radios(self, radio: str, state: RadioState) -> list[RadioInfo]:
        names = list(self._radio_on) if radio == "all" else [radio]
        if state != "Read":
            self.calls.append(("radios", radio, state))
            for n in names:
                self._radio_on[n] = state == "On"
        return [
            RadioInfo(radio=n, state="on" if self._radio_on[n] else "off", access="allowed")
            for n in names
        ]

    def media_key(self, action: str) -> None:
        self.calls.append(("media_key", action))

    def lock(self) -> None:
        self.calls.append(("lock",))

    def sleep(self) -> None:
        self.calls.append(("sleep",))

    def shutdown(self, mode: str, delay_s: int) -> None:
        self.calls.append(("shutdown", mode, delay_s))
        self.pending_shutdown = True

    def cancel_shutdown(self) -> None:
        self.calls.append(("cancel_shutdown",))
        if not self.pending_shutdown:
            raise ToolError("not_found", "no shutdown is pending")
        self.pending_shutdown = False

    def pause(self, seconds: float) -> None:
        pass


# -- tools ---------------------------------------------------------------------------


def _clamp(value: int, low: int) -> int:
    return max(low, min(100, value))


class DeviceTools:
    """The device tools bound to a mock and a real layer."""

    def __init__(self, mock: DeviceLayer, real: DeviceLayer | None) -> None:
        self._mock = mock
        self._real = real

    def layer(self, ctx: ToolContext) -> DeviceLayer:
        if ctx.mode == "mock":
            return self._mock
        return self._real if self._real is not None else Win32DeviceLayer()

    @staticmethod
    def _settle(layer: DeviceLayer, done: Callable[[], bool]) -> bool:
        for _ in range(_VERIFY_ATTEMPTS):
            if done():
                return True
            layer.pause(_VERIFY_PAUSE_S)
        return done()

    def volume(self, args: VolumeArgs, ctx: ToolContext) -> VolumeResult:
        layer = self.layer(ctx)
        level, muted = layer.volume()
        if args.action in ("mute", "unmute", "toggle_mute"):
            layer.set_muted({"mute": True, "unmute": False}.get(args.action, not muted))
        else:
            target = {"set": args.level or 0, "up": level + args.step, "down": level - args.step}
            layer.set_volume(_clamp(target[args.action], 0))
        now, muted = layer.volume()
        return VolumeResult(level=now, muted=muted)

    def verify_volume(
        self, args: VolumeArgs, result: VolumeResult, ctx: ToolContext
    ) -> VerifyResult:
        layer = self.layer(ctx)
        ok = self._settle(layer, lambda: layer.volume() == (result.level, result.muted))
        if ok and args.action == "set":
            ok = abs(result.level - (args.level or 0)) <= 1
        if ok and args.action in ("mute", "unmute"):
            ok = result.muted == (args.action == "mute")
        return VerifyResult(ok=ok, detail="volume read back" if ok else "volume did not match")

    def brightness(self, args: BrightnessArgs, ctx: ToolContext) -> BrightnessResult:
        layer = self.layer(ctx)
        current = layer.brightness()
        target = {"set": args.level or 1, "up": current + args.step, "down": current - args.step}
        layer.set_brightness(_clamp(target[args.action], 1))
        return BrightnessResult(level=layer.brightness())

    def verify_brightness(
        self, args: BrightnessArgs, result: BrightnessResult, ctx: ToolContext
    ) -> VerifyResult:
        layer = self.layer(ctx)
        ok = self._settle(layer, lambda: abs(layer.brightness() - result.level) <= 1)
        if ok and args.action == "set":
            ok = abs(result.level - (args.level or 0)) <= 2
        return VerifyResult(ok=ok, detail="brightness read back" if ok else "brightness mismatch")

    def media(self, args: MediaArgs, ctx: ToolContext) -> MediaResult:
        self.layer(ctx).media_key(args.action)
        return MediaResult(action=args.action)

    def power_plan(self, args: PowerPlanArgs, ctx: ToolContext) -> PowerPlanResult:
        layer = self.layer(ctx)
        layer.set_power_plan(args.plan)
        return PowerPlanResult.model_validate({"plan": layer.power_plan()})

    def verify_power_plan(
        self, args: PowerPlanArgs, _result: PowerPlanResult, ctx: ToolContext
    ) -> VerifyResult:
        ok = self.layer(ctx).power_plan() == args.plan
        return VerifyResult(ok=ok, detail="power plan is active" if ok else "power plan differs")

    def radio(self, args: RadioArgs, state: RadioState, ctx: ToolContext) -> RadioResult:
        found = self.layer(ctx).radios(args.radio, state)
        if not any(r.access == "allowed" for r in found):
            raise ToolError("permission", "Windows denied access to radio control")
        return RadioResult(radios=found)

    def verify_radio(self, args: RadioArgs, want: str, ctx: ToolContext) -> VerifyResult:
        layer = self.layer(ctx)

        def done() -> bool:
            now = layer.radios(args.radio, "Read")
            return bool(now) and all(r.state == want for r in now)

        ok = self._settle(layer, done)
        return VerifyResult(ok=ok, detail=f"radios are {want}" if ok else "a radio did not change")

    def lock(self, _args: EmptyArgs, ctx: ToolContext) -> DoneResult:
        self.layer(ctx).lock()
        return DoneResult()

    def sleep(self, _args: EmptyArgs, ctx: ToolContext) -> DoneResult:
        self.layer(ctx).sleep()
        return DoneResult()

    def shutdown(self, args: ShutdownArgs, ctx: ToolContext) -> ShutdownResult:
        self.layer(ctx).shutdown(args.mode, args.delay_s)
        return ShutdownResult(mode=args.mode, delay_s=args.delay_s)

    def cancel_shutdown(self, _args: EmptyArgs, ctx: ToolContext) -> DoneResult:
        self.layer(ctx).cancel_shutdown()
        return DoneResult()


def _safe(
    check: Callable[[Any, Any, ToolContext], VerifyResult],
) -> Callable[[Any, Any, ToolContext], VerifyResult]:
    """Verifiers never raise: an exception is a failed verification."""

    def wrapped(args: Any, result: Any, ctx: ToolContext) -> VerifyResult:
        try:
            return check(args, result, ctx)
        except Exception:
            return VerifyResult(ok=False, detail="verifier error")

    return wrapped


_VOLUME: Final = {
    "mute": ("Mute the sound", "Выключить звук"),
    "unmute": ("Unmute the sound", "Включить звук"),
    "toggle_mute": ("Toggle the mute of the sound", "Переключить режим без звука"),
}
_MEDIA: Final = {
    "play_pause": ("Press the media key play/pause", "Нажать медиаклавишу «пауза/воспроизведение»"),
    "next": ("Press the media key next track", "Нажать медиаклавишу «следующий трек»"),
    "previous": ("Press the media key previous track", "Нажать медиаклавишу «предыдущий трек»"),
    "stop": ("Press the media key stop", "Нажать медиаклавишу «стоп»"),
}
_PLANS: Final = {
    "balanced": ("balanced", "сбалансированная"),
    "power_saver": ("power saver", "экономия энергии"),
    "high_performance": ("high performance", "высокая производительность"),
}
_RADIOS: Final = {
    "wifi": ("wifi", "Wi-Fi"),
    "bluetooth": ("bluetooth", "Bluetooth"),
    "all": ("all radios (wifi and bluetooth)", "все радиомодули (Wi-Fi и Bluetooth)"),
}


def _level_summary(args: Any, what: tuple[str, str], lang: Lang) -> str:
    en, ru = what
    if args.action == "set":
        return tr(lang, f"Set the {en} to {args.level}%", f"Установить {ru} на {args.level}%")
    sign = "+" if args.action == "up" else "-"
    return tr(
        lang,
        f"Change the {en} by {sign}{args.step}%",
        f"Изменить {ru} на {sign}{args.step}%",
    )


def _volume_summary(args: VolumeArgs, lang: Lang = "en") -> str:
    if args.action in _VOLUME:
        return tr(lang, *_VOLUME[args.action])
    return _level_summary(args, ("volume", "громкость"), lang)


def _brightness_summary(args: BrightnessArgs, lang: Lang = "en") -> str:
    return _level_summary(args, ("screen brightness", "яркость экрана"), lang)


def _media_summary(args: MediaArgs, lang: Lang = "en") -> str:
    return tr(lang, *_MEDIA[args.action])


def _power_plan_summary(args: PowerPlanArgs, lang: Lang = "en") -> str:
    en, ru = _PLANS[args.plan]
    return tr(lang, f"Switch the power plan to {en}", f"Переключить схему питания: {ru}")


def _radio_summary(state: str) -> Callable[[RadioArgs, Lang], str]:
    def summary(args: RadioArgs, lang: Lang = "en") -> str:
        en, ru = _RADIOS[args.radio]
        on = state == "on"
        return tr(
            lang,
            f"Turn {en} {'on' if on else 'off'}",
            f"{'Включить' if on else 'Выключить'} {ru}",
        )

    return summary


def _lock_summary(_args: EmptyArgs, lang: Lang = "en") -> str:
    return tr(lang, "Lock the computer", "Заблокировать компьютер")


def _sleep_summary(_args: EmptyArgs, lang: Lang = "en") -> str:
    return tr(lang, "Put the computer to sleep", "Перевести компьютер в спящий режим")


def _shutdown_summary(args: ShutdownArgs, lang: Lang = "en") -> str:
    mode = {"shutdown": ("Shut down", "Выключить"), "restart": ("Restart", "Перезагрузить")}
    en, ru = mode[args.mode]
    return tr(
        lang,
        f"{en} the computer in {args.delay_s} seconds",
        f"{ru} компьютер через {args.delay_s} сек.",
    )


def _cancel_shutdown_summary(_args: EmptyArgs, lang: Lang = "en") -> str:
    return tr(
        lang,
        "Cancel the pending shutdown or restart",
        "Отменить ожидающее выключение или перезагрузку",
    )


def register_device_tools(
    registry: ToolRegistry,
    *,
    mock_layer: DeviceLayer | None = None,
    real_layer: DeviceLayer | None = None,
) -> None:
    """Register the device.* tools. Layers can be injected for tests."""
    t = DeviceTools(mock_layer or MockDeviceLayer(), real_layer)
    modify, dangerous = RiskClass.MODIFY, RiskClass.DANGEROUS

    def add(
        name: str,
        description: str,
        args_model: type[BaseModel],
        result_model: type[BaseModel],
        risk: RiskClass,
        run: Callable[[Any, ToolContext], BaseModel],
        verify: Callable[[Any, Any, ToolContext], VerifyResult] | None = None,
        summary: Callable[[Any, Lang], str] | None = None,
    ) -> None:
        registry.register(
            ToolSpec(
                name=name,
                description=description,
                args_model=args_model,
                result_model=result_model,
                risk=risk,
                execute=run,
                mock=run,
                verify=_safe(verify) if verify else None,
                summary=summary,
            )
        )

    add(
        "device.volume",
        "Mute, unmute, toggle_mute, set (level 0-100) or up/down (step 1-50) the volume.",
        VolumeArgs,
        VolumeResult,
        modify,
        t.volume,
        t.verify_volume,
        _volume_summary,
    )
    add(
        "device.brightness",
        "Set (level 1-100) or change up/down (step 1-50) the laptop screen brightness.",
        BrightnessArgs,
        BrightnessResult,
        modify,
        t.brightness,
        t.verify_brightness,
        _brightness_summary,
    )
    add(
        "device.media",
        "Media key for the active player: play_pause, next, previous or stop.",
        MediaArgs,
        MediaResult,
        modify,
        t.media,
        summary=_media_summary,
    )
    add(
        "device.power_plan",
        "Switch the power plan: balanced, power_saver or high_performance.",
        PowerPlanArgs,
        PowerPlanResult,
        modify,
        t.power_plan,
        t.verify_power_plan,
        _power_plan_summary,
    )
    add(
        "device.radio_on",
        "Turn the wifi, bluetooth or all radios on.",
        RadioArgs,
        RadioResult,
        modify,
        lambda a, c: t.radio(a, "On", c),
        lambda a, _r, c: t.verify_radio(a, "on", c),
        _radio_summary("on"),
    )
    add(
        "device.radio_off",
        "Turn the wifi, bluetooth or all radios off (all = airplane-like). Needs approval.",
        RadioArgs,
        RadioResult,
        modify,
        lambda a, c: t.radio(a, "Off", c),
        lambda a, _r, c: t.verify_radio(a, "off", c),
        _radio_summary("off"),
    )
    add(
        "device.lock",
        "Lock the workstation.",
        EmptyArgs,
        DoneResult,
        modify,
        t.lock,
        summary=_lock_summary,
    )
    add(
        "device.sleep",
        "Put the computer to sleep. Needs user approval.",
        EmptyArgs,
        DoneResult,
        dangerous,
        t.sleep,
        summary=_sleep_summary,
    )
    add(
        "device.shutdown",
        "Shut down or restart the computer after 30-600 seconds. Needs user approval.",
        ShutdownArgs,
        ShutdownResult,
        dangerous,
        t.shutdown,
        summary=_shutdown_summary,
    )
    add(
        "device.cancel_shutdown",
        "Cancel a pending shutdown or restart.",
        EmptyArgs,
        DoneResult,
        modify,
        t.cancel_shutdown,
        summary=_cancel_shutdown_summary,
    )
