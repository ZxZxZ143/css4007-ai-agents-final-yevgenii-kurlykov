import subprocess
import sys
from pathlib import Path

import pytest

from deskpilot.adapters import ToolContext, ToolOutcome, ToolRegistry
from deskpilot.adapters.apps import (
    MAX_CLOSE_WINDOWS,
    AppCloseResult,
    AppFocusResult,
    AppOpenResult,
    MockProcessLayer,
    Win32ProcessLayer,
    Window,
    _exe_path,
    register_app_tools,
)
from deskpilot.adapters.conformance import check_adapter
from deskpilot.policy import (
    ActionGate,
    ApprovalStore,
    BudgetTracker,
    PathPolicy,
    Verdict,
)
from deskpilot.settings import Settings

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")

ALL_APPS = ("notepad", "calc", "explorer")


class Env:
    def __init__(
        self,
        tmp: Path,
        mode: str = "mock",
        allowlist: tuple[str, ...] = ALL_APPS,
        real: MockProcessLayer | None = None,
    ) -> None:
        root = tmp / "docs"
        root.mkdir()
        self.mock = MockProcessLayer()
        self.real = real
        self.settings = Settings(allowed_roots=(root,), app_allowlist=allowlist)
        policy = PathPolicy([root], settings_dir=tmp / "settings")
        self.registry = ToolRegistry()
        register_app_tools(self.registry, mock_layer=self.mock, real_layer=real)
        self.approvals = ApprovalStore()
        self.gate = ActionGate(
            self.settings,
            tool_risks=self.registry.tool_risks(),
            paths=policy,
            budgets=BudgetTracker(self.settings.budgets),
            approvals=self.approvals,
            file_ops=self.registry.file_ops,
        )
        self.ctx = ToolContext(
            run_id="run1",
            settings=self.settings,
            path_policy=policy,
            mode=mode,  # type: ignore[arg-type]
        )

    def run(self, tool: str, **args: object) -> ToolOutcome:
        action = self.registry.build_action("run1", tool, args)
        decision = self.gate.evaluate(action)
        approval_id = None
        if decision.verdict is Verdict.NEEDS_APPROVAL:
            request = self.gate.request_approval(action, decision)
            self.approvals.resolve_text(request.approval_id, True)
            approval_id = request.approval_id
        permit = self.gate.authorize(action, approval_id=approval_id)
        return self.registry.dispatch(action, permit, self.ctx)


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def kind(outcome: ToolOutcome) -> str | None:
    return outcome.error.kind if outcome.error else None


# -- registry shape ----------------------------------------------------------


def test_tools_registered_with_expected_risks(env: Env) -> None:
    assert env.registry.tool_risks() == {
        "app.open": "read",
        "app.focus": "read",
        "app.close": "modify",
    }


def test_close_needs_approval_open_and_focus_do_not(env: Env) -> None:
    def verdict(tool: str) -> Verdict:
        return env.gate.evaluate(
            env.registry.build_action("run1", tool, {"app": "notepad"})
        ).verdict

    assert verdict("app.open") is Verdict.ALLOW
    assert verdict("app.focus") is Verdict.ALLOW
    assert verdict("app.close") is Verdict.NEEDS_APPROVAL


# -- allowlist, denied before any process call ---------------------------------------


@pytest.mark.parametrize("tool", ["app.open", "app.focus", "app.close"])
@pytest.mark.parametrize("app", ["cmd", "powershell", "cmd.exe", "CMD", "unknownapp"])
def test_denied_or_unknown_app_makes_no_process_call(tmp_path: Path, tool: str, app: str) -> None:
    env = Env(tmp_path, allowlist=("notepad", "cmd", "powershell", "unknownapp"))
    assert kind(env.run(tool, app=app)) == "unsupported"
    assert env.mock.calls == []


@pytest.mark.parametrize("tool", ["app.open", "app.focus", "app.close"])
def test_app_not_in_allowlist_makes_no_process_call(tmp_path: Path, tool: str) -> None:
    env = Env(tmp_path, allowlist=("calc",))
    assert kind(env.run(tool, app="notepad")) == "unsupported"
    assert env.mock.calls == []


def test_args_are_strict(env: Env) -> None:
    with pytest.raises(Exception, match="validation"):
        env.registry.build_action("run1", "app.open", {"app": "notepad", "x": 1})
    with pytest.raises(Exception, match="validation"):
        env.registry.build_action("run1", "app.open", {"app": "n" * 65})


# -- open / focus / close on the mock layer ----------------------------------------------


def test_open_focus_close_flow(env: Env) -> None:
    opened = env.run("app.open", app="notepad")
    assert opened.ok
    assert opened.data["app"] == "notepad"
    assert opened.verify is not None
    assert opened.verify.ok
    env.mock.add_window(_exe_path("calc"))  # calc is now in front of nothing in particular
    focused = env.run("app.focus", app="Notepad.exe")
    assert focused.ok
    assert focused.data["pid"] == opened.data["pid"]
    assert focused.verify is not None
    assert focused.verify.ok
    closed = env.run("app.close", app="notepad")
    assert closed.ok
    assert closed.data == {"app": "notepad", "closed": 1, "matched": 1, "closed_hwnds": [1]}
    assert closed.verify is not None
    assert closed.verify.ok
    assert [w.image for w in env.mock.windows()] == [_exe_path("calc")]


def test_focus_and_close_without_window_are_not_found(env: Env) -> None:
    assert kind(env.run("app.focus", app="notepad")) == "not_found"
    assert kind(env.run("app.close", app="notepad")) == "not_found"


def test_matching_uses_image_path_not_title_or_name(env: Env) -> None:
    impostor = Window(hwnd=50, pid=50, image=r"C:\Users\x\Downloads\notepad.exe")
    env.mock._windows.append(impostor)
    assert kind(env.run("app.close", app="notepad")) == "not_found"
    assert kind(env.run("app.focus", app="notepad")) == "not_found"
    assert env.mock.windows() == [impostor]


def test_image_match_is_case_insensitive_and_normalised(env: Env) -> None:
    env.mock.add_window(_exe_path("notepad").upper().replace("\\", "/"))
    assert env.run("app.close", app="notepad").data["closed"] == 1


def test_close_is_bounded_and_verify_checks_closed_windows(env: Env) -> None:
    for _ in range(MAX_CLOSE_WINDOWS + 2):
        env.mock.add_window(_exe_path("notepad"))
    out = env.run("app.close", app="notepad")
    assert out.ok
    assert out.data["closed"] == MAX_CLOSE_WINDOWS
    assert out.data["matched"] == MAX_CLOSE_WINDOWS + 2
    assert out.verify is not None
    assert out.verify.ok  # the five requested windows are gone
    assert "2 still open" in out.verify.detail
    assert len(env.mock.windows()) == 2


SHELL = ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd")


def test_close_and_focus_never_touch_shell_windows(env: Env) -> None:
    for cls in SHELL:
        env.mock.add_window(_exe_path("explorer"), cls)
    before = env.mock.windows()
    env.mock.calls.clear()
    assert kind(env.run("app.close", app="explorer")) == "not_found"
    assert kind(env.run("app.focus", app="explorer")) == "not_found"
    assert env.mock.windows() == before
    assert "close" not in env.mock.calls
    assert "focus" not in env.mock.calls


def test_explorer_acts_only_on_file_windows(env: Env) -> None:
    for cls in SHELL:
        env.mock.add_window(_exe_path("explorer"), cls)
    folder = env.mock.add_window(_exe_path("explorer"), "CabinetWClass")
    out = env.run("app.close", app="explorer")
    assert out.data["closed_hwnds"] == [folder.hwnd]
    assert out.data["matched"] == 1
    assert len(env.mock.windows()) == len(SHELL)


def test_shell_classes_are_excluded_for_every_app(env: Env) -> None:
    env.mock.add_window(_exe_path("notepad"), "Shell_TrayWnd")
    assert kind(env.run("app.close", app="notepad")) == "not_found"


def test_stale_window_is_not_acted_on(env: Env) -> None:
    win = env.mock.add_window(_exe_path("notepad"))
    env.mock.close(win)
    assert env.mock.focus(win) is False
    assert env.mock.close(win) is False


def test_verify_focus_fails_when_another_app_is_in_front(env: Env) -> None:
    env.mock.add_window(_exe_path("notepad"))
    other = env.mock.add_window(_exe_path("calc"))
    env.mock.focus(other.hwnd)
    spec = env.registry.get("app.focus")
    assert spec.verify is not None
    assert not spec.verify(None, AppFocusResult(app="notepad", pid=1), env.ctx).ok


def test_verify_open_close_fail_and_verifier_never_raises(env: Env) -> None:
    open_spec = env.registry.get("app.open")
    close_spec = env.registry.get("app.close")
    assert open_spec.verify is not None
    assert close_spec.verify is not None
    assert not open_spec.verify(None, AppOpenResult(app="notepad", pid=1), env.ctx).ok
    env.mock.add_window(_exe_path("notepad"))
    still = AppCloseResult(app="notepad", closed=1, matched=1, closed_hwnds=[1])
    assert not close_spec.verify(None, still, env.ctx).ok
    bad = open_spec.verify(None, object(), env.ctx)
    assert bad.ok is False
    assert bad.detail == "verifier error"


# -- real mode uses only the real layer ------------------------------------------------


def test_real_mode_uses_injected_real_layer(tmp_path: Path) -> None:
    real = MockProcessLayer()
    env = Env(tmp_path, mode="real", real=real)
    assert env.run("app.open", app="calc").verify.ok  # type: ignore[union-attr]
    assert env.run("app.close", app="calc").ok
    assert real.calls
    assert env.mock.calls == []


# -- Win32 layer launch (no desktop: Popen is faked) ---------------------------------------


class _Proc:
    def __init__(self, code: int | None) -> None:
        self.pid = 4242
        self._code = code

    def poll(self) -> int | None:
        return self._code


def test_win32_launch_uses_absolute_exe_without_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[object, dict]] = []

    def fake_popen(cmd: object, **kw: object) -> _Proc:
        calls.append((cmd, kw))
        return _Proc(None)

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    assert Win32ProcessLayer().launch(_exe_path("notepad")) == 4242
    ((cmd, kw),) = calls
    assert isinstance(cmd, list)
    assert len(cmd) == 1
    assert Path(cmd[0]).is_absolute()
    assert kw["shell"] is False


def test_win32_launch_exit_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    layer = Win32ProcessLayer()
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _Proc(0))
    assert layer.launch(_exe_path("calc")) == 4242  # hand-off to another process is fine
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _Proc(3))
    with pytest.raises(Exception, match="exited") as exc:
        layer.launch(_exe_path("calc"))
    assert exc.value.kind == "transient"  # type: ignore[attr-defined]


def test_win32_launch_os_error_is_a_short_tool_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise FileNotFoundError(r"C:\secret\path")

    monkeypatch.setattr(subprocess, "Popen", boom)
    with pytest.raises(Exception, match="could not start") as exc:
        Win32ProcessLayer().launch(_exe_path("calc"))
    assert "secret" not in str(exc.value)


# -- conformance -----------------------------------------------------------------------


def test_adapter_conformance_kit(env: Env) -> None:
    def reset() -> None:
        env.mock.reset()
        env.mock.add_window(_exe_path("notepad"))

    reset()
    samples = {
        "app.open": [{"app": "notepad"}],
        "app.focus": [{"app": "notepad"}],
        "app.close": [{"app": "notepad"}],
    }

    def register(registry: ToolRegistry) -> None:
        register_app_tools(registry, mock_layer=env.mock)

    report = check_adapter(register, ctx=env.ctx, samples=samples, reset=reset)
    assert report.ok, "\n".join(map(str, report.findings))


# -- live smoke (manual: uv run pytest -m live tests/test_adapters_apps.py) -----------------


@pytest.mark.live
def test_live_enumeration_is_read_only_and_well_formed() -> None:
    layer = Win32ProcessLayer()
    wins = layer.windows()
    assert all(isinstance(w, Window) and w.pid > 0 and w.image for w in wins)
    top = layer.foreground()
    assert top is None or top.image
