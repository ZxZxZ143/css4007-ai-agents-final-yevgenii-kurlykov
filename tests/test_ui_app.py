import io
import json
import re
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from deskpilot.cli import main
from deskpilot.ui import app, protocol, tray, win32

EVIL = 'x"); alert(1); //</script><img src=x onerror=alert(2)>' + chr(0x2028)


class FakeSession:
    busy = False

    def __init__(self, fail: bool = False) -> None:
        self.commands: list[protocol.UiCommand] = []
        self.fail = fail

    def start(self) -> None: ...

    def handle(self, command: protocol.UiCommand) -> None:
        if self.fail:
            raise RuntimeError("boom with secrets")
        self.commands.append(command)

    def close(self, timeout_s: float = 5.0) -> None: ...


class FakeShell:
    def __init__(self) -> None:
        self.scripts: list[str] = []
        self.boxes: list[tuple[win32.IslandBox, str]] = []
        self.activated = 0

    def evaluate_js(self, script: str) -> object:
        self.scripts.append(script)
        return None

    def apply_box(self, box: win32.IslandBox, state: str) -> None:
        self.boxes.append((box, state))

    def activate(self) -> None:
        self.activated += 1


def progress(step: int = 0, text: str = "") -> protocol.Progress:
    return protocol.Progress(run_id="r", step=step, tool="files.list", status="ok", text=text)


def make_bridge(session: FakeSession | None = None) -> tuple[app.Bridge, FakeSession, FakeShell]:
    session, shell = session or FakeSession(), FakeShell()
    return app.Bridge(session, app.EventPump(), shell), session, shell


# ---- event -> page ----


def test_event_script_passes_json_as_a_single_argument() -> None:
    event = protocol.RunOutcome(
        run_id="r", outcome="completed", stop_reason="done", report=EVIL, steps=1
    )
    script = app.event_script(event)
    match = re.fullmatch(r"window\.deskpilot\.onEvent\(JSON\.parse\((.*)\)\)", script, re.DOTALL)
    assert match, script
    literal = match.group(1)
    assert json.loads(json.loads(literal)) == json.loads(protocol.event_json(event))
    assert script.isascii() and "\n" not in script  # U+2028 and friends arrive escaped
    assert script.count("alert(1)") == 1  # only inside the escaped JSON string literal


def test_events_wait_until_the_page_is_ready_and_keep_order() -> None:
    pump, shell = app.EventPump(), FakeShell()
    pump.push(progress(0))
    pump.push(progress(1))
    assert shell.scripts == []
    pump.attach(shell.evaluate_js)
    pump.push(progress(2))
    steps = [
        json.loads(json.loads(re.search(r"parse\((.*)\)\)$", s).group(1)))["step"]  # type: ignore[union-attr]
        for s in shell.scripts
    ]
    assert steps == [0, 1, 2]


def test_queue_before_page_load_is_bounded() -> None:
    pump, shell = app.EventPump(), FakeShell()
    for i in range(app._QUEUE_MAX + 50):
        pump.push(progress(i))
    pump.attach(shell.evaluate_js)
    assert len(shell.scripts) == app._QUEUE_MAX


def test_failed_script_stays_at_the_head_and_is_retried() -> None:
    pump = app.EventPump()
    calls: list[str] = []
    broken = [True]

    def flaky(script: str) -> None:
        calls.append(script)
        if broken[0]:
            raise RuntimeError("transient")

    pump.attach(flaky)
    pump.push(progress(1))
    pump.push(progress(2))  # the pump is not detached: it retries the head first
    broken[0] = False
    pump.push(progress(3))
    assert len(calls) == 5 and calls[0] == calls[1] == calls[2]
    pump.attach(flaky)
    assert len(calls) == 5  # nothing left


def test_page_ready_retries_after_a_failure() -> None:
    pump, shell = app.EventPump(), FakeShell()
    pump.attach(lambda s: (_ for _ in ()).throw(RuntimeError("x")))
    pump.push(progress())
    pump.attach(shell.evaluate_js)
    assert len(shell.scripts) == 1


def test_detached_pump_queues_instead_of_evaluating() -> None:
    pump, shell = app.EventPump(), FakeShell()
    pump.attach(shell.evaluate_js)
    pump.detach()
    pump.push(progress())
    assert shell.scripts == []


# ---- js_api bridge ----


def test_bridge_exposes_only_the_ui_api() -> None:
    bridge, _, _ = make_bridge()
    public = {name for name in dir(bridge) if not name.startswith("_")}
    assert public == {"send", "report_box", "page_ready", "activate"}


def test_send_forwards_a_valid_command() -> None:
    bridge, session, _ = make_bridge()
    assert bridge.send({"type": "submit_goal", "text": "list files"}) == ""
    assert bridge.send({"type": "approve", "approval_id": "a1"}) == ""
    assert session.commands == [
        protocol.SubmitGoal(text="list files"),
        protocol.Approve(approval_id="a1"),
    ]


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "approve",
        {"type": "approve"},
        {"type": "approve", "approval_id": ""},
        {"type": "submit_goal", "text": ""},
        {"type": "submit_goal", "text": "x" * (protocol.GOAL_MAX + 1)},
        {"type": "shell", "cmd": "calc"},
        {"type": "stop", "extra": 1},
    ],
)
def test_send_rejects_invalid_input_without_raising(bad: Any) -> None:
    bridge, session, _ = make_bridge()
    assert bridge.send(bad) == "invalid command"
    assert session.commands == []


def test_send_hides_session_failures_from_the_page() -> None:
    bridge, _, _ = make_bridge(FakeSession(fail=True))
    assert bridge.send({"type": "stop"}) == "command failed"


def test_report_box_applies_the_region() -> None:
    bridge, _, shell = make_bridge()
    assert bridge.report_box(187, 12, 126, 36, 18, "idle") == ""
    assert shell.boxes == [(win32.IslandBox(187.0, 12.0, 126.0, 36.0, 18.0), "idle")]


@pytest.mark.parametrize(
    "args",
    [
        ("a", 12, 126, 36, 18, "idle"),
        (1, 2, 3, 4, 5, "unknown"),
        (True, 2, 3, 4, 5, "chat"),
        (None, 2, 3, 4, 5, "chat"),
    ],
)
def test_report_box_rejects_bad_values(args: tuple[Any, ...]) -> None:
    bridge, _, shell = make_bridge()
    assert bridge.report_box(*args) == "invalid box"
    assert shell.boxes == []


def test_page_ready_flushes_queued_events_and_activate_reaches_the_shell() -> None:
    session, shell = FakeSession(), FakeShell()
    pump = app.EventPump()
    bridge = app.Bridge(session, pump, shell)
    pump.push(progress())
    assert shell.scripts == []
    assert bridge.page_ready() == ""
    assert len(shell.scripts) == 1
    assert bridge.activate() == "" and shell.activated == 1


# ---- smoke session ----


def test_scripted_session_plays_the_documented_sequence() -> None:
    seen: list[protocol.UiEvent] = []
    session = app.ScriptedSession(seen.append)
    session.start()
    session.close()  # releases the approval wait at once
    session.play(lambda _s: None)
    assert [e.type for e in seen] == [
        "ready",
        "run_started",
        "progress",
        "progress",
        "progress",
        "question_request",
        "question_resolved",
        "say",
        "approval_request",
        "approval_resolved",
        "progress",
        "outcome",
    ]
    resolved = next(e for e in seen if isinstance(e, protocol.ApprovalDone))
    assert resolved.approved is False


# ---- CLI ----


def test_ui_help_works_without_pywebview(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "webview", None)  # import would fail
    with pytest.raises(SystemExit) as exit_info:
        main(["ui", "--help"])
    assert exit_info.value.code == 0


def test_ui_options_mirror_run(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["ui", "--help"])
    text = capsys.readouterr().out
    for flag in (
        "--mock",
        "--sandbox",
        "--web-fixtures",
        "--no-cache",
        "--settings",
        "--new-session",
        "--model",
        "--strong-model",
    ):
        assert flag in text
    assert "--smoke" not in text  # dev option stays hidden


def test_ui_without_the_extra_prints_the_hint_and_exits_2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "webview", None)
    out = io.StringIO()
    assert main(["ui", "--mock"], stdout=out) == 2
    assert "uv sync --extra ui" in out.getvalue()


def test_ui_launches_the_window_with_a_lazy_agent_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(app, "webview_available", lambda: True)
    launched: dict[str, Any] = {}

    def fake_run_ui(
        factory: app.SessionFactory,
        *,
        smoke: float | None = None,
        hotkey_spec: str,
        **_: Any,
    ) -> int:
        launched.update(factory=factory, smoke=smoke, hotkey=hotkey_spec)
        return 0

    monkeypatch.setattr(app, "run_ui", fake_run_ui)
    created: dict[str, Any] = {}

    class RecordingSession(FakeSession):
        def __init__(self, settings: object, **kwargs: Any) -> None:
            super().__init__()
            created.update(kwargs, settings=settings)

    module = types.ModuleType("deskpilot.ui.session")
    module.AgentSession = RecordingSession  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "deskpilot.ui.session", module)

    sandbox = tmp_path / "box"
    sandbox.mkdir()
    code = main(["ui", "--mock", "--sandbox", str(sandbox), "--no-cache", "--smoke", "3"])
    assert code == 0 and launched["smoke"] == 3.0
    assert launched["hotkey"] == "ctrl+shift+space"
    sink = [].append
    launched["factory"](sink)
    assert created["mode"] == "mock" and created["use_cache"] is False
    assert created["sink"] is sink and created["web"] is None and created["kept"] == []
    assert created["settings"].sandbox_dir == sandbox.resolve()


def test_hotkey_option_is_passed_and_validated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(app, "webview_available", lambda: True)
    seen: list[str] = []
    monkeypatch.setattr(
        app, "run_ui", lambda f, *, smoke=None, hotkey_spec, **_: seen.append(hotkey_spec) or 0
    )
    assert main(["ui", "--mock", "--hotkey", "ctrl+alt+d"]) == 0 and seen == ["ctrl+alt+d"]
    out = io.StringIO()
    assert main(["ui", "--mock", "--hotkey", "banana"], stdout=out) == 2
    assert "hotkey" in out.getvalue() and seen == ["ctrl+alt+d"]


class NoTray:
    def start(self, on_click: Any, on_menu: Any) -> bool:
        return True

    def stop(self) -> None: ...


class FakeEvents:
    def __init__(self) -> None:
        self.shown = types.SimpleNamespace(wait=lambda t: None)
        self.closed = []

    def __iadd__(self, handler: Any) -> "FakeEvents":
        self.closed.append(handler)
        return self


def _run_ui_with(monkeypatch: pytest.MonkeyPatch, setup: Any, hotkey_ok: bool) -> dict[str, Any]:
    state: dict[str, Any] = {"destroyed": 0, "closed": 0, "specs": []}

    class Window:
        events = types.SimpleNamespace(
            shown=types.SimpleNamespace(wait=lambda t: None), closed=FakeEvents()
        )

        def destroy(self) -> None:
            state["destroyed"] += 1

    class Listener:
        def __init__(self, spec: str, cb: Any, hotkey_id: int = 0) -> None:
            state["specs"].append(spec)

        def start(self) -> bool:
            return hotkey_ok

        def stop(self) -> None: ...

    fake = types.ModuleType("webview")
    fake.create_window = lambda *a, **k: Window()  # type: ignore[attr-defined]
    fake.start = lambda boot: boot()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "webview", fake)
    monkeypatch.setattr(app.WindowShell, "setup", setup)
    monkeypatch.setattr(win32, "HotkeyListener", Listener)
    monkeypatch.setattr(tray, "Win32Tray", NoTray)

    class Session(FakeSession):
        def close(self, timeout_s: float = 5.0) -> None:
            state["closed"] += 1

    app.run_ui(lambda sink: Session(), hotkey_spec="ctrl+alt+d", stop_hotkey_spec="ctrl+alt+x")
    return state


def test_boot_failure_destroys_the_window_and_closes_the_session(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(self: Any) -> None:
        raise RuntimeError("island window not found")

    state = _run_ui_with(monkeypatch, broken, hotkey_ok=True)
    assert state["destroyed"] == 1 and state["closed"] == 1
    assert "island window not found" not in capsys.readouterr().out


def test_failed_hotkey_registration_names_the_hotkey(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state = _run_ui_with(monkeypatch, lambda self: None, hotkey_ok=False)
    out = capsys.readouterr().out
    assert "ctrl+alt+d" in out and "--hotkey" in out
    assert "ctrl+alt+x" in out and "--stop-hotkey" in out  # a taken key never stops the program
    assert state["specs"] == ["ctrl+alt+d", "ctrl+alt+x"] and state["destroyed"] == 0


# ---- page hardening ----
_UI_FILES = [*app.UI_DIR.glob("*.js"), *app.UI_DIR.glob("*.html")]


def test_page_code_avoids_html_injection_and_dynamic_code() -> None:
    assert _UI_FILES
    banned = (
        "innerHTML",
        "insertAdjacentHTML",
        "outerHTML",
        "document.write",
        "eval(",
        "new Function",
    )
    for path in _UI_FILES:
        text = path.read_text(encoding="utf-8")
        assert not [b for b in banned if b in text], path.name


def test_key_handlers_never_mention_approval() -> None:
    js = (app.UI_DIR / "app.js").read_text(encoding="utf-8")
    for m in re.finditer(r'addEventListener\(\s*"key(?:down|up)"', js):
        end = js.find("});", m.start())
        block = js[m.start() : end if end > 0 else len(js)].lower()
        assert "approve" not in block and "deny" not in block


def test_csp_limits_sources_and_scripts_are_external() -> None:
    html = (app.UI_DIR / "index.html").read_text(encoding="utf-8")
    csp = re.search(r'Content-Security-Policy" content="([^"]+)"', html)
    assert csp
    assert "script-src 'self'" in csp.group(1) and "connect-src" not in csp.group(1)
    assert "default-src 'none'" in csp.group(1)
    assert not re.search(r"<script(?![^>]*src=)", html)
