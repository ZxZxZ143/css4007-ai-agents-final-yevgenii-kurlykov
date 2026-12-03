import json
import re
import tomllib
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from deskpilot.limits import HARD_MAX
from deskpilot.settings import Settings
from deskpilot.ui import app, protocol, settings_window
from deskpilot.ui.settings_window import SettingsBridge, SettingsService

VALUES: dict[str, Any] = {
    "language": "en",
    "model_id": "gpt-test",
    "strong_model_id": "gpt-strong",
    "approvals_modify": "voice",
    "approvals_dangerous": "voice",
    "hotkey": "ctrl+alt+d",
    "command_timeout_s": 45,
}


def save(values: dict[str, Any]) -> dict[str, Any]:
    return {"type": "save_settings", "values": values}


def service(tmp_path: Path, effective: Settings | None = None) -> SettingsService:
    return SettingsService(tmp_path / "settings.toml", effective or Settings(), "ctrl+shift+space")


# ---- protocol ----


def test_settings_commands_and_events_are_strict(tmp_path: Path) -> None:
    assert isinstance(protocol.parse_command({"type": "open_settings"}), protocol.OpenSettings)
    parsed = protocol.parse_command(save(VALUES))
    assert isinstance(parsed, protocol.SaveSettings) and parsed.values.model_id == "gpt-test"
    with pytest.raises(ValidationError):
        protocol.parse_command({"type": "open_settings", "extra": 1})
    with pytest.raises(ValidationError):
        protocol.parse_command(save({**VALUES, "allowed_roots": ["C:/Windows"]}))
    with pytest.raises(ValidationError):
        protocol.parse_command(save({**VALUES, "command_timeout_s": True}))
    with pytest.raises(ValidationError):
        protocol.parse_command(save({**VALUES, "model_id": 'x"; alert(1)'}))
    state = service(tmp_path).state()
    assert protocol.EVENTS.validate_python(json.loads(protocol.event_json(state))) == state
    err = protocol.SettingsError(message="m")
    assert protocol.EVENTS.validate_python(json.loads(protocol.event_json(err))) == err


# ---- validation and atomic save ----


def test_state_of_a_missing_file_is_the_defaults_with_read_only_roots(tmp_path: Path) -> None:
    sandbox = tmp_path / "box"
    effective = Settings(allowed_roots=(sandbox,), sandbox_dir=sandbox)
    state = service(tmp_path, effective).state()
    assert state.values.language == "ru" and state.values.hotkey == "ctrl+shift+space"
    assert state.values.command_timeout_s == 30 and state.timeout_max_s == 120
    assert state.allowed_roots == (str(sandbox),) and state.sandbox_dir == str(sandbox)
    assert not (tmp_path / "settings.toml").exists()


def test_save_writes_a_valid_file_and_the_hotkey_preference(tmp_path: Path) -> None:
    svc = service(tmp_path)
    result = svc.handle(save(VALUES))
    assert isinstance(result, protocol.SettingsState) and result.saved
    data = tomllib.loads((tmp_path / "settings.toml").read_text(encoding="utf-8"))
    assert data == {
        "language": "en",
        "model_id": "gpt-test",
        "strong_model_id": "gpt-strong",
        "approvals": {"modify": "voice", "dangerous": "voice"},
        "budgets": {"command_timeout_s": 45},
    }
    assert settings_window.load_hotkey(tmp_path / "ui.toml") == "ctrl+alt+d"
    again = svc.state()
    assert again.values == protocol.SettingsValues(**VALUES) and not again.saved
    loaded = Settings.from_mapping(data)
    assert loaded.approvals.dangerous == "voice" and loaded.budgets.command_timeout_s == 45


def test_save_keeps_other_keys_and_leaves_no_temp_file(tmp_path: Path) -> None:
    path = tmp_path / "settings.toml"
    path.write_text(
        'app_allowlist = ["notepad"]\n[budgets]\nsteps = 10\n[cache]\nttl_days = 3\n',
        encoding="utf-8",
    )
    assert isinstance(service(tmp_path).handle(save(VALUES)), protocol.SettingsState)
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["app_allowlist"] == ["notepad"] and data["cache"] == {"ttl_days": 3}
    assert data["budgets"] == {"steps": 10, "command_timeout_s": 45}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["settings.toml", "ui.toml"]


def test_failed_replace_keeps_the_old_file_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = service(tmp_path)
    svc.handle(save(VALUES))
    before = (tmp_path / "settings.toml").read_text(encoding="utf-8")

    def boom(src: object, dst: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(settings_window.os, "replace", boom)
    result = svc.handle(save({**VALUES, "model_id": "other"}))
    assert isinstance(result, protocol.SettingsError)
    assert (tmp_path / "settings.toml").read_text(encoding="utf-8") == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["settings.toml", "ui.toml"]


def test_dump_toml_round_trips_nested_tables_and_odd_strings() -> None:
    data = {"a": 'q"uo\\te é', "n": 3, "t": True, "l": ["x", "y"], "sub": {"k": 1, "in": {"z": 2}}}
    assert tomllib.loads(settings_window.dump_toml(data)) == data


# ---- hard ceilings cannot be relaxed through settings ----


def assert_rejected(tmp_path: Path, command: object) -> protocol.SettingsError:
    result = service(tmp_path).handle(command)
    assert isinstance(result, protocol.SettingsError)
    assert not (tmp_path / "settings.toml").exists() and not (tmp_path / "ui.toml").exists()
    return result


def test_dangerous_approval_none_is_rejected_and_nothing_is_saved(tmp_path: Path) -> None:
    assert_rejected(tmp_path, save({**VALUES, "approvals_dangerous": "none"}))


def test_allowed_root_under_windows_is_rejected_and_nothing_is_saved(tmp_path: Path) -> None:
    assert_rejected(tmp_path, save({**VALUES, "allowed_roots": ["C:\\Windows\\System32"]}))
    nested = {"type": "save_settings", "values": VALUES, "allowed_roots": ["C:\\Windows"]}
    assert_rejected(tmp_path, nested)


def test_oversized_timeout_is_rejected_not_clamped(tmp_path: Path) -> None:
    for bad in (HARD_MAX["command_timeout_s"] + 1, 10**9, 0, -5):
        result = assert_rejected(tmp_path, save({**VALUES, "command_timeout_s": bad}))
        assert "120" in result.message
    top = service(tmp_path).handle(save({**VALUES, "command_timeout_s": 120}))
    assert isinstance(top, protocol.SettingsState) and top.values.command_timeout_s == 120


@pytest.mark.parametrize(
    "patch",
    [
        {"language": "de"},
        {"approvals_modify": "always"},
        {"hotkey": "banana"},
        {"hotkey": "space"},
        {"model_id": ""},
        {"command_timeout_s": "30; calc"},
    ],
)
def test_invalid_values_return_an_error_event(tmp_path: Path, patch: dict[str, Any]) -> None:
    assert_rejected(tmp_path, save({**VALUES, **patch}))


def test_forbidden_list_keys_in_an_existing_file_block_saving(tmp_path: Path) -> None:
    (tmp_path / "settings.toml").write_text('hard_deny = ["x"]\n', encoding="utf-8")
    result = service(tmp_path).handle(save(VALUES))
    assert isinstance(result, protocol.SettingsError)
    assert (tmp_path / "settings.toml").read_text(encoding="utf-8") == 'hard_deny = ["x"]\n'


def test_modify_none_is_allowed_but_dangerous_has_no_none_option(tmp_path: Path) -> None:
    ok = service(tmp_path).handle(save({**VALUES, "approvals_modify": "none"}))
    assert isinstance(ok, protocol.SettingsState)
    html = (settings_window.UI_DIR / "settings.html").read_text(encoding="utf-8")
    dangerous = html.split('id="approvals_dangerous"')[1].split("</select>")[0]
    assert "none" not in dangerous


def test_state_does_not_expose_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-123")
    text = protocol.event_json(service(tmp_path).state())
    assert "sk-secret" not in text and "api_key" not in text.lower()


# ---- bridge and page ----


def test_settings_bridge_pushes_state_and_marks_saved(tmp_path: Path) -> None:
    pushed: list[Any] = []
    saved: list[int] = []
    bridge = SettingsBridge(service(tmp_path), pushed.append, lambda: saved.append(1))
    assert bridge.send({"type": "open_settings"}) == ""
    assert isinstance(pushed[-1], protocol.SettingsState) and saved == []
    assert bridge.send(save(VALUES)) == ""
    assert isinstance(pushed[-1], protocol.SettingsState) and pushed[-1].saved and saved == [1]
    assert bridge.send(save({**VALUES, "approvals_dangerous": "none"})) == ""
    assert isinstance(pushed[-1], protocol.SettingsError) and saved == [1]
    assert bridge.send({"type": "submit_goal", "text": "x"}) == ""
    assert isinstance(pushed[-1], protocol.SettingsError)  # the settings page runs no goals


def test_settings_page_hardening() -> None:
    html = (app.UI_DIR / "settings.html").read_text(encoding="utf-8")
    js = (app.UI_DIR / "settings.js").read_text(encoding="utf-8")
    assert "default-src 'none'" in html and "script-src 'self'" in html and "<script>" not in html
    assert "innerHTML" not in js and "eval(" not in js and "Function(" not in js
    assert set(re.findall(r'type: "([a-z_]+)"', js)) == {"save_settings", "open_settings"}
