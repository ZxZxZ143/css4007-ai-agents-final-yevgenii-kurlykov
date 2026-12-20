"""FX-11.1: the whole path of `deskpilot ui` with the wake phrase on, with fake devices.

Settings file -> CLI -> `run_ui` -> boot order -> real VoiceController on a fake room -> a goal
reaches the session. Also the island's wake switch and `deskpilot voice mic-check`. No window, no
microphone, no models, no network.
"""

import io
import sys
import time
import tomllib
import types
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from test_ui_app import FakeSession
from test_ui_wiring import Harness
from test_voice_wake import FakeStream, say
from test_voice_wake_controller import Room, RoomFinal

from deskpilot.cli import main
from deskpilot.ui import app, protocol
from deskpilot.ui import settings_window as settings_module
from deskpilot.ui.settings_window import SettingsService
from deskpilot.voice import audio, mic_check
from deskpilot.voice import controller as controller_module
from deskpilot.voice.audio import SAMPLE_RATE, ArraySource
from deskpilot.voice.controller import VoiceController, VoiceOptions

SETTINGS = 'wake_enabled = true\nwake_phrase = "Джарвис"\nlanguage = "ru"\nmodel_id = "keep-me"\n'


class Sessions(FakeSession):
    """Stands in for AgentSession: records what reaches the agent."""

    made: list["Sessions"] = []

    def __init__(self, *a: Any, **k: Any) -> None:
        super().__init__()
        Sessions.made.append(self)

    def set_speech(self, speech: Any) -> None: ...


class Pages:
    """Everything the island page and the settings page would have been shown."""

    def __init__(self) -> None:
        self.events: list[Any] = []
        self.settings_events: list[Any] = []

    def wake_states(self) -> list[str]:
        return [e.state for e in self.events if isinstance(e, protocol.WakeState)]


class Rig:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *argv: str) -> None:
        self.tmp = tmp_path
        self.config = tmp_path / "settings.toml"
        self.config.write_text(SETTINGS, encoding="utf-8")
        monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
        monkeypatch.setattr(app, "webview_available", lambda: True)
        monkeypatch.setattr(settings_module, "voice_note", lambda: "")
        Sessions.made = []
        module = types.ModuleType("deskpilot.ui.session")
        module.AgentSession = Sessions  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "deskpilot.ui.session", module)
        self.harness = Harness(monkeypatch)
        self.room, self.pages = Room(), Pages()
        self.final = RoomFinal()
        self.bridge: Any = None
        room, final, pages = self.room, self.final, self.pages

        class Real(VoiceController):
            def __init__(self, host: Any, sink: Any, options: Any) -> None:
                def both(event: Any) -> None:
                    pages.events.append(event)
                    sink(event)

                super().__init__(
                    host,
                    both,
                    options,
                    make_source=room.source,
                    make_streaming=FakeStream,
                    make_final=lambda: final,
                )

        class SettingsSpy:
            def __init__(self, service: Any, on_saved: Any) -> None: ...

            def open(self) -> None: ...

            def close(self) -> None: ...

            def notify(self, event: Any) -> None:
                pages.settings_events.append(event)

        monkeypatch.setattr(controller_module, "VoiceController", Real)
        monkeypatch.setattr(settings_module, "SettingsWindow", SettingsSpy)
        webview = sys.modules["webview"]
        fake_create = webview.create_window

        def create(*a: Any, **k: Any) -> Any:
            self.bridge = k["js_api"]
            return fake_create(*a, **k)

        webview.create_window = create  # type: ignore[attr-defined]
        self.argv = ["ui", "--mock", "--no-speech", "--settings", str(self.config), *argv]

    def wait_for(self, condition: Any, timeout_s: float = 10.0) -> None:
        end = time.monotonic() + timeout_s
        while not condition():
            assert time.monotonic() < end, "timed out"
            time.sleep(0.005)

    def run(self, during: Any) -> None:
        self.harness.during = lambda: during(self)
        assert main(self.argv) == 0

    def goals(self) -> list[str]:
        return [
            c.text for s in Sessions.made for c in s.commands if isinstance(c, protocol.SubmitGoal)
        ]

    def saved(self) -> dict[str, Any]:
        return tomllib.loads(self.config.read_text(encoding="utf-8"))


def test_wake_on_in_the_settings_file_reaches_a_submitted_goal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = Rig(monkeypatch, tmp_path)
    seen: dict[str, Any] = {}

    def during(r: Rig) -> None:
        r.wait_for(lambda: "waiting" in r.pages.wake_states())
        seen["states_before"] = r.pages.wake_states()
        r.room.play(say("джарвис", "открой", "блокнот"))
        r.wait_for(lambda: r.goals())
        seen["goals"] = r.goals()
        seen["opened"] = r.room.open_now

    rig.run(during)
    assert seen["goals"] == ["открой блокнот"]
    assert seen["states_before"][:2] == ["loading", "waiting"]
    assert seen["opened"] == 1
    assert rig.room.open_now == 0  # released on exit
    assert "voice.start_wake" not in rig.harness.log  # the real controller ran, not the fake


def test_a_goal_after_the_phrase_is_not_shown_in_the_trace_or_logs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = Rig(monkeypatch, tmp_path)

    def during(r: Rig) -> None:
        r.wait_for(lambda: "waiting" in r.pages.wake_states())
        r.room.play(say("джарвис", "открой", "блокнот"))
        r.wait_for(lambda: r.goals())

    with caplog.at_level("DEBUG"):
        rig.run(during)
    assert "блокнот" not in caplog.text


def test_the_switch_turns_listening_off_and_on_saves_only_that_key_and_restarts_the_loop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = Rig(monkeypatch, tmp_path)
    seen: dict[str, Any] = {}

    def during(r: Rig) -> None:
        r.wait_for(lambda: r.room.open_now == 1)
        assert r.bridge.send({"type": "set_wake", "enabled": False}) == ""
        r.wait_for(lambda: r.room.open_now == 0 and r.pages.wake_states()[-1] == "off")
        seen["off"] = r.saved()
        r.room.play(say("джарвис", "открой", "блокнот"))
        time.sleep(0.3)
        seen["goals_while_off"] = r.goals()
        assert r.bridge.send({"type": "set_wake", "enabled": True}) == ""
        r.wait_for(lambda: r.room.open_now == 1 and r.pages.wake_states()[-1] == "waiting")
        seen["on"] = r.saved()
        r.room.play(say("джарвис", "открой", "блокнот"))
        r.wait_for(lambda: r.goals())

    rig.run(during)
    assert seen["off"]["wake_enabled"] is False and seen["off"]["model_id"] == "keep-me"
    assert seen["goals_while_off"] == []
    assert seen["on"]["wake_enabled"] is True and seen["on"]["wake_phrase"] == "Джарвис"
    assert rig.goals() == ["открой блокнот"]
    pushed = [e for e in rig.pages.settings_events if isinstance(e, protocol.WakeState)]
    assert False in [e.enabled for e in pushed] and pushed[-1].enabled is True


def test_the_default_is_off_and_the_island_is_told_plainly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = Rig(monkeypatch, tmp_path)
    rig.config.write_text('model_id = "keep-me"\n', encoding="utf-8")
    seen: dict[str, Any] = {}

    def during(r: Rig) -> None:
        r.wait_for(lambda: r.pages.wake_states())
        time.sleep(0.2)
        seen["states"] = r.pages.wake_states()
        seen["opened"] = r.room.opened
        r.bridge.send({"type": "set_wake", "enabled": True})
        r.wait_for(lambda: r.room.open_now == 1)
        seen["saved"] = r.saved()

    rig.run(during)
    assert seen["states"] == ["off"] and seen["opened"] == 0  # the microphone was never opened
    assert seen["saved"] == {"model_id": "keep-me", "wake_enabled": True}


def test_when_voice_is_unavailable_the_switch_says_why_and_saves_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = Rig(monkeypatch, tmp_path)
    rig.config.write_text('model_id = "keep-me"\n', encoding="utf-8")
    monkeypatch.setattr(settings_module, "voice_note", lambda: "model missing: run download")
    shown: list[Any] = []
    monkeypatch.setattr(app.EventPump, "push", lambda self, e: shown.append(e))

    def during(r: Rig) -> None:
        r.wait_for(lambda: r.pages.wake_states())
        r.bridge.send({"type": "set_wake", "enabled": True})
        r.wait_for(lambda: any(getattr(e, "state", "") == "unavailable" for e in shown))

    rig.run(during)
    last = [e for e in shown if isinstance(e, protocol.WakeState)][-1]
    assert last.state == "unavailable" and "model missing" in last.message and not last.enabled
    assert rig.saved() == {"model_id": "keep-me"} and rig.room.opened == 0


def test_a_missing_model_with_wake_on_is_shown_as_unavailable_not_silence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from deskpilot.voice.stt import VoiceError

    rig = Rig(monkeypatch, tmp_path)

    class NoModel(VoiceController):
        def __init__(self, host: Any, sink: Any, options: Any) -> None:
            def broken() -> FakeStream:
                raise VoiceError("model missing: run `deskpilot voice download`")

            super().__init__(
                host, sink, options, make_streaming=broken, make_source=rig.room.source
            )

    monkeypatch.setattr(controller_module, "VoiceController", NoModel)
    seen: list[Any] = []
    monkeypatch.setattr(
        app.EventPump,
        "push",
        lambda self, e: seen.append(e),  # the island sink's first target
    )

    def during(r: Rig) -> None:
        r.wait_for(
            lambda: any(
                isinstance(e, protocol.WakeState) and e.state == "unavailable" for e in seen
            )
        )

    rig.run(during)
    states = [e.state for e in seen if isinstance(e, protocol.WakeState)]
    assert states[0] == "loading" and states[-1] == "unavailable"
    assert any(isinstance(e, protocol.UiError) for e in seen)


def test_a_muted_microphone_gets_a_clear_message_in_the_wake_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(audio, "ZERO_LIMIT_S", 0.2)
    rig = Rig(monkeypatch, tmp_path)

    def during(r: Rig) -> None:
        r.wait_for(
            lambda: any(
                isinstance(e, protocol.WakeState) and e.state == "error" for e in r.pages.events
            )
        )

    rig.run(during)
    error = [
        e for e in rig.pages.events if isinstance(e, protocol.WakeState) and e.state == "error"
    ]
    assert error[0].message == controller_module._TEXT["ru"]["muted"]


def test_the_cli_flag_overrides_the_saved_auto_submit_for_one_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[VoiceOptions] = []
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(app, "webview_available", lambda: True)
    monkeypatch.setattr(app, "run_ui", lambda f, **k: seen.append(k["voice"]) or 0)
    config = tmp_path / "settings.toml"
    for text, flag in (
        ("", None),
        ("voice_auto_submit = false\n", None),
        ("", "--no-voice-auto-submit"),
        ("voice_auto_submit = false\n", "--voice-auto-submit"),
    ):
        config.write_text(text, encoding="utf-8")
        assert main(["ui", "--mock", "--settings", str(config), *([flag] if flag else [])]) == 0
    assert [o.auto_submit for o in seen] == [True, False, False, True]


def test_saving_the_settings_window_applies_auto_submit_at_once(tmp_path: Path) -> None:
    calls: list[Any] = []
    voice = types.SimpleNamespace(
        configure_wake=lambda on, phrase: calls.append(("wake", on)),
        set_auto_submit=lambda value: calls.append(("auto", value)),
    )
    values = protocol.SettingsValues(
        language="ru",
        model_id="m",
        strong_model_id="s",
        approvals_modify="text",
        approvals_dangerous="text",
        hotkey="ctrl+alt+d",
        stop_hotkey="ctrl+alt+x",
        command_timeout_s=30,
        wake_enabled=False,
        wake_phrase="Джарвис",
        speech_enabled=True,
        voice_auto_submit=False,
    )
    app.LiveSettings(voice, None).apply(values)  # type: ignore[arg-type]
    assert calls == [("auto", False), ("wake", False)]


# ---- settings service and bridge ----


def make_service(tmp_path: Path) -> SettingsService:
    from deskpilot.settings import Settings

    return SettingsService(
        tmp_path / "settings.toml", Settings(), "ctrl+shift+space", "ctrl+shift+backspace"
    )


def test_set_wake_enabled_is_atomic_and_leaves_everything_else(tmp_path: Path) -> None:
    path = tmp_path / "settings.toml"
    path.write_text('model_id = "x"\n[budgets]\ncommand_timeout_s = 12\n', encoding="utf-8")
    saved = make_service(tmp_path).set_wake_enabled(True)
    assert saved.wake_enabled
    assert tomllib.loads(path.read_text(encoding="utf-8")) == {
        "model_id": "x",
        "budgets": {"command_timeout_s": 12},
        "wake_enabled": True,
    }
    assert not list(tmp_path.glob(".*.tmp"))


def test_set_wake_enabled_refuses_a_broken_file(tmp_path: Path) -> None:
    from deskpilot.settings import SettingsError

    (tmp_path / "settings.toml").write_text("not = [toml", encoding="utf-8")
    with pytest.raises(SettingsError):
        make_service(tmp_path).set_wake_enabled(True)
    assert (tmp_path / "settings.toml").read_text(encoding="utf-8") == "not = [toml"


def test_set_wake_is_a_validated_command_and_the_settings_window_ignores_it(
    tmp_path: Path,
) -> None:
    assert protocol.parse_command({"type": "set_wake", "enabled": True}) == protocol.SetWake(
        enabled=True
    )
    for bad in ({"type": "set_wake", "enabled": "yes"}, {"type": "set_wake"}):
        with pytest.raises(Exception):  # noqa: B017 - a pydantic ValidationError
            protocol.parse_command(bad)
    reply = make_service(tmp_path).handle({"type": "set_wake", "enabled": True})
    assert isinstance(reply, protocol.SettingsError)


def test_the_bridge_without_voice_says_unavailable() -> None:
    bridge = app.Bridge(FakeSession(), app.EventPump(), types.SimpleNamespace())  # type: ignore[arg-type]
    assert bridge.send({"type": "set_wake", "enabled": True}) == "voice unavailable"


def test_the_wake_state_event_round_trips_and_is_bounded() -> None:
    event = protocol.WakeState(state="waiting", enabled=True, phrase="Джарвис", message="x" * 200)
    assert protocol.EVENTS.validate_json(protocol.event_json(event)) == event
    with pytest.raises(Exception):  # noqa: B017
        protocol.WakeState(state="waiting", enabled=True, message="x" * 201)


# ---- mic-check ----


def quiet_phrase() -> np.ndarray:
    return np.concatenate(
        [np.zeros(2 * SAMPLE_RATE, "float32"), say("джарвис", "открой", "блокнот")]
    )


class Named(ArraySource):
    device_name = "Fake array"


def run_check(samples: np.ndarray, settings_path: Path, **kw: Any) -> tuple[int, str]:
    out = io.StringIO()
    code = mic_check.run(3.0, settings_path, out, make_source=lambda: Named(samples), **kw)
    return code, out.getvalue()


def test_mic_check_reports_levels_speech_and_the_phrase_without_the_text(tmp_path: Path) -> None:
    code, text = run_check(quiet_phrase(), tmp_path / "settings.toml", make_streaming=FakeStream)
    assert code == 0 and "Fake array" in text
    assert "Шум комнаты" in text and "Уровень речи" in text
    assert "Речь обнаружена: да" in text and "распознана: да" in text
    assert "Проблем не найдено" in text
    assert len([line for line in text.splitlines() if "открой" in line]) == 1  # the prompt only


def test_mic_check_names_each_problem_on_its_own_line(tmp_path: Path) -> None:
    code, text = run_check(
        np.zeros(8 * SAMPLE_RATE, "float32"), tmp_path / "settings.toml", make_streaming=FakeStream
    )
    assert code == 1 and "только нули" in text and text.count("Проблема:") == 1
    quiet = np.concatenate([np.zeros(2 * SAMPLE_RATE, "float32"), say("сервис", tail_s=0.5) * 0.02])
    code, text = run_check(quiet, tmp_path / "settings.toml", make_streaming=FakeStream)
    assert code == 1 and "Фраза «Джарвис» распознана: нет" in text and "фраза не распознана" in text


def test_mic_check_works_without_models_and_reports_a_dead_device(tmp_path: Path) -> None:
    def broken() -> FakeStream:
        from deskpilot.voice.stt import VoiceError

        raise VoiceError("no model")

    code, text = run_check(quiet_phrase(), tmp_path / "settings.toml", make_streaming=broken)
    assert "не проверено" in text and "Речь обнаружена: да" in text

    class Dead(ArraySource):
        def start(self) -> None:
            raise audio.AudioError("microphone unavailable")

    out = io.StringIO()
    assert (
        mic_check.run(
            3.0, tmp_path / "settings.toml", out, make_source=lambda: Dead(quiet_phrase())
        )
        == 1
    )
    assert "Ошибка микрофона" in out.getvalue()


def test_mic_check_speaks_english_when_the_language_is_en(tmp_path: Path) -> None:
    config = tmp_path / "s.toml"
    config.write_text('language = "en"\nwake_phrase = "Джарвис"\n', encoding="utf-8")
    out = io.StringIO()
    mic_check.run(
        3.0, config, out, make_source=lambda: Named(quiet_phrase()), make_streaming=FakeStream
    )
    assert "Input device: Fake array" in out.getvalue() and "Room level" in out.getvalue()


def test_the_cli_has_mic_check(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []
    monkeypatch.setattr(mic_check, "run", lambda s, p, out: seen.append((s, p)) or 0)
    assert main(["voice", "mic-check", "--seconds", "5"]) == 0
    assert seen == [(5.0, None)]
