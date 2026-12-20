import subprocess
import sys
from pathlib import Path

import pytest

from deskpilot.adapters import ToolContext, ToolOutcome, ToolRegistry
from deskpilot.adapters.apps import (
    APPS,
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
from deskpilot.adapters.base import ToolError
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
NOTEPAD_PFN = "Microsoft.WindowsNotepad_8wekyb3d8bbwe"
CALC_PFN = "Microsoft.WindowsCalculator_8wekyb3d8bbwe"
NOTEPAD_IMG = rf"C:\Program Files\WindowsApps\{NOTEPAD_PFN}\Notepad\Notepad.exe"
CALC_IMG = rf"C:\Program Files\WindowsApps\{CALC_PFN}\CalculatorApp.exe"
HOST_IMG = r"C:\Windows\System32\ApplicationFrameHost.exe"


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
        "app.launch": "modify",
        "app.type_text": "modify",
        "app.read_text": "read",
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
    env.mock.add_window(CALC_IMG, "ApplicationFrameWindow", CALC_PFN)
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
    assert [w.package for w in env.mock.windows()] == [CALC_PFN]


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
    other = env.mock.add_window(CALC_IMG, "ApplicationFrameWindow", CALC_PFN)
    env.mock.focus(other)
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
    assert Win32ProcessLayer().launch(APPS["explorer"]) == 4242
    ((cmd, kw),) = calls
    assert isinstance(cmd, list)
    assert len(cmd) == 1
    assert Path(cmd[0]).is_absolute()
    assert kw["shell"] is False


def test_win32_launch_exit_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    layer = Win32ProcessLayer()
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _Proc(0))
    assert layer.launch(APPS["explorer"]) == 4242  # hand-off to another process is fine
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _Proc(3))
    with pytest.raises(Exception, match="exited") as exc:
        layer.launch(APPS["explorer"])
    assert exc.value.kind == "transient"  # type: ignore[attr-defined]


def test_win32_launch_os_error_is_a_short_tool_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise FileNotFoundError(r"C:\secret\path")

    monkeypatch.setattr(subprocess, "Popen", boom)
    with pytest.raises(Exception, match="could not start") as exc:
        Win32ProcessLayer().launch(APPS["explorer"])
    assert "secret" not in str(exc.value)


# -- packaged and UWP apps (LC-01) ---------------------------------------------------------


def test_stub_launcher_that_exits_is_unverified_not_trusted(env: Env) -> None:
    env.mock.launch_hook = lambda layer, spec: 4242  # stub: pid returned, no window ever
    out = env.run("app.open", app="notepad")
    assert out.data["pid"] == 4242
    assert out.data["new_hwnds"] == []
    assert out.verify is not None
    assert not out.verify.ok


def test_packaged_single_pid_launch_pid_without_window(env: Env) -> None:
    def hook(layer: MockProcessLayer, spec: object) -> int:
        win = layer.add_window(NOTEPAD_IMG, "Notepad", NOTEPAD_PFN, pid=900)
        layer._foreground = win.hwnd
        return 555  # helper pid that owns no window

    env.mock.launch_hook = hook
    opened = env.run("app.open", app="notepad")
    assert opened.data["pid"] == 555
    assert opened.data["new_hwnds"] == [1]
    assert opened.verify is not None
    assert opened.verify.ok
    assert env.run("app.focus", app="notepad").data["pid"] == 900
    env.mock.add_window(NOTEPAD_IMG, "Notepad", NOTEPAD_PFN, pid=900)  # second window, same pid
    closed = env.run("app.close", app="notepad")
    assert closed.data["closed"] == 2
    assert env.mock.windows() == []


def test_open_reusing_an_existing_window_verifies_by_foreground(env: Env) -> None:
    existing = env.mock.add_window(NOTEPAD_IMG, "Notepad", NOTEPAD_PFN)

    def hook(layer: MockProcessLayer, spec: object) -> int:
        layer._foreground = existing.hwnd
        return 1

    env.mock.launch_hook = hook
    out = env.run("app.open", app="notepad")
    assert out.data["new_hwnds"] == []
    assert out.verify is not None
    assert out.verify.ok
    assert "existing" in out.verify.detail


def test_open_reusing_a_window_in_the_background_is_unverified(env: Env) -> None:
    env.mock.add_window(NOTEPAD_IMG, "Notepad", NOTEPAD_PFN)
    env.mock.launch_hook = lambda layer, spec: 1
    out = env.run("app.open", app="notepad")
    assert out.verify is not None
    assert not out.verify.ok


def test_uwp_frame_is_matched_through_its_core_window_owner(env: Env) -> None:
    frame = env.mock.add_window(CALC_IMG, "ApplicationFrameWindow", CALC_PFN)
    assert env.run("app.focus", app="calc").data["pid"] == frame.pid
    closed = env.run("app.close", app="calc")
    assert closed.data["closed_hwnds"] == [frame.hwnd]
    assert closed.verify is not None
    assert closed.verify.ok


def test_frame_without_package_and_cloaked_frames_are_ignored(env: Env) -> None:
    env.mock.add_window(HOST_IMG, "ApplicationFrameWindow")  # ghost: no CoreWindow owner
    env.mock.add_window(CALC_IMG, "ApplicationFrameWindow", CALC_PFN, cloaked=True)
    assert kind(env.run("app.focus", app="calc")) == "not_found"
    assert kind(env.run("app.close", app="calc")) == "not_found"
    assert "close" not in env.mock.calls


def test_calc_launch_models_a_new_frame(env: Env) -> None:
    opened = env.run("app.open", app="calc")
    assert opened.verify is not None
    assert opened.verify.ok
    assert env.mock.windows()[0].package == CALC_PFN


# -- spoofing -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "image",
    [
        r"C:\Users\x\Downloads\Notepad.exe",
        rf"C:\Users\x\WindowsApps\{NOTEPAD_PFN}\Notepad.exe",
        r"C:\Program Files\WindowsApps\Evil.App_1\Notepad.exe",
    ],
)
def test_notepad_lookalike_without_the_package_is_not_matched(env: Env, image: str) -> None:
    env.mock.add_window(image, "Notepad", None)  # PFN lookup failed or no package
    env.mock.add_window(image, "Notepad", "Evil.App_8wekyb3d8bbwe")  # another family
    assert kind(env.run("app.close", app="notepad")) == "not_found"
    assert kind(env.run("app.focus", app="notepad")) == "not_found"
    assert len(env.mock.windows()) == 2


def test_classic_image_path_does_not_match_a_packaged_process(env: Env) -> None:
    env.mock.add_window(_exe_path("notepad"), "Notepad", "Other.Pkg_1abc")
    assert kind(env.run("app.close", app="notepad")) == "not_found"


def test_window_has_no_title_field() -> None:
    assert "title" not in Window.__dataclass_fields__


# -- aliases ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("alias", "key"),
    [
        ("Блокнот", "notepad"),
        ("БЛОКНОТ", "notepad"),
        ("Текстовый  редактор", "notepad"),
        ("Notepad.exe", "notepad"),
        ("калькулятор", "calc"),
        ("Calculator", "calc"),
        ("Проводник", "explorer"),
        ("File Explorer", "explorer"),
        ("папки", "explorer"),
    ],
)
def test_aliases_map_to_ids(env: Env, alias: str, key: str) -> None:
    out = env.run("app.open", app=alias)
    assert out.ok
    assert out.data["app"] == key


def test_unknown_app_lists_the_allowed_ids(env: Env) -> None:
    out = env.run("app.open", app="paint")
    assert kind(out) == "unsupported"
    assert out.error is not None
    assert "calc, explorer, notepad" in out.error.message
    assert env.mock.calls == []


def test_alias_of_an_app_outside_the_allowlist_makes_no_process_call(tmp_path: Path) -> None:
    env = Env(tmp_path, allowlist=("calc",))
    assert kind(env.run("app.open", app="Блокнот")) == "unsupported"
    assert env.mock.calls == []


def test_descriptions_list_ids_with_russian_names(env: Env) -> None:
    for tool in ("app.open", "app.focus", "app.close"):
        text = env.registry.get(tool).description
        assert "notepad (Блокнот)" in text
        assert "calc (Калькулятор)" in text


# -- Win32 packaged launch (COM is faked) ------------------------------------------------------


def test_win32_packaged_launch_activates_by_aumid_without_popen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layer = Win32ProcessLayer()
    seen: list[str] = []
    monkeypatch.setattr(layer, "_activate", lambda aumid: seen.append(aumid) or 77)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("no Popen"))
    assert layer.launch(APPS["calc"]) == 77
    assert seen == [f"{CALC_PFN}!App"]


def test_win32_activation_failure_falls_back_only_where_a_classic_exe_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layer = Win32ProcessLayer()

    def fail(_aumid: str) -> int:
        raise ToolError("internal", "could not start the application")

    monkeypatch.setattr(layer, "_activate", fail)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _Proc(None))
    assert layer.launch(APPS["notepad"]) == 4242
    with pytest.raises(ToolError, match="could not start"):
        layer.launch(APPS["calc"])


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
        "app.type_text": [{"app": "notepad", "text": "hi", "mode": "append"}],
        "app.read_text": [{"app": "notepad"}],
        "app.launch": [{"name": "notepad"}],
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


def test_close_pending_window_reports_possible_save_dialog(env: Env, monkeypatch) -> None:
    env.mock.add_window(_exe_path("notepad"))
    calls = []
    monkeypatch.setattr(env.mock, "close", lambda window: calls.append(window) or True)
    result = env.run("app.close", app="notepad")
    assert len(calls) == 1
    assert result.verify is not None and not result.verify.ok
    assert "save dialog may need your attention" in result.verify.detail
    assert len(env.mock.windows()) == 1


def test_single_window_close_refuses_ambiguous_matches(env: Env) -> None:
    env.mock.add_window(_exe_path("notepad"))
    env.mock.add_window(_exe_path("notepad"))
    result = env.run("app.close", app="notepad", single_window=True)
    assert not result.ok
    assert "clarify" in result.error.message
    assert "close" not in env.mock.calls
    assert len(env.mock.windows()) == 2


def test_close_post_failure_does_not_suggest_save_dialog(env: Env, monkeypatch) -> None:
    env.mock.add_window(_exe_path("notepad"))
    monkeypatch.setattr(env.mock, "close", lambda _: False)
    result = env.run("app.close", app="notepad")
    assert result.verify is not None and not result.verify.ok
    assert result.verify.detail == "no close request was posted"
