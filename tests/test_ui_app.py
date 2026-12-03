import io
import json
import re
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from deskpilot.cli import main
from deskpilot.ui import app, protocol, win32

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


def test_push_after_window_closed_is_dropped_silently() -> None:
    pump = app.EventPump()
    calls: list[str] = []

    def dead(script: str) -> None:
        calls.append(script)
        raise RuntimeError("window destroyed")

    pump.attach(dead)
    pump.push(progress())
    pump.push(progress())
    assert len(calls) == 1  # detached after the first failure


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

    def fake_run_ui(factory: app.SessionFactory, *, smoke: float | None = None) -> int:
        launched.update(factory=factory, smoke=smoke)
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
    sink = [].append
    launched["factory"](sink)
    assert created["mode"] == "mock" and created["use_cache"] is False
    assert created["sink"] is sink and created["web"] is None and created["kept"] == []
    assert created["settings"].sandbox_dir == sandbox.resolve()
