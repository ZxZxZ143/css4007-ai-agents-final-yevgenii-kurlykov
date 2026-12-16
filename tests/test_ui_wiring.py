"""FX-07 wiring: speech gate, emergency stop, live settings, CLI overrides and `run_ui` order.

Everything is a fake: no microphone, no audio, no window, no global hotkey, no real settings.
"""

import io
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any

import pytest
from test_ui_app import FakeSession, NoTray
from test_ui_session import GOAL, make
from test_voice_wake import say

from deskpilot.cli import main
from deskpilot.policy import default_grants_path
from deskpilot.ui import app, protocol, tray, win32
from deskpilot.ui.protocol import ApprovalAsk, ApprovalDone, Speaking, SubmitGoal
from deskpilot.voice.tts import FakeSpeech

# ---- speech gate ----


class Mic:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def mute(self) -> None:
        self.calls.append("mute")

    def unmute(self) -> None:
        self.calls.append("unmute")


def gate(
    enabled: bool = True,
) -> tuple[app.SpeechGate, FakeSpeech, Mic, list[bool], list[str], list[int]]:
    engine, mic, heard, said, made = FakeSpeech(), Mic(), [], [], []

    def factory() -> FakeSpeech:
        made.append(1)
        return engine

    speech = app.SpeechGate(factory, enabled, said.append)
    speech.attach_mic(mic)
    speech.on_change = heard.append  # what AgentSession.set_speech does
    return speech, engine, mic, heard, said, made


def test_speech_mutes_the_wake_loop_in_exact_pairs_and_the_session_still_hears() -> None:
    speech, engine, mic, heard, _, _ = gate()
    speech.prepare()
    speech.speak("Готово", "ru")
    engine.set_speaking(True)
    engine.set_speaking(False)
    engine.set_speaking(True)
    engine.set_speaking(False)
    assert mic.calls == ["mute", "unmute"] * 2 and heard == [True, False, True, False]
    assert engine.spoken == [("Готово", "ru")]


def test_a_repeated_start_or_end_is_not_counted_twice() -> None:
    speech, _, mic, heard, _, _ = gate()
    speech.prepare()
    on_change = speech._engine.on_change  # type: ignore[union-attr]
    for state in (True, True, False, False):
        on_change(state)
    assert mic.calls == ["mute", "unmute"] and heard == [True, False]


def test_switching_speech_off_in_the_middle_of_a_sentence_unmutes_once() -> None:
    speech, engine, mic, heard, _, _ = gate()
    speech.prepare()
    engine.set_speaking(True)
    speech.set_enabled(False)
    assert engine.stops == 1 and mic.calls == ["mute", "unmute"] and heard == [True, False]
    speech.speak("ignored", "ru")
    assert engine.spoken == []
    engine.set_speaking(False)  # the late "ended" report of the engine changes nothing
    assert mic.calls == ["mute", "unmute"]
    speech.set_enabled(True)
    speech.speak("again", "ru")
    assert engine.spoken == [("again", "ru")]


def test_an_engine_that_never_reports_the_end_is_settled_by_stop() -> None:
    speech, engine, mic, heard, _, _ = gate()
    speech.prepare()
    engine.on_change(True)  # type: ignore[misc]
    engine.stop = lambda: None  # type: ignore[method-assign]  # a stuck backend says nothing
    speech.stop()
    assert mic.calls == ["mute", "unmute"] and heard == [True, False]


def test_close_in_the_middle_of_a_sentence_unmutes_the_microphone_that_was_muted() -> None:
    speech, engine, mic, heard, _, _ = gate()
    speech.prepare()
    engine.set_speaking(True)
    speech.attach_mic(Mic())  # the session was swapped or the controller replaced meanwhile
    speech.close()
    assert engine.closed and mic.calls == ["mute", "unmute"] and heard == [True, False]
    speech.speak("late", "ru")
    assert engine.spoken == []
    speech.close()  # idempotent
    assert mic.calls == ["mute", "unmute"]


def test_a_new_session_takes_over_on_change_while_the_engine_keeps_its_own() -> None:
    speech, engine, mic, old, _, _ = gate()
    speech.prepare()
    new: list[bool] = []
    speech.on_change = new.append  # SessionHolder._swap: the fresh session calls set_speech
    engine.set_speaking(True)
    speech.stop()  # the old session's close stops the speech
    assert old == [] and new == [True, False] and mic.calls == ["mute", "unmute"]


def test_a_failing_session_callback_does_not_unbalance_the_pair() -> None:
    speech, engine, mic, _, _, _ = gate()
    speech.prepare()

    def boom(active: bool) -> None:
        raise RuntimeError("ui is gone")

    speech.on_change = boom
    engine.set_speaking(True)
    engine.set_speaking(False)
    assert mic.calls == ["mute", "unmute"]


def test_the_engine_is_created_only_when_speech_is_on_and_a_failure_is_one_message() -> None:
    speech, _, _, _, said, made = gate(enabled=False)
    speech.prepare()
    speech.speak("quiet", "ru")
    assert made == [] and said == []

    said2: list[str] = []

    def broken() -> FakeSpeech:
        raise OSError("no voices")

    failing = app.SpeechGate(broken, True, said2.append)
    failing.prepare()
    failing.speak("one", "ru")
    failing.speak("two", "ru")
    failing.stop()
    failing.close()
    assert len(said2) == 1 and "только текстом" in said2[0] and "no voices" not in said2[0]
    assert not failing.speaking


def test_windows_speech_is_refused_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(win32, "IS_WINDOWS", False)
    said: list[str] = []
    speech = app.SpeechGate.windows(True, said.append)
    speech.prepare()
    assert len(said) == 1


# ---- emergency stop ----


def test_emergency_stop_runs_every_step_even_when_one_fails() -> None:
    log: list[str] = []

    class Voice:
        def cancel(self) -> None:
            log.append("capture.cancel")
            raise RuntimeError("device")

    class Speech(FakeSpeech):
        def stop(self) -> None:
            log.append("speech.stop")

    class Session(FakeSession):
        def handle(self, command: protocol.UiCommand) -> None:
            log.append(type(command).__name__)

    app.EmergencyStop(Session(), Voice(), Speech())()  # type: ignore[arg-type]
    assert log == ["speech.stop", "capture.cancel", "Stop"]


def test_emergency_stop_from_another_thread_denies_the_waiting_approval(tmp_path: Path) -> None:
    session, sink, root = make(tmp_path)
    speech = FakeSpeech()
    stop = app.EmergencyStop(session, None, speech)
    session.handle(SubmitGoal(text=GOAL))
    sink.wait(ApprovalAsk)
    threading.Thread(target=stop).start()
    done = sink.wait(ApprovalDone)
    assert not done.approved and done.reason == "stopped"
    assert (root / "a.txt").exists() and speech.stops >= 1
    session.close()


def test_the_stop_hotkey_is_a_second_listener_with_its_own_id() -> None:
    assert app.STOP_HOTKEY_ID != 0x4450
    assert win32.parse_hotkey(app.DEFAULT_STOP_HOTKEY) != win32.parse_hotkey(app.DEFAULT_HOTKEY)


# ---- live settings ----


def values(**kw: Any) -> protocol.SettingsValues:
    base: dict[str, Any] = {
        "language": "ru",
        "model_id": "m",
        "strong_model_id": "s",
        "approvals_modify": "text",
        "approvals_dangerous": "text",
        "hotkey": "ctrl+alt+d",
        "stop_hotkey": "ctrl+alt+x",
        "command_timeout_s": 30,
        "wake_enabled": True,
        "wake_phrase": " Джарвис ",
        "speech_enabled": False,
    }
    return protocol.SettingsValues(**{**base, **kw})


def test_live_settings_apply_the_phrase_and_the_speech_switch() -> None:
    speech, engine, _, _, _, _ = gate()
    speech.prepare()
    calls: list[tuple[bool, str]] = []
    voice = types.SimpleNamespace(
        configure_wake=lambda on, phrase: calls.append((on, phrase)),
        set_auto_submit=lambda value: None,
    )
    app.LiveSettings(voice, speech).apply(values())  # type: ignore[arg-type]
    speech.speak("quiet", "ru")
    assert calls == [(True, "Джарвис")] and engine.spoken == [] and engine.stops == 1
    app.LiveSettings(voice, speech).apply(values(speech_enabled=True, wake_enabled=False))  # type: ignore[arg-type]
    speech.speak("loud", "ru")
    assert calls[-1] == (False, "Джарвис") and engine.spoken == [("loud", "ru")]


def test_live_settings_work_without_voice_or_speech() -> None:
    app.LiveSettings(None, None).apply(values())


def test_the_island_page_cannot_save_settings_or_edit_grants() -> None:
    bridge = app.Bridge(FakeSession(), app.EventPump(), types.SimpleNamespace())  # type: ignore[arg-type]
    for command in (
        {"type": "save_settings", "values": values().model_dump()},
        {"type": "remove_grant", "grant_id": "abc"},
        {"type": "clear_grants"},
    ):
        assert bridge.send(command) == "invalid command"


# ---- the controller changes its wake options at run time ----


def test_configure_wake_changes_the_phrase_stops_and_restarts() -> None:
    pytest.importorskip("numpy")
    from test_voice_wake_controller import Rig

    r = Rig()
    try:
        r.ready()
        r.controller.configure_wake(True, "сервис")
        r.wait_for(lambda: r.room.open_now == 1 and any("сервис" in m for m in r.messages()))
        r.room.play(say("джарвис", "открой", "блокнот"))  # the old phrase no longer wakes it
        r.wait_for(lambda: r.room.pending() == 0)
        time.sleep(0.2)
        assert r.goals() == []
        r.room.play(say("сервис", "открой", "блокнот"))
        r.wait_for(lambda: r.goals())
        assert r.goals() == ["открой блокнот"]
        r.controller.configure_wake(False, "сервис")
        assert r.room.open_now == 0 and not any(
            t.name == "deskpilot-wake" for t in threading.enumerate()
        )
        r.controller.configure_wake(True, "джарвис")
        r.wait_for(lambda: r.room.open_now == 1)
    finally:
        r.close()
    assert r.room.open_now == 0


# ---- CLI ----


def run_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *argv: str, settings: str = ""
) -> dict[str, Any]:
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    config = tmp_path / "settings.toml"
    config.write_text(settings, encoding="utf-8")
    monkeypatch.setattr(app, "webview_available", lambda: True)
    seen: dict[str, Any] = {}

    def fake_run_ui(factory: Any, **kwargs: Any) -> int:
        seen.update(kwargs, factory=factory)
        return 0

    monkeypatch.setattr(app, "run_ui", fake_run_ui)
    assert main(["ui", "--mock", "--settings", str(config), *argv]) == 0
    return seen


def test_defaults_listening_off_speech_on_and_a_second_hotkey(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen = run_cli(monkeypatch, tmp_path)
    assert seen["voice"].wake_enabled is False and seen["voice"].wake_phrase == "Джарвис"
    assert seen["speech"]._enabled is True
    assert seen["hotkey_spec"] == "ctrl+shift+space"
    assert seen["stop_hotkey_spec"] == "ctrl+shift+backspace"


def test_saved_settings_turn_the_phrase_on_and_the_flags_override_for_one_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    saved = 'wake_enabled = true\nwake_phrase = "Компьютер"\nspeech_enabled = false\n'
    seen = run_cli(monkeypatch, tmp_path, settings=saved)
    assert seen["voice"].wake_enabled is True and seen["voice"].wake_phrase == "Компьютер"
    assert seen["speech"]._enabled is False
    seen = run_cli(monkeypatch, tmp_path, "--no-wake", "--speech", settings=saved)
    assert seen["voice"].wake_enabled is False and seen["speech"]._enabled is True
    seen = run_cli(monkeypatch, tmp_path, "--wake", "--no-speech")
    assert seen["voice"].wake_enabled is True and seen["speech"]._enabled is False


def test_saved_stop_hotkey_and_the_option(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "ui.toml").write_text('stop_hotkey = "ctrl+alt+x"\n', encoding="utf-8")
    assert run_cli(monkeypatch, tmp_path)["stop_hotkey_spec"] == "ctrl+alt+x"
    seen = run_cli(monkeypatch, tmp_path, "--stop-hotkey", "ctrl+alt+z")
    assert seen["stop_hotkey_spec"] == "ctrl+alt+z"


def test_equal_or_bad_hotkeys_are_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(app, "webview_available", lambda: True)
    monkeypatch.setattr(app, "run_ui", lambda *a, **k: pytest.fail("must not start"))
    for argv in (["--stop-hotkey", "ctrl+shift+space"], ["--stop-hotkey", "banana"]):
        out = io.StringIO()
        assert main(["ui", "--mock", *argv], stdout=out) == 2
        assert "hotkey" in out.getvalue().lower()


def test_only_real_mode_passes_the_grants_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run_cli(monkeypatch, tmp_path)  # sets APPDATA
    created: list[dict[str, Any]] = []

    class WithGrants(FakeSession):
        def __init__(self, settings: object, *, grants_path: Path | None = None, **kw: Any) -> None:
            super().__init__()
            created.append({"grants_path": grants_path, **kw})

    factories: list[Any] = []
    monkeypatch.setattr(app, "run_ui", lambda f, **k: factories.append(f) or 0)
    module = types.ModuleType("deskpilot.ui.session")
    module.AgentSession = WithGrants  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "deskpilot.ui.session", module)
    for argv in (["ui", "--no-cache"], ["ui", "--no-cache", "--mock"]):
        assert main(argv) == 0
        factories[-1]([].append)
    assert created[0]["grants_path"] == default_grants_path()
    assert created[1]["grants_path"] is None  # the mock desktop never uses real rules


# ---- run_ui ----


class Harness:
    """Fake webview, window shell, hotkeys, tray and voice controller; one shared event log."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.log: list[str] = []
        self.listeners: list[tuple[str, Any, int]] = []
        self.native = NoTray()
        self.saved: list[Any] = []
        log = self.log
        outer = self

        class Handlers:
            def __iadd__(self, handler: Any) -> "Handlers":
                return self

        class Window:
            events = types.SimpleNamespace(
                shown=types.SimpleNamespace(wait=lambda t: None), closed=Handlers()
            )

            def destroy(self) -> None:
                log.append("windows.close")

        class Listener:
            def __init__(self, spec: str, cb: Any, hotkey_id: int = 0x4450) -> None:
                self.spec, self.cb, self.id = spec, cb, hotkey_id
                outer.listeners.append((spec, cb, hotkey_id))
                self.taken = spec == "ctrl+alt+x" and outer.stop_taken

            def start(self) -> bool:
                log.append(f"hotkey.start {self.spec}")
                return not self.taken

            def stop(self) -> None:
                log.append(f"hotkey.stop {self.spec}")

        class Controller:
            def __init__(self, host: Any, sink: Any, options: Any) -> None:
                self.options = options

            def announce(self) -> None:
                log.append("voice.announce")

            def start_wake(self) -> None:
                log.append("voice.start_wake")

            def configure_wake(self, enabled: bool, phrase: str) -> None:
                log.append(f"voice.configure {enabled} {phrase}")

            def set_auto_submit(self, value: bool) -> None: ...

            def cancel(self) -> None:
                log.append("voice.cancel")

            def mute(self) -> None:
                log.append("voice.mute")

            def unmute(self) -> None:
                log.append("voice.unmute")

            def handle(self, command: Any) -> None: ...

            def close(self, timeout_s: float = 5.0) -> None:
                log.append("voice.close")

        class Native(NoTray):
            def start(self, on_click: Any, on_menu: Any) -> bool:
                outer.on_menu = on_menu
                return True

            def stop(self) -> None:
                log.append("tray.stop")

        class SettingsWindowSpy:
            def __init__(self, service: Any, on_saved: Any) -> None:
                outer.saved.append(on_saved)

            def open(self) -> None: ...

            def close(self) -> None:
                log.append("settings.close")

        fake = types.ModuleType("webview")
        fake.create_window = lambda *a, **k: Window()  # type: ignore[attr-defined]
        fake.start = lambda boot: (boot(), outer.during())  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "webview", fake)
        monkeypatch.setattr(app.WindowShell, "setup", lambda self: log.append("window.setup"))
        monkeypatch.setattr(win32, "HotkeyListener", Listener)
        monkeypatch.setattr(tray, "Win32Tray", Native)
        import deskpilot.ui.settings_window as settings_window
        import deskpilot.voice.controller as controller_module

        monkeypatch.setattr(controller_module, "VoiceController", Controller)
        monkeypatch.setattr(settings_window, "SettingsWindow", SettingsWindowSpy)
        self.stop_taken = False
        self.on_menu: Any = None
        self.during: Any = lambda: None  # runs while the window is open, before the shutdown


class Recording(FakeSession):
    def __init__(self, log: list[str]) -> None:
        super().__init__()
        self.log = log
        self.speech: Any = None

    def set_speech(self, speech: Any) -> None:
        self.speech = speech

    def start(self) -> None:
        self.log.append("session.start")

    def handle(self, command: protocol.UiCommand) -> None:
        self.log.append(f"session.{type(command).__name__}")

    def close(self, timeout_s: float = 5.0) -> None:
        self.log.append("session.close")


def run(
    monkeypatch: pytest.MonkeyPatch,
    *,
    wake: bool = True,
    stop_taken: bool = False,
    during: Any = None,
) -> tuple[Harness, FakeSpeech, Recording, app.SpeechGate]:
    from deskpilot.voice.controller import VoiceOptions

    h = Harness(monkeypatch)
    h.stop_taken = stop_taken
    if during is not None:
        h.during = lambda: during(h, engine, gate_)
    engine = FakeSpeech()
    engine.close = lambda: h.log.append("speech.close")  # type: ignore[method-assign]
    gate_ = app.SpeechGate(lambda: engine, True, h.log.append)
    session = Recording(h.log)
    app.run_ui(
        lambda sink: session,
        hotkey_spec="ctrl+alt+d",
        stop_hotkey_spec="ctrl+alt+x",
        settings_service=object(),  # type: ignore[arg-type]
        voice=VoiceOptions(wake_enabled=wake),
        speech=gate_,
    )
    return h, engine, session, gate_


def test_run_ui_starts_the_wake_loop_after_the_window_is_ready_and_shuts_down_in_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h, _, session, _ = run(monkeypatch)
    log = h.log
    assert log.index("window.setup") < log.index("voice.announce") < log.index("voice.start_wake")
    assert log.index("session.start") < log.index("voice.start_wake")
    shutdown = ("voice.close", "speech.close", "session.close", "tray.stop", "hotkey.stop")
    assert [e for e in log if e.startswith(shutdown)] == [
        "voice.close",
        "speech.close",
        "session.close",
        "tray.stop",
        "hotkey.stop ctrl+alt+d",
        "hotkey.stop ctrl+alt+x",
    ]
    assert session.speech is not None  # the holder gave the session the gate


def test_two_global_hotkeys_with_different_ids_and_a_taken_stop_key_is_only_a_message(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    h, _, _, _ = run(monkeypatch, stop_taken=True)
    assert [(s, i) for s, _, i in h.listeners] == [("ctrl+alt+d", 0x4450), ("ctrl+alt+x", 0x4451)]
    out = capsys.readouterr().out
    assert "ctrl+alt+x" in out and "--stop-hotkey" in out
    assert "voice.start_wake" in h.log and "session.close" in h.log  # the program went on


def test_the_stop_hotkey_and_the_tray_item_stop_everything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[Any] = []

    def during(h: Harness, engine: FakeSpeech, gate_: app.SpeechGate) -> None:
        engine.set_speaking(True)
        h.listeners[1][1]()  # the hotkey thread calls the callback
        seen.append((list(h.log), engine.stops, gate_.speaking))
        h.log.clear()
        h.on_menu(tray.MENU_STOP)
        deadline = time.monotonic() + 5
        while "session.Stop" not in h.log and time.monotonic() < deadline:
            time.sleep(0.01)
        seen.append((list(h.log), engine.stops, gate_.speaking))

    run(monkeypatch, during=during)
    # the speech was cut, the microphone unmuted, the capture cancelled, the run stopped
    assert seen[0][0][-4:] == ["voice.mute", "voice.unmute", "voice.cancel", "session.Stop"]
    assert seen[0][1:] == (1, False)
    assert seen[1][0] == ["voice.cancel", "session.Stop"] and seen[1][1] == 2


def test_saving_settings_reaches_the_wake_loop_and_the_speech_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[Any] = []

    def during(h: Harness, engine: FakeSpeech, gate_: app.SpeechGate) -> None:
        engine.set_speaking(True)
        h.log.clear()
        h.saved[0](values(speech_enabled=False))
        gate_.speak("quiet", "ru")
        seen.extend([list(h.log), engine.stops, engine.spoken])

    run(monkeypatch, during=during)
    assert seen == [["voice.unmute", "voice.configure True Джарвис"], 1, []]


def test_without_the_voice_options_nothing_listens(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness(monkeypatch)
    app.run_ui(
        lambda sink: Recording(h.log), hotkey_spec="ctrl+alt+d", stop_hotkey_spec="ctrl+alt+x"
    )
    assert not any(e.startswith("voice.") for e in h.log)
    assert "session.close" in h.log


def test_speech_event_reaches_the_page_through_the_session_swap(tmp_path: Path) -> None:
    session, sink, _ = make(tmp_path)
    engine = FakeSpeech()
    speech = app.SpeechGate(lambda: engine, True, print)
    speech.prepare()
    session.set_speech(speech)  # what SessionHolder does for every session it makes
    engine.set_speaking(True)
    engine.set_speaking(False)
    assert [e.active for e in sink.of(Speaking)] == [True, False]
    session.close()


# ---- round 2: ordering and stale loops ----


def test_mute_and_unmute_cannot_be_reordered_across_threads() -> None:
    speech, engine, _, heard, _, _ = gate()
    speech.prepare()
    in_mute, release = threading.Event(), threading.Event()
    calls: list[str] = []

    class SlowMic:
        def mute(self) -> None:
            in_mute.set()
            release.wait(5)
            calls.append("mute")

        def unmute(self) -> None:
            calls.append("unmute")

    speech.attach_mic(SlowMic())
    starter = threading.Thread(target=lambda: engine.set_speaking(True))
    starter.start()
    assert in_mute.wait(5)
    stopper = threading.Thread(target=speech.stop)  # another thread ends the speech meanwhile
    stopper.start()
    stopper.join(1)
    assert not stopper.is_alive()  # it never waits for the slow microphone
    release.set()
    starter.join(5)
    assert calls == ["mute", "unmute"] and heard == [True, False]


def test_a_session_callback_that_stops_the_speech_does_not_deadlock() -> None:
    speech, engine, mic, _, _, _ = gate()
    speech.prepare()
    speech.on_change = lambda active: speech.stop() if active else None
    worker = threading.Thread(target=lambda: engine.set_speaking(True))
    worker.start()
    worker.join(5)
    assert not worker.is_alive() and mic.calls == ["mute", "unmute"]


def test_a_stale_loading_wake_thread_cannot_publish_the_old_phrase() -> None:
    pytest.importorskip("numpy")
    from test_voice_wake import FakeStream
    from test_voice_wake_controller import Rig

    gate_open = threading.Event()
    first = threading.Event()

    def slow_stream() -> Any:
        if not first.is_set():
            first.set()
            gate_open.wait(5)  # the first (old) loop is still loading its models
        return FakeStream()

    r = Rig(make_streaming=slow_stream)
    try:
        r.controller.start_wake()
        assert first.wait(5)
        r.controller.configure_wake(True, "сервис", timeout_s=0.05)  # the join times out
        gate_open.set()
        r.wait_for(lambda: r.room.open_now == 1 and any("сервис" in m for m in r.messages()))
        r.room.play(say("джарвис", "открой", "блокнот"))
        r.wait_for(lambda: r.room.pending() == 0)
        time.sleep(0.2)
        assert r.goals() == []
        r.room.play(say("сервис", "открой", "блокнот"))
        r.wait_for(lambda: r.goals())
    finally:
        gate_open.set()
        r.close()
