"""files.show_folder, PathPolicy.check_view, real known folders and text files in Notepad.

No real Explorer or Notepad window is ever started: the openers are replaced.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

import deskpilot.adapters.system as system
from deskpilot.adapters import ToolContext, ToolOutcome, ToolRegistry, register_system_tools
from deskpilot.adapters.files import register_file_tools
from deskpilot.policy import (
    ActionGate,
    ApprovalStore,
    BudgetTracker,
    PathPolicy,
    PolicyDenied,
    ReasonCode,
)
from deskpilot.policy.gate import VIEW_PATH_TOOLS
from deskpilot.policy.types import ActionRequest, RiskClass, Verdict
from deskpilot.router import TOOL_FILES_OPEN, TOOL_SHOW_FOLDER, RouteKind, route
from deskpilot.settings import Settings

winonly = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")

HARD = ReasonCode.PATH_HARD_DENY
INVALID = ReasonCode.PATH_INVALID
OUTSIDE = ReasonCode.PATH_OUTSIDE_ALLOWED_ROOTS


class Fixture:
    def __init__(self, tmp: Path, *, sandbox: bool = False, drive_type: int = 3) -> None:
        self.tmp = tmp
        self.drive = tmp.drive + "\\"
        self.windir = tmp / "Windows"
        self.windir.mkdir()
        self.root = tmp / "docs"
        self.root.mkdir()
        self.other = tmp / "elsewhere"
        self.other.mkdir()
        env = {
            "WINDIR": str(self.windir),
            "ProgramFiles": str(tmp / "PF"),
            "ProgramFiles(x86)": str(tmp / "PF86"),
            "ProgramData": str(tmp / "PD"),
            "APPDATA": str(tmp / "home" / "AppData" / "Roaming"),
            "LOCALAPPDATA": str(tmp / "home" / "AppData" / "Local"),
        }
        (tmp / "home").mkdir()
        self.policy = PathPolicy(
            [] if sandbox else [self.root],
            self.root if sandbox else None,
            settings_dir=tmp / "settings",
            install_dir=tmp / "install",
            env=env,
            home=tmp / "home",
            drive_type=lambda _root: drive_type,
        )
        self.settings = Settings(
            allowed_roots=(self.root,), sandbox_dir=self.root if sandbox else None
        )
        self.registry = ToolRegistry()
        register_system_tools(self.registry)
        register_file_tools(self.registry)
        self.gate = ActionGate(
            self.settings,
            tool_risks={**self.registry.tool_risks(), "command.run": RiskClass.DANGEROUS},
            paths=self.policy,
            budgets=BudgetTracker(self.settings.budgets),
            approvals=ApprovalStore(),
            file_ops=self.registry.file_ops,
        )
        self.ctx = ToolContext(
            run_id="r", settings=self.settings, path_policy=self.policy, mode="real"
        )

    def run(self, tool: str, **args: object) -> ToolOutcome:
        action = self.registry.build_action("r", tool, args)
        return self.registry.dispatch(action, self.gate.authorize(action), self.ctx)


@pytest.fixture
def fx(tmp_path: Path) -> Fixture:
    return Fixture(tmp_path)


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Path]]:
    calls: list[tuple[str, Path]] = []
    monkeypatch.setattr(system, "open_in_explorer", lambda p: calls.append(("explorer", p)))
    monkeypatch.setattr(system, "open_in_notepad", lambda p: calls.append(("notepad", p)))
    monkeypatch.setattr(
        os, "startfile", lambda p: calls.append(("default", Path(p))), raising=False
    )
    return calls


def _junction(link: Path, target: Path) -> None:
    done = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        pytest.skip(f"cannot create junction: {done.stderr.strip()}")


# -- PathPolicy.check_view -----------------------------------------------------


@winonly
@pytest.mark.parametrize("form", ["{d}", "{d}\\", "{d}/", "{dl}", "{dl}\\"])
def test_view_allows_local_drive_root_in_every_form(fx: Fixture, form: str) -> None:
    drive = fx.tmp.drive
    raw = form.format(d=drive, dl=drive.lower())
    result = fx.policy.check_view(raw)
    assert result.ok, result.detail
    assert str(result.resolved).lower() == fx.drive.lower()


@winonly
def test_view_allows_folder_outside_allowed_roots(fx: Fixture) -> None:
    assert fx.policy.check(str(fx.other)).reason == OUTSIDE
    assert fx.policy.check_view(str(fx.other)).ok


@winonly
@pytest.mark.parametrize("drive_type", [0, 1, 4, 5, 6])
def test_view_refuses_network_optical_ram_and_unknown_drives(
    tmp_path: Path, drive_type: int
) -> None:
    fx = Fixture(tmp_path, drive_type=drive_type)
    assert not fx.policy.check_view(fx.drive).ok
    assert not fx.policy.check_view(str(fx.other)).ok


@winonly
@pytest.mark.parametrize("drive_type", [2, 3])
def test_view_allows_removable_and_fixed(tmp_path: Path, drive_type: int) -> None:
    assert Fixture(tmp_path, drive_type=drive_type).policy.check_view(tmp_path.drive).ok


@winonly
def test_view_refuses_hard_deny_and_everything_inside(fx: Fixture) -> None:
    (fx.windir / "System32").mkdir()
    for raw in (str(fx.windir), str(fx.windir / "System32"), "%WINDIR%", "%windir%\\System32"):
        assert fx.policy.check_view(raw).reason == HARD, raw
    assert fx.policy.check_view(str(fx.root / ".." / "Windows")).reason == HARD


@winonly
def test_view_refuses_junction_into_hard_deny(fx: Fixture) -> None:
    link = fx.other / "w"
    _junction(link, fx.windir)
    try:
        assert fx.policy.check_view(str(link)).reason == HARD
    finally:
        os.rmdir(link)


@winonly
def test_view_refuses_protected_name_patterns(fx: Fixture) -> None:
    (fx.other / "keys.pem").mkdir()
    (fx.other / ".env").mkdir()
    assert fx.policy.check_view(str(fx.other / "keys.pem")).reason is not None
    assert fx.policy.check_view(str(fx.other / ".env")).reason is not None


@winonly
def test_view_refuses_files_missing_and_odd_paths(fx: Fixture) -> None:
    f = fx.other / "a.txt"
    f.write_text("x")
    bad = [
        str(f),
        str(fx.other / "missing"),
        "",
        "   ",
        "\\\\server\\share",
        "\\\\?\\" + fx.drive,
        "\\\\.\\C:",
        "shell:Desktop",
        "::{20D04FE0-3AEA-1069-A2D8-08002B30309D}",
        "relative\\dir",
        f"{fx.drive}a:stream",
        fx.tmp.drive + "foo",
        "%NO_SUCH_VARIABLE%",
    ]
    for raw in bad:
        assert not fx.policy.check_view(raw).ok, raw


@winonly
def test_view_refuses_shell_class_folder_names(fx: Fixture) -> None:
    clsid = fx.other / "x.{20D04FE0-3AEA-1069-A2D8-08002B30309D}"
    clsid.mkdir()
    result = fx.policy.check_view(str(clsid))
    assert not result.ok and result.reason is INVALID


@winonly
def test_view_in_sandbox_is_limited_to_allowed_roots(tmp_path: Path) -> None:
    fx = Fixture(tmp_path, sandbox=True)
    assert fx.policy.check_view(str(fx.root)).ok
    assert fx.policy.check_view(str(fx.other)).reason == OUTSIDE
    assert fx.policy.check_view(fx.drive).reason == HARD
    (fx.root / "f.txt").write_text("x")
    assert not fx.policy.check_view(str(fx.root / "f.txt")).ok


@winonly
def test_check_still_denies_drive_roots(fx: Fixture) -> None:
    for raw in (fx.drive, fx.drive.rstrip("\\"), fx.tmp.drive.lower() + "/"):
        assert fx.policy.check(raw).reason in (HARD, INVALID), raw
    assert fx.policy.check(fx.drive).reason == HARD


# -- the gate -------------------------------------------------------------------


@winonly
def test_show_folder_allowed_for_drive_root_through_the_gate(fx: Fixture, opened: list) -> None:
    out = fx.run(TOOL_SHOW_FOLDER, path=fx.tmp.drive)
    assert out.ok and out.data == {"path": fx.drive, "requested": True}
    assert opened == [("explorer", Path(fx.drive))]
    assert not out.untrusted


@winonly
def test_show_folder_returns_only_path_and_flag(fx: Fixture, opened: list) -> None:
    (fx.other / "secret-name.txt").write_text("body")
    out = fx.run(TOOL_SHOW_FOLDER, path=str(fx.other))
    assert set(out.data) == {"path", "requested"}
    assert "secret" not in str(out.data)


@winonly
def test_show_folder_refuses_hard_deny_and_files(fx: Fixture, opened: list) -> None:
    f = fx.other / "a.txt"
    f.write_text("x")
    for raw in (str(fx.windir), str(f), str(fx.other / "nope")):
        action = fx.registry.build_action("r", TOOL_SHOW_FOLDER, {"path": raw})
        with pytest.raises(PolicyDenied):
            fx.gate.authorize(action)
    assert opened == []


@winonly
def test_view_paths_denied_for_every_other_tool(fx: Fixture) -> None:
    assert {TOOL_SHOW_FOLDER} == VIEW_PATH_TOOLS
    for tool in ("files.list", "files.read_text", "files.open", "command.run", "unknown.tool"):
        risk = fx.gate._tool_risks.get(tool, RiskClass.READ)
        action = ActionRequest(
            run_id="r", tool=tool, risk_class=risk, args={}, view_paths=(str(fx.other),)
        )
        decision = fx.gate.evaluate(action)
        assert decision.verdict is Verdict.DENY, tool


@winonly
def test_show_folder_needs_view_paths_and_the_view_check(fx: Fixture) -> None:
    bare = ActionRequest(run_id="r", tool=TOOL_SHOW_FOLDER, risk_class=RiskClass.READ, args={})
    assert fx.gate.evaluate(bare).reason is ReasonCode.ARGS_INVALID
    plain = ActionRequest(
        run_id="r", tool=TOOL_SHOW_FOLDER, risk_class=RiskClass.READ, paths=(fx.drive,)
    )
    assert fx.gate.evaluate(plain).reason is ReasonCode.ARGS_INVALID  # no view paths: refused
    both = ActionRequest(
        run_id="r",
        tool=TOOL_SHOW_FOLDER,
        risk_class=RiskClass.READ,
        paths=(fx.drive,),
        view_paths=(fx.drive,),
    )
    assert fx.gate.evaluate(both).reason is HARD  # check() still judges plain paths


@winonly
def test_view_paths_change_the_fingerprint(fx: Fixture) -> None:
    a = ActionRequest(run_id="r", tool="files.show_folder", risk_class=RiskClass.READ)
    b = a.model_copy(update={"view_paths": (fx.drive,)})
    assert a.fingerprint() != b.fingerprint()


@winonly
def test_dispatch_rechecks_and_never_opens_a_swapped_folder(fx: Fixture, opened: list) -> None:
    link = fx.other / "swap"
    link.mkdir()
    action = fx.registry.build_action("r", TOOL_SHOW_FOLDER, {"path": str(link)})
    permit = fx.gate.authorize(action)
    link.rmdir()
    _junction(link, fx.windir)  # replaced after the gate decision
    try:
        out = fx.registry.dispatch(action, permit, fx.ctx)
    finally:
        os.rmdir(link)
    assert not out.ok and out.error is not None and out.error.kind == "permission"
    assert opened == []


@winonly
def test_show_folder_in_sandbox_run_is_limited(tmp_path: Path, opened: list) -> None:
    fx = Fixture(tmp_path, sandbox=True)
    assert fx.run(TOOL_SHOW_FOLDER, path=str(fx.root)).ok
    for raw in (fx.drive, str(fx.other)):
        action = fx.registry.build_action("r", TOOL_SHOW_FOLDER, {"path": raw})
        with pytest.raises(PolicyDenied):
            fx.gate.authorize(action)


@winonly
def test_mock_mode_checks_but_opens_nothing(fx: Fixture, opened: list) -> None:
    ctx = fx.ctx.model_copy(update={"mode": "mock"})
    action = fx.registry.build_action("r", TOOL_SHOW_FOLDER, {"path": fx.tmp.drive})
    out = fx.registry.dispatch(action, fx.gate.authorize(action), ctx)
    assert out.ok and opened == []


# -- drive roots stay denied for every other tool ----------------------------------


@winonly
@pytest.mark.parametrize(
    "tool",
    [
        "files.list",
        "files.read_text",
        "files.write",
        "files.append",
        "files.create_file",
        "files.create_folder",
        "files.delete",
        "files.copy",
        "files.move",
        "files.rename",
        "files.search",
        "files.open",
        "command.run",
    ],
)
def test_other_tools_still_refuse_drive_roots(fx: Fixture, tool: str) -> None:
    risk = fx.gate._tool_risks[tool]
    for raw in (fx.drive, fx.tmp.drive):
        action = ActionRequest(run_id="r", tool=tool, risk_class=risk, args={}, paths=(raw,))
        decision = fx.gate.evaluate(action)
        assert decision.verdict is Verdict.DENY, (tool, raw)
        assert decision.reason in (HARD, INVALID)


@winonly
def test_list_and_read_text_end_to_end_refuse_drive_root(fx: Fixture) -> None:
    for tool in ("files.list", "files.read_text", "files.open"):
        with pytest.raises(PolicyDenied):
            fx.gate.authorize(fx.registry.build_action("r", tool, {"path": fx.drive}))


# -- text files in Notepad ------------------------------------------------------------


@winonly
@pytest.mark.parametrize(
    "name", ["main.py", "run.bat", "x.cmd", "s.ps1", "a.json", "n.log", "c.CPP"]
)
def test_files_open_shows_source_files_in_notepad_as_text(
    fx: Fixture, opened: list, name: str
) -> None:
    f = fx.root / name
    f.write_text("print(1)")
    out = fx.run(TOOL_FILES_OPEN, path=str(f))
    assert out.ok and out.data["kind"] == "text"
    assert opened == [("notepad", f)]  # never the file's own association


@winonly
def test_documents_keep_the_default_app(fx: Fixture, opened: list) -> None:
    f = fx.root / "a.txt"
    f.write_text("x")
    out = fx.run(TOOL_FILES_OPEN, path=str(f))
    assert out.data["kind"] == "file" and opened == [("default", f)]


@winonly
@pytest.mark.parametrize("name", ["a.exe", "a.dll", "a.msi", "a.lnk", "a.vbs", "a.reg", "a.scr"])
def test_binary_and_executable_types_stay_refused(fx: Fixture, opened: list, name: str) -> None:
    f = fx.root / name
    f.write_text("x")
    out = fx.run(TOOL_FILES_OPEN, path=str(f))
    assert not out.ok and out.error is not None and out.error.kind == "unsupported"
    assert opened == []


@winonly
def test_protected_names_stay_refused_even_with_a_text_suffix(fx: Fixture, opened: list) -> None:
    for name in (".env", "id_rsa", "token.key"):
        (fx.root / name).write_text("x")
        action = fx.registry.build_action("r", TOOL_FILES_OPEN, {"path": str(fx.root / name)})
        with pytest.raises(PolicyDenied):
            fx.gate.authorize(action)
    assert opened == []


def test_notepad_and_explorer_use_fixed_paths_and_one_argument(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr(system, "_launch", seen.append)
    monkeypatch.setattr(system, "_windows_dir", lambda: r"C:\Win")
    system.open_in_notepad(Path(r"E:\a b\main.py"))
    system.open_in_explorer(Path("E:\\"))
    assert seen == [
        [r"C:\Win\System32\notepad.exe", r"E:\a b\main.py"],
        [r"C:\Win\explorer.exe", "E:\\"],
    ]


def test_launch_never_uses_a_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_popen(argv: list[str], **kw: object) -> None:
        captured.update(argv=argv, **kw)

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    system._launch(["x.exe", "arg"])
    assert captured["shell"] is False and captured["argv"] == ["x.exe", "arg"]


# -- router ---------------------------------------------------------------------------


def _settings(tmp_path: Path, **kw: object) -> Settings:
    return Settings(allowed_roots=(tmp_path,), browser="managed", **kw)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("goal", "path"),
    [
        ("открой диск е", "E:\\"),
        ("открой диск E", "E:\\"),
        ("открой диск Е.", "E:\\"),
        ("open drive E", "E:\\"),
        ("open drive e", "E:\\"),
        ("открой диск с", "C:\\"),
        ("открой диск д", "D:\\"),
        ("открой диск дэ", "D:\\"),
        ("открой диск E:", "E:\\"),
        ("open E:\\", "E:\\"),
        ("open e:/", "E:\\"),
    ],
)
def test_router_drive_fast_path(tmp_path: Path, goal: str, path: str) -> None:
    decision = route(goal, _settings(tmp_path), "r")
    assert decision.kind is RouteKind.FAST_PATH, goal
    action = decision.action
    assert action is not None
    assert action.tool == TOOL_SHOW_FOLDER and action.risk_class is RiskClass.READ
    assert action.args == {"path": path}
    assert action.view_paths == (path,) and action.paths == ()


@pytest.mark.parametrize("goal", ["открой диск", "открой диск ы", "open drive ab", "открой диск 5"])
def test_router_drive_unsure_goes_to_model(tmp_path: Path, goal: str) -> None:
    assert route(goal, _settings(tmp_path), "r").kind is RouteKind.MODEL


def test_router_drive_is_off_in_a_sandbox_run(tmp_path: Path) -> None:
    sandbox = tmp_path / "sb"
    settings = Settings(allowed_roots=(sandbox,), sandbox_dir=sandbox, browser="managed")
    assert route("открой диск е", settings, "r").kind is RouteKind.MODEL


def test_router_localized_known_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    desktop = tmp_path / "OneDrive" / "Рабочий стол"
    docs = tmp_path / "Документы"
    monkeypatch.setattr(
        "deskpilot.router.known_folders", lambda: {"Desktop": desktop, "Documents": docs}
    )
    settings = Settings(allowed_roots=(desktop, docs), browser="managed")
    for goal, want in (
        ("открой рабочий стол", desktop),
        ("открой документы", docs),
        ("open desktop", desktop),
    ):
        decision = route(goal, settings, "r")
        assert decision.action is not None, goal
        assert decision.action.tool == TOOL_FILES_OPEN
        assert decision.action.args == {"path": str(want)}
    assert route("открой музыку", settings, "r").kind is RouteKind.MODEL  # not an allowed root


def test_router_folder_falls_back_to_leaf_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("deskpilot.router.known_folders", dict)
    downloads = tmp_path / "Downloads"
    settings = Settings(allowed_roots=(downloads,), browser="managed")
    decision = route("открой папку загрузки", settings, "r")
    assert decision.action is not None and decision.action.args == {"path": str(downloads)}


def test_router_source_file_path_goes_to_files_open(tmp_path: Path) -> None:
    decision = route("открой C:\\x\\main.py", _settings(tmp_path), "r")
    assert decision.action is not None and decision.action.tool == TOOL_FILES_OPEN
    assert route("открой C:\\x\\a.exe", _settings(tmp_path), "r").kind is RouteKind.MODEL


# -- default roots -----------------------------------------------------------------------


def test_default_roots_use_known_folders_and_classic_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / "Documents").mkdir(parents=True)
    redirected = tmp_path / "OneDrive" / "Рабочий стол"
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(
        "deskpilot.settings.known_folders",
        lambda: {"Desktop": redirected, "Documents": home / "Documents", "Music": redirected},
    )
    roots = Settings().allowed_roots
    assert roots == (redirected, home / "Documents")  # deduplicated; missing ~/Desktop dropped


def test_default_roots_drop_unusable_known_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = tmp_path / "Good"
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(
        "deskpilot.settings.known_folders",
        lambda: {
            "Desktop": Path("\\\\server\\share\\Desktop"),
            "Documents": Path(Path(tmp_path).anchor),
            "Music": good,
        },
    )
    assert Settings().allowed_roots == (good,)


@winonly
def test_default_roots_drop_a_known_folder_in_a_protected_zone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    windir = os.environ.get("WINDIR")
    if not windir:
        pytest.skip("no WINDIR")
    good = tmp_path / "Good"
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(
        "deskpilot.settings.known_folders",
        lambda: {"Desktop": Path(windir) / "System32", "Music": good},
    )
    assert Settings().allowed_roots == (good,)


def test_default_roots_fall_back_when_the_api_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr("deskpilot.settings.known_folders", dict)
    names = [r.name for r in Settings().allowed_roots]
    assert names == ["Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos"]


def test_saved_allowed_roots_are_respected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("deskpilot.settings.known_folders", lambda: {"Desktop": tmp_path / "D"})
    only = tmp_path / "mine"
    assert Settings(allowed_roots=(only,)).allowed_roots == (only,)


def test_known_folders_failure_is_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_guid: str) -> str:
        raise OSError("api down")

    monkeypatch.setattr("deskpilot.policy.paths._known_folder", boom)
    from deskpilot.settings import known_folders

    assert known_folders() == {}


@winonly
@pytest.mark.parametrize("name", ["a,b", "a=b"])
def test_view_refuses_names_explorer_would_split(fx: Fixture, name: str) -> None:
    folder = fx.other / name
    folder.mkdir()
    assert not fx.policy.check_view(str(folder)).ok


@winonly
def test_default_roots_never_become_the_home_folder_or_wider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, good = tmp_path / "home", tmp_path / "Good"
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(
        "deskpilot.settings.known_folders",
        lambda: {"Desktop": home, "Documents": tmp_path, "Videos": home / "AppData", "Music": good},
    )
    assert Settings().allowed_roots == (good,)
