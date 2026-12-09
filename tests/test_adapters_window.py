from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from deskpilot.adapters import ToolContext, ToolOutcome, ToolRegistry
from deskpilot.adapters import window as wn
from deskpilot.adapters.conformance import check_adapter
from deskpilot.adapters.window import (
    DESKTOP_CHORDS,
    WINDOW_CHORDS,
    MockKeySender,
    MockWindowLayer,
    register_window_tools,
)
from deskpilot.policy import ActionGate, ApprovalStore, BudgetTracker, PathPolicy, Verdict
from deskpilot.settings import Settings

WIN, SHIFT, CTRL = 0x5B, 0x10, 0x11
CALC_PFN = "Microsoft.WindowsCalculator_8wekyb3d8bbwe"


class Env:
    def __init__(self, tmp: Path) -> None:
        root = tmp / "sandbox"
        root.mkdir()
        self.settings = Settings(allowed_roots=(root,))
        policy = PathPolicy([root], settings_dir=tmp / "settings")
        self.layer = MockWindowLayer()
        self.keys = MockKeySender(self.layer)
        self.approvals = ApprovalStore()
        self.registry = ToolRegistry()
        register_window_tools(self.registry, mock_layer=self.layer, mock_keys=self.keys)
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

    @property
    def top(self) -> int:
        win = self.layer.foreground()
        assert win is not None
        return win.hwnd


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def test_conformance(env: Env) -> None:
    samples: dict[str, Any] = {
        "window.action": [{"action": "snap_left"}, {"action": "maximize", "app": "notepad"}],
        "window.desktop": [{"action": "next"}],
    }

    def register(r: ToolRegistry) -> None:
        register_window_tools(r, mock_layer=env.layer, mock_keys=MockKeySender(env.layer))

    report = check_adapter(register, ctx=env.ctx, samples=samples, reset=env.layer.reset)
    assert report.ok, "\n".join(map(str, report.findings))


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("window.action", {"action": "alt_f4"}),
        ("window.action", {"action": "minimize_all", "app": "notepad"}),
        ("window.action", {"action": "maximize", "app": ""}),
        ("window.action", {"action": "maximize", "keys": "ctrl+w"}),
        ("window.desktop", {"action": "close"}),
        ("window.desktop", {"action": "next", "count": 2}),
    ],
)
def test_bad_args_rejected(env: Env, tool: str, args: dict[str, object]) -> None:
    spec = env.registry.get(tool)
    assert spec is not None
    with pytest.raises(ValidationError):
        spec.args_model.model_validate(args)


def test_exact_chords() -> None:
    assert WINDOW_CHORDS == {
        "minimize_all": (WIN, 0x4D),
        "show_desktop": (WIN, 0x44),
        "restore_all": (WIN, SHIFT, 0x4D),
        "snap_left": (WIN, 0x25),
        "snap_right": (WIN, 0x27),
        "move_to_next_monitor": (WIN, SHIFT, 0x27),
        "move_to_previous_monitor": (WIN, SHIFT, 0x25),
        "task_view": (WIN, 0x09),
    }
    assert DESKTOP_CHORDS == {
        "next": (CTRL, WIN, 0x27),
        "previous": (CTRL, WIN, 0x25),
        "new": (CTRL, WIN, 0x44),
    }


@pytest.mark.parametrize("action", sorted(WINDOW_CHORDS))
def test_each_keyed_action_sends_its_chord(env: Env, action: str) -> None:
    out = env.run("window.action", action=action)
    assert out.ok, out.error
    assert env.keys.sent == [WINDOW_CHORDS[action]]
    assert out.verify is not None
    assert out.verify.ok == (action != "restore_all")  # restore_all cannot be read back


@pytest.mark.parametrize("action", sorted(DESKTOP_CHORDS))
def test_each_desktop_action_sends_its_chord(env: Env, action: str) -> None:
    out = env.run("window.desktop", action=action)
    assert out.ok
    assert env.keys.sent == [DESKTOP_CHORDS[action]]
    assert out.verify is not None and out.verify.ok


def test_show_window_actions_use_no_keys(env: Env) -> None:
    states = (("maximize", "maximized"), ("minimize", "minimized"), ("restore", "normal"))
    for action, state in states:
        out = env.run("window.action", action=action)
        assert out.ok and out.verify is not None and out.verify.ok
        assert env.layer.state(out.data["hwnd"]) == state
    assert env.keys.sent == []
    assert [a for _, a in env.layer.shown] == ["maximize", "minimize", "restore"]


def test_desktop_verify_fails_when_nothing_changed(env: Env) -> None:
    class Stuck(MockWindowLayer):
        def apply_chord(self, chord: tuple[int, ...]) -> None:
            pass

    layer = Stuck()
    reg = ToolRegistry()
    register_window_tools(reg, mock_layer=layer, mock_keys=MockKeySender(layer))
    action = reg.build_action("run1", "window.desktop", {"action": "next"})
    out = reg.dispatch(action, env.permit(action), env.ctx)
    assert out.ok and out.verify is not None and not out.verify.ok


def test_own_window_guard(env: Env) -> None:
    env.layer.own_hwnds.add(env.top)
    for action in ("maximize", "snap_left", "move_to_next_monitor"):
        out = env.run("window.action", action=action)
        assert not out.ok and out.error is not None and out.error.kind == "unsupported"
    assert env.keys.sent == [] and env.layer.shown == []
    assert env.run("window.action", action="show_desktop").ok  # global actions are fine


def test_own_window_guard_for_app_target(env: Env) -> None:
    env.layer.own_hwnds.add(env.top)
    out = env.run("window.action", action="maximize", app="notepad")
    assert not out.ok and out.error is not None and out.error.kind == "unsupported"
    assert env.layer.shown == []


def test_no_foreground_or_shell_window(env: Env) -> None:
    env.layer._foreground = None
    out = env.run("window.action", action="maximize")
    assert not out.ok and out.error is not None and out.error.kind == "not_found"
    shell = env.layer.add_window(r"C:\Windows\explorer.exe", "Progman")
    env.layer._foreground = shell.hwnd
    shell_out = env.run("window.action", action="snap_left")
    assert shell_out.error is not None and shell_out.error.kind == "not_found"
    assert env.keys.sent == []


def test_app_target_is_focused_before_keys(env: Env) -> None:
    calc = env.layer.add_window(r"C:\x\calc.exe", "ApplicationFrameWindow", CALC_PFN)
    out = env.run("window.action", action="snap_right", app="calc")
    assert out.ok and out.data["hwnd"] == calc.hwnd
    assert env.top == calc.hwnd
    assert "focus" in env.layer.calls
    assert env.keys.sent == [WINDOW_CHORDS["snap_right"]]


def test_app_target_errors(env: Env) -> None:
    missing = env.run("window.action", action="maximize", app="calc")
    assert missing.error is not None and missing.error.kind == "not_found"
    denied = env.run("window.action", action="maximize", app="regedit")
    assert denied.error is not None and denied.error.kind == "unsupported"
    assert env.keys.sent == [] and env.layer.shown == []


def test_focus_failure_sends_nothing(env: Env) -> None:
    env.layer.focus = lambda win: False  # type: ignore[method-assign]
    out = env.run("window.action", action="snap_left", app="notepad")
    assert out.error is not None and out.error.kind == "transient"
    assert env.keys.sent == []


def test_single_monitor_move_is_refused(env: Env) -> None:
    env.layer.n_monitors = 1
    out = env.run("window.action", action="move_to_next_monitor")
    assert out.error is not None and out.error.kind == "unsupported"
    assert env.keys.sent == []


def test_snap_and_monitor_verify_results(env: Env) -> None:
    snap = env.run("window.action", action="snap_left")
    assert snap.verify is not None and snap.verify.ok
    move = env.run("window.action", action="move_to_next_monitor")
    assert move.verify is not None and move.verify.ok


def test_inputs_are_press_then_reverse_release() -> None:
    arr = wn._inputs((CTRL, WIN, 0x27))
    got = [(a.ki.wVk, a.ki.dwFlags) for a in arr]
    assert got == [(CTRL, 0), (WIN, 1), (0x27, 1), (0x27, 3), (WIN, 3), (CTRL, 2)]
    assert all(a.type == 1 for a in arr)


def test_new_desktop_is_capped_per_run(env: Env) -> None:
    for _ in range(3):
        assert env.run("window.desktop", action="new").ok
    capped = env.run("window.desktop", action="new")
    assert capped.error is not None and capped.error.kind == "unsupported"
    assert len(env.keys.sent) == 3
    assert env.run("window.desktop", action="next").ok  # other actions are not capped


def test_unreadable_results_are_not_reported_verified(env: Env) -> None:
    out = env.run("window.action", action="restore_all")
    assert out.ok and out.verify is not None and not out.verify.ok
    assert "not readable" in out.verify.detail
