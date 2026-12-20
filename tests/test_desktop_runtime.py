"""DesktopRuntime and its wiring in build_deps: permissions, still_ok, hand-over, lazy layers."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from test_desktop_tools import APP, Rig, ScriptedUser, box

from deskpilot.adapters import ToolError
from deskpilot.adapters.desktop_runtime import DesktopHooks, DesktopRuntime, UserStop
from deskpilot.agent import build_deps
from deskpilot.agent.deps import make_pause
from deskpilot.agent.dialog import UserAnswer, WaitClock
from deskpilot.desktop.pointer import MockInput
from deskpilot.desktop.types import AppWindow, Rect
from deskpilot.policy import ActionRequest, RiskClass
from deskpilot.settings import Settings

SRC = Path(__file__).resolve().parents[1] / "src"


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path)


def request(tool: str, **args: object) -> ActionRequest:
    return ActionRequest(
        run_id="r", tool=tool, risk_class=RiskClass.MODIFY, args=args, paths=(), summary="x"
    )


def ready(rig: Rig) -> tuple[str, AppWindow]:
    wid, win = rig.open_app("Editor")
    rig.uia.add(win, "edit", "Notes text", actions={"focus", "set_text"}, rect=box(0), focused=True)
    rig.allow(wid)
    rig.refs(wid)
    return wid, win


# ---- wiring ------


def test_build_deps_wires_images_closers_and_hooks(rig: Rig) -> None:
    deps, runtime = rig.deps, rig.runtime
    assert deps.images is runtime.images and runtime.images.store() is rig.store
    assert deps.closers == [runtime.close]
    assert deps.after_user == runtime.after_user
    assert deps.desktop is runtime and deps.desktop_stop is False


def test_mock_mode_without_hooks_uses_mock_layers_lazily(tmp_path: Path) -> None:
    (tmp_path / "sandbox").mkdir()
    deps = build_deps(
        Settings(allowed_roots=(tmp_path / "sandbox",)),
        "goal",
        chat_factory=lambda _m: None,  # type: ignore[arg-type, return-value]
        trace_path=tmp_path / "t.jsonl",
    )
    runtime = deps.desktop
    assert runtime is not None and runtime._windows is None and runtime._uia is None
    from deskpilot.desktop.uia import MockUia
    from deskpilot.desktop.windows import MockWindowSource

    assert isinstance(runtime.windows, MockWindowSource) and isinstance(runtime.uia, MockUia)
    assert runtime.windows.windows() == []


def test_real_mode_on_another_system_answers_unsupported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    runtime = DesktopRuntime(mode="real")
    with pytest.raises(ToolError) as caught:
        _ = runtime.windows
    assert caught.value.kind == "unsupported" and "Windows" in caught.value.message


def test_missing_pillow_and_comtypes_do_not_break_import_or_other_tools() -> None:
    code = (
        "import sys\n"
        "sys.modules['PIL'] = None\n"
        "sys.modules['comtypes'] = None\n"
        "import deskpilot.agent.deps as d\n"
        "from deskpilot.adapters import ToolError\n"
        "rt = d.DesktopRuntime(mode='mock')\n"
        "assert 'deskpilot.desktop.screen' not in sys.modules and rt.images.get('x') is None\n"
        "try:\n"
        "    rt.screen\n"
        "except ToolError as exc:\n"
        "    assert exc.kind == 'unsupported' and 'Pillow' in exc.message\n"
        "else:\n"
        "    raise SystemExit('no error')\n"
        "print('ok')\n"
    )
    env = {**os.environ, "PYTHONPATH": str(SRC), "PYTHONIOENCODING": "utf-8"}
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60
    )
    assert done.returncode == 0 and "ok" in done.stdout, done.stderr[-600:]


# ---- permission hook ------


def test_covers_is_true_only_for_a_target_with_permission(rig: Rig) -> None:
    wid, win = rig.open_app("Editor")
    el = rig.uia.add(win, "button", "Open", actions={"invoke"}, rect=box(0))
    runtime = rig.runtime
    assert not runtime.covers(request("desktop.elements", window=wid))
    rig.allow(wid)
    assert runtime.covers(request("desktop.elements", window=wid))
    assert not runtime.covers(request("desktop.look", window=wid))  # capture is separate
    rig.refs(wid)
    ref = next(iter(runtime._refs))
    assert runtime.covers(request("desktop.act", ref=ref, action="invoke"))
    assert not runtime.covers(request("desktop.act", ref="e999", action="invoke"))
    assert not runtime.covers(request("desktop.elements", window="w999"))
    assert runtime.covers(request("desktop.type", text="x"))  # the window last used
    runtime.current = None
    assert not runtime.covers(request("desktop.type", text="x"))  # no window to speak of
    assert el.key


def test_covers_follows_the_program_not_the_window_id(rig: Rig) -> None:
    wid, win = rig.open_app("Editor")
    rig.uia.add(win, "button", "Open", actions={"invoke"}, rect=box(0))
    rig.allow(wid)
    other = rig.src.add("Same program, second window", exe=APP)
    wo = rig.window(other.title)
    assert rig.runtime.covers(request("desktop.elements", window=wo))  # keyed by the program image
    elsewhere = rig.src.add("Other program", exe="other.exe")
    assert not rig.runtime.covers(request("desktop.elements", window=rig.window(elsewhere.title)))


def test_covers_fails_closed_after_the_window_closes_or_the_run_ends(rig: Rig) -> None:
    wid, win = ready(rig)
    assert rig.runtime.covers(request("desktop.elements", window=wid))
    rig.src.close(win.hwnd)
    assert not rig.runtime.covers(request("desktop.elements", window=wid))
    rig.src.add("Again", exe=APP)
    rig.runtime.close()
    assert not rig.runtime.covers(request("desktop.elements", window=wid))


# ---- still_ok ------


def test_still_ok_rereads_everything_before_each_batch(rig: Rig) -> None:
    wid, win = ready(rig)
    rt = rig.runtime
    ok = rt.still_ok(wid, win.rect)
    assert ok() is True
    assert ("window", win.hwnd) in rig.src.calls

    rig.src.update(win.hwnd, rect=Rect(1, 1, 400, 400))
    assert ok() is False  # moved or resized since the picture
    rig.src.update(win.hwnd, rect=win.rect)
    assert ok() is True
    assert rt.still_ok(wid, None)() is True  # no rect asked: only the rectangle check is skipped

    rig.src.update(win.hwnd, minimized=True)
    assert ok() is False
    rig.src.update(win.hwnd, minimized=False)
    rig.src.activate(rig.src.window(win.hwnd))  # type: ignore[arg-type]
    assert ok() is True

    rig.src.add("Another program", exe="other.exe")  # something else is in front now
    assert ok() is False
    rig.src.activate(rig.src.window(win.hwnd))  # type: ignore[arg-type]
    assert ok() is True

    for field in ("own", "elevated"):
        rig.src.update(win.hwnd, **{field: True})
        assert ok() is False, field
        rig.src.update(win.hwnd, **{field: False})
    rig.src.update(win.hwnd, exe="powershell.exe", image=r"C:\Mock\powershell.exe")
    assert ok() is False  # no longer allowed by window_problem
    rig.src.close(win.hwnd)
    assert ok() is False


def test_still_ok_stops_on_takeover_cancel_and_lost_focus(tmp_path: Path) -> None:
    cancel = threading.Event()
    rig = Rig(tmp_path)
    rig.runtime._cancel = cancel
    wid, win = ready(rig)
    rt = rig.runtime
    focus_ok = {"value": True}
    check = rt.still_ok(wid, None, lambda: focus_ok["value"])
    assert check() is True
    focus_ok["value"] = False
    assert check() is False
    focus_ok["value"] = True
    rig.input.simulate_takeover()
    assert check() is False
    rig.input.mark_idle()
    cancel.set()
    assert check() is False


# ---- hand-over ------


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def test_after_user_preserves_external_activity(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    ready(rig)
    rig.input.simulate_takeover()
    rig.deps.after_user()  # type: ignore[misc]
    assert rig.input.user_active()


def test_after_user_does_not_clear_or_wait(tmp_path: Path) -> None:
    clock = Clock()
    calls: list[str] = []

    class Busy(MockInput):
        def mark_idle(self) -> None:
            calls.append("idle")

    runtime = DesktopRuntime(
        mode="mock", hooks=DesktopHooks(input=Busy(), sleep=clock.sleep, clock=clock)
    )
    runtime.input  # noqa: B018
    calls.clear()
    runtime.after_user()
    assert calls == [] and clock.now == 0


def test_after_user_before_any_desktop_use_does_nothing(rig: Rig) -> None:
    fresh = DesktopRuntime(mode="mock")
    fresh.after_user()
    assert fresh._input is None


def test_pause_does_not_use_up_wall_time_and_asks_in_both_languages() -> None:
    clock = Clock()
    waits = WaitClock(clock)

    class Slow(ScriptedUser):
        def ask(self, question):  # type: ignore[no-untyped-def]
            clock.now += 120  # the person takes two minutes
            return super().ask(question)

    for language, question, go in (
        ("en", "You took over the computer. Continue?", "Continue"),
        ("ru", "Вы взяли управление на себя. Продолжить?", "Продолжить"),
    ):
        user = Slow(f"  {go.upper()} ")
        stop = UserStop()
        before = waits()
        assert make_pause(user, waits, language, stop)() is True
        assert waits() == before and clock.now > 0  # the clock stood still while asking
        assert user.questions[0].question == question and user.questions[0].options[0] == go
        assert not stop.requested


@pytest.mark.parametrize(
    ("answer", "stops"),
    [
        (UserAnswer(reason="stopped"), True),
        (UserAnswer(reason="closed"), True),
        (UserAnswer(reason="answered", text="Stop"), True),
        (UserAnswer(reason="timeout"), False),
        (UserAnswer(reason="unavailable"), False),
        (UserAnswer(reason="answered", text="Continue now"), False),
    ],
)
def test_pause_only_continues_on_the_exact_option(answer: UserAnswer, stops: bool) -> None:
    stop = UserStop()
    assert make_pause(ScriptedUser(answer), WaitClock(Clock()), "en", stop)() is False
    assert stop.requested is stops
    assert make_pause(None, WaitClock(Clock()), "en", UserStop())() is False


def test_pause_fails_closed_when_the_channel_raises() -> None:
    class Broken:
        def ask(self, question):  # type: ignore[no-untyped-def]
            raise RuntimeError("ui gone")

        def say(self, text: str) -> bool:
            return False

    assert make_pause(Broken(), WaitClock(Clock()), "en", UserStop())() is False


# ---- lifecycle ------


def test_close_ends_everything_and_can_be_called_twice(rig: Rig) -> None:
    wid, win = ready(rig)
    shot = rig.call("desktop.look", window=wid, why_not_elements="a canvas hides the rest").data
    rt = rig.runtime
    rt.close()
    rt.close()
    assert rig.store.get(shot["shot_id"]) is None
    assert not rt.session.controls(win) and not rt._refs and not rt._shots
    assert [c for c in rig.uia.calls if c == ("close",)] == [("close",)]
    with pytest.raises(ToolError, match="ended"):
        _ = rt.input


def test_ladder_state_resets_with_a_new_listing(rig: Rig) -> None:
    wid, win = rig.open_app("Rich")
    for i in range(5):
        rig.uia.add(win, "button", f"Tool {i}", actions={"invoke"}, rect=box(i))
    rig.allow(wid)
    rt = rig.runtime
    with pytest.raises(ToolError, match="desktop.elements"):
        rt.ladder(wid, None)
    rig.refs(wid)
    rt.ladder(wid, "the content is drawn, not built from controls")  # opens the rung
    rt.ladder(wid, None)
    rig.refs(wid)  # a new listing starts over
    with pytest.raises(ToolError, match="why_not_elements"):
        rt.ladder(wid, None)


def test_watcher_timeout_has_normal_timing_and_close_clears_prompt() -> None:
    from deskpilot.desktop.pointer import WatcherTimeout

    class PromptInput(MockInput):
        prompt = False

        def set_ui_prompt(self, enabled: bool) -> None:
            self.prompt = enabled

    layer = PromptInput()
    runtime = DesktopRuntime(mode="mock", hooks=DesktopHooks(input=layer))
    runtime.input  # noqa: B018
    runtime.before_user()
    assert layer.prompt
    runtime.begin_input()
    runtime.input_error(WatcherTimeout("transient", "watcher"))
    record = runtime.timings[-1]
    assert record["operation"] == "input" and record["reason"] == "watcher_timeout"
    assert record["ok"] is False and record["duration_ms"] >= 0
    runtime.close()
    assert not layer.prompt
