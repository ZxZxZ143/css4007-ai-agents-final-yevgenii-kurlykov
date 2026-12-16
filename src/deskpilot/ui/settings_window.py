"""Minimal settings: validation and atomic save (pure Python) plus the second pywebview window.

The page only sends `open_settings`, `save_settings`, `remove_grant` and `clear_grants`. Every
value is validated here with the real `Settings` model, so a hard ceiling can never be relaxed:
the page cannot send allowed roots or any other budget, `approvals.dangerous` cannot be
`none` and the command timeout is capped by `HARD_MAX`. Invalid input saves nothing and
returns a `SettingsError` event. Standing permissions are listed with a description built by
code; they can be deleted here, never added or changed (only the approval card creates them).

How a saved change takes effect: the file is the source of truth. The island swaps its session
for a new one built from the file at the next goal (never in the middle of a run). The wake
phrase and speech apply at once through `on_saved`. The hotkeys live in `ui.toml` next to the
settings file and apply after the next start.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import re
import threading
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from deskpilot.limits import HARD_MAX
from deskpilot.policy import GrantStore, PathPolicy
from deskpilot.policy.grants import GrantError
from deskpilot.settings import Settings, SettingsError, load_settings
from deskpilot.ui import protocol, win32
from deskpilot.voice import models
from deskpilot.voice.wake import validate_phrase

SETTINGS_TITLE = "DeskPilot Settings"
SETTINGS_SIZE = (520, 860)
UI_DIR = Path(__file__).resolve().parents[3] / "ui" / "app"
TIMEOUT_MAX_S = HARD_MAX["command_timeout_s"]
_MESSAGE_MAX = 500


def prefs_path(settings_path: Path) -> Path:
    """UI-only preferences (the hotkey) live next to the settings file."""
    return settings_path.with_name("ui.toml")


def load_hotkey(path: Path, key: str = "hotkey") -> str | None:
    """The saved hotkey (`hotkey` or `stop_hotkey`), or None when missing or invalid."""
    try:
        value = tomllib.loads(path.read_text(encoding="utf-8")).get(key)
        if isinstance(value, str):
            win32.parse_hotkey(value)
            return value
    except (OSError, ValueError, UnicodeDecodeError):
        pass
    return None


def dump_toml(data: dict[str, Any]) -> str:
    """Tiny TOML writer for strings, numbers, booleans, lists and nested tables."""

    def scalar(value: Any) -> str:
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, int | float):
            return repr(value)
        if isinstance(value, list | tuple):
            return "[" + ", ".join(scalar(v) for v in value) + "]"
        return json.dumps(str(value), ensure_ascii=False)

    def key(name: str) -> str:
        return name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else json.dumps(name)

    lines: list[str] = []

    def table(prefix: str, body: dict[str, Any]) -> None:
        tables = {k: v for k, v in body.items() if isinstance(v, dict)}
        if prefix and len(tables) < len(body):
            lines.append(f"[{prefix}]")
        for name, value in body.items():
            if name not in tables:
                lines.append(f"{key(name)} = {scalar(value)}")
        if prefix and len(tables) < len(body):
            lines.append("")
        for name, value in tables.items():
            table(f"{prefix}.{key(name)}" if prefix else key(name), value)

    table("", data)
    return "\n".join(lines).rstrip() + "\n"


def write_atomic(path: Path, text: str) -> None:
    """Temp file in the same folder, then `os.replace`: a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def voice_note() -> str:
    """What hands-free listening still lacks, in the voice modules' words ('' when ready)."""
    if any(importlib.util.find_spec(m) is None for m in ("numpy", "sounddevice", "sherpa_onnx")):
        return (
            "sherpa-onnx is missing: run `uv sync --extra voice`, then `deskpilot voice download`"
        )
    spec = models.spec_for("streaming")
    if not models.is_installed(spec):
        return f"model missing: {models.model_path(spec.key)} (run `deskpilot voice download`)"
    return ""


def _error(message: str) -> protocol.SettingsError:
    return protocol.SettingsError(message=message[:_MESSAGE_MAX])


class SettingsService:
    """Reads and saves the editable settings of one settings file."""

    def __init__(
        self,
        path: Path,
        effective: Settings,
        default_hotkey: str,
        default_stop_hotkey: str,
        grants_path: Path | None = None,
    ) -> None:
        self._path = path
        self._effective = effective  # shown read-only: allowed roots and sandbox
        self._default_hotkey = default_hotkey
        self._default_stop_hotkey = default_stop_hotkey
        self._grants_path = grants_path
        self._store: GrantStore | None = None
        self._lock = threading.Lock()

    def state(self, *, saved: bool = False) -> protocol.SettingsState:
        settings = self._current()
        prefs = prefs_path(self._path)
        return self._state(settings, load_hotkey(prefs), load_hotkey(prefs, "stop_hotkey"), saved)

    def _current(self) -> Settings:
        return load_settings(self._path).settings if self._path.is_file() else Settings()

    def _grant_rows(self, settings: Settings) -> tuple[protocol.GrantRow, ...]:
        store = self._grant_store()
        return tuple(
            protocol.GrantRow(id=g.id, text=g.offer().describe(settings.language))
            for g in (store.list() if store else ())
        )

    def _grant_store(self) -> GrantStore | None:
        if self._grants_path is None:
            return None
        if self._store is None:
            paths = PathPolicy(
                self._effective.allowed_roots,
                self._effective.sandbox_dir,
                settings_dir=self._path.parent,
            )
            self._store = GrantStore(self._grants_path, paths)
        return self._store

    def _state(
        self, settings: Settings, hotkey: str | None, stop_hotkey: str | None, saved: bool
    ) -> protocol.SettingsState:
        grants = self._grant_rows(settings)
        values = protocol.SettingsValues(
            language=settings.language,
            model_id=settings.model_id,
            strong_model_id=settings.strong_model_id,
            approvals_modify=settings.approvals.modify,
            approvals_dangerous=settings.approvals.dangerous,
            hotkey=hotkey or self._default_hotkey,
            stop_hotkey=stop_hotkey or self._default_stop_hotkey,
            command_timeout_s=settings.budgets.command_timeout_s,
            wake_enabled=settings.wake_enabled,
            wake_phrase=settings.wake_phrase,
            speech_enabled=settings.speech_enabled,
            voice_auto_submit=settings.voice_auto_submit,
        )
        sandbox = self._effective.sandbox_dir
        return protocol.SettingsState(
            values=values,
            allowed_roots=tuple(str(p) for p in self._effective.allowed_roots),
            sandbox_dir=str(sandbox) if sandbox else None,
            timeout_max_s=TIMEOUT_MAX_S,
            grants=grants,
            voice_note=voice_note(),
            saved=saved,
        )

    def handle(
        self, command: object
    ) -> protocol.SettingsState | protocol.GrantsState | protocol.SettingsError:
        """`open_settings` returns the state; `save_settings` validates, saves, returns it.

        `remove_grant` and `clear_grants` delete standing permissions and return only the new
        list: the form is not touched.
        """
        try:
            parsed = protocol.parse_command(command)
        except ValidationError:
            return _error("Недопустимые значения настроек")
        if isinstance(parsed, protocol.SaveSettings):
            with self._lock:
                return self._save(parsed.values)
        if isinstance(parsed, protocol.RemoveGrant | protocol.ClearGrants):
            store = self._grant_store()
            if store is None:
                return _error("Постоянные разрешения недоступны")
            try:
                if isinstance(parsed, protocol.RemoveGrant):
                    store.remove(parsed.grant_id)
                else:
                    store.clear()
            except GrantError:
                return _error("Не удалось изменить список разрешений")
            try:
                return protocol.GrantsState(grants=self._grant_rows(self._current()))
            except SettingsError as exc:
                return _error(f"Файл настроек не читается: {exc}")
        elif not isinstance(parsed, protocol.OpenSettings):
            return _error("Недопустимая команда")
        try:
            return self.state()
        except SettingsError as exc:
            return _error(f"Файл настроек не читается: {exc}")

    def _save(
        self, values: protocol.SettingsValues
    ) -> protocol.SettingsState | protocol.SettingsError:
        try:
            keys = [win32.parse_hotkey(spec) for spec in (values.hotkey, values.stop_hotkey)]
        except ValueError as exc:
            return _error(f"Горячая клавиша: {exc}")
        if keys[0] == keys[1]:
            return _error("Горячие клавиши должны различаться")
        phrase = validate_phrase(values.wake_phrase, "en" if values.language == "en" else "ru")
        if not phrase.ok:
            return _error(f"Фраза активации: {phrase.reason}")
        if not 1 <= values.command_timeout_s <= TIMEOUT_MAX_S:
            return _error(f"Таймаут команды: от 1 до {TIMEOUT_MAX_S} с")
        try:
            raw = self._read_raw()
            raw.update(
                language=values.language,
                model_id=values.model_id,
                strong_model_id=values.strong_model_id,
                wake_enabled=values.wake_enabled,
                wake_phrase=values.wake_phrase.strip(),
                speech_enabled=values.speech_enabled,
                voice_auto_submit=values.voice_auto_submit,
            )
            raw["approvals"] = {
                **_table(raw, "approvals"),
                "modify": values.approvals_modify,
                "dangerous": values.approvals_dangerous,
            }
            raw["budgets"] = {
                **_table(raw, "budgets"),
                "command_timeout_s": values.command_timeout_s,
            }
            settings = Settings.from_mapping(raw)  # rejects anything outside the model
        except SettingsError as exc:
            return _error(str(exc))
        try:
            write_atomic(self._path, dump_toml(raw))
            hotkeys = {"hotkey": values.hotkey, "stop_hotkey": values.stop_hotkey}
            write_atomic(prefs_path(self._path), dump_toml(hotkeys))
        except OSError:
            return _error("Не удалось сохранить файл настроек")
        return self._state(settings, values.hotkey, values.stop_hotkey, True)

    def set_wake_enabled(self, enabled: bool) -> Settings:
        """Save only `wake_enabled` (atomic); everything else in the file stays as it is."""
        with self._lock:
            raw = self._read_raw()
            raw["wake_enabled"] = enabled
            settings = Settings.from_mapping(raw)
            try:
                write_atomic(self._path, dump_toml(raw))
            except OSError as exc:
                raise SettingsError("не удалось сохранить файл настроек") from exc
            return settings

    def _read_raw(self) -> dict[str, Any]:
        if not self._path.is_file():
            return {}
        try:
            return tomllib.loads(self._path.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, OSError, UnicodeDecodeError) as exc:
            raise SettingsError(f"файл настроек не читается: {exc}") from exc


def _table(raw: dict[str, Any], name: str) -> dict[str, Any]:
    value = raw.get(name)
    return dict(value) if isinstance(value, dict) else {}


class SettingsBridge:
    """The `js_api` of the settings page: `send` and `page_ready` only."""

    def __init__(
        self,
        service: SettingsService,
        push: Callable[[protocol.UiEvent], None],
        on_saved: Callable[[protocol.SettingsValues], None],
    ) -> None:
        self._service = service
        self._push = push
        self._on_saved = on_saved
        self.attach: Callable[[], None] = lambda: None

    def send(self, command: object) -> str:
        event = self._service.handle(command)
        if isinstance(event, protocol.SettingsState) and event.saved:
            with contextlib.suppress(Exception):  # a failed apply must not hide the saved state
                self._on_saved(event.values)
        self._push(event)
        return ""

    def page_ready(self) -> str:
        self.attach()
        return ""


class SettingsWindow:
    """Opens (or raises) the settings window. pywebview is imported only when it opens."""

    def __init__(
        self, service: SettingsService, on_saved: Callable[[protocol.SettingsValues], None]
    ) -> None:
        self._service = service
        self._on_saved = on_saved
        self._lock = threading.Lock()
        self._window: Any = None
        self._pump: Any = None

    def notify(self, event: protocol.UiEvent) -> None:
        """Tell an open settings window something changed outside it (the island's wake switch)."""
        with self._lock:
            pump = self._pump
        if pump is not None:
            pump.push(event)

    def open(self) -> None:
        from deskpilot.ui.app import EventPump

        with self._lock:
            if self._window is not None:
                try:
                    self._window.restore()
                    self._window.show()
                    return
                except Exception:
                    self._window = None
            import webview

            pump = EventPump()
            bridge = SettingsBridge(self._service, pump.push, self._on_saved)
            window = webview.create_window(
                SETTINGS_TITLE,
                url=str(UI_DIR / "settings.html"),
                width=SETTINGS_SIZE[0],
                height=SETTINGS_SIZE[1],
                resizable=False,
                background_color="#101114",
                js_api=bridge,
            )
            bridge.attach = lambda: pump.attach(window.evaluate_js)
            window.events.closed += self._closed
            self._window = window
            self._pump = pump

    def close(self) -> None:
        with self._lock:
            window, self._window = self._window, None
            self._pump = None
        if window is not None:
            with contextlib.suppress(Exception):
                window.destroy()

    def _closed(self) -> None:
        with self._lock:
            self._window = None
            self._pump = None
