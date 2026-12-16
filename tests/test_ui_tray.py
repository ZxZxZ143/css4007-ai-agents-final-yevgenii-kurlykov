import threading
from collections.abc import Callable
from typing import Any

import pytest

from deskpilot.ui import app, protocol, tray


class FakeNative:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.on_click: Callable[[], None] | None = None
        self.on_menu: Callable[[int], None] | None = None
        self.stopped = 0

    def start(self, on_click: Callable[[], None], on_menu: Callable[[int], None]) -> bool:
        self.on_click, self.on_menu = on_click, on_menu
        return self.ok

    def stop(self) -> None:
        self.stopped += 1


def make_tray(calls: list[str], native: FakeNative | None = None) -> tray.Tray:
    def record(name: str) -> Callable[[], None]:
        return lambda: calls.append(name)

    actions = tray.TrayActions(
        toggle=record("toggle"),
        new_session=record("new_session"),
        settings=record("settings"),
        quit=record("quit"),
        stop=record("stop"),
    )
    return tray.Tray(actions, native or FakeNative())


def test_menu_lists_the_items_in_order_with_the_emergency_stop() -> None:
    labels = [label for _, label in tray.MENU_ITEMS]
    assert [i for i, _ in tray.MENU_ITEMS] == [1, 2, 5, 3, 4]
    assert labels == [
        "Показать / скрыть остров",
        "Новый диалог",
        "Остановить задачу",
        "Настройки…",
        "Выход",
    ]


def test_menu_items_dispatch_to_their_actions() -> None:
    calls: list[str] = []
    native = FakeNative()
    t = make_tray(calls, native)
    assert t.start() is True
    assert native.on_menu is not None
    for item_id, _ in tray.MENU_ITEMS:
        native.on_menu(item_id)
    native.on_menu(99)  # unknown id: ignored
    assert calls == ["toggle", "new_session", "stop", "settings", "quit"]


def test_left_click_toggles_the_island() -> None:
    calls: list[str] = []
    native = FakeNative()
    make_tray(calls, native).start()
    assert native.on_click is not None
    native.on_click()
    assert calls == ["toggle"]


def test_failing_action_does_not_escape_the_tray_thread() -> None:
    def boom() -> None:
        raise RuntimeError("secret detail")

    def noop() -> None: ...

    tray.Tray(tray.TrayActions(boom, noop, noop, noop, noop), FakeNative()).on_menu(
        tray.MENU_TOGGLE
    )


def test_start_reports_a_missing_icon_and_stop_is_forwarded() -> None:
    native = FakeNative(ok=False)
    t = make_tray([], native)
    assert t.start() is False
    t.stop()
    t.stop()
    assert native.stopped == 2  # the native layer is idempotent


def test_icon_pixels_are_a_round_orb() -> None:
    size = tray.ICON_SIZE
    pixels = tray.icon_pixels(size)
    assert len(pixels) == size * size * 4
    alpha = pixels[3::4]
    assert alpha[0] == 0  # corner is transparent
    assert alpha[(size // 2) * size + size // 2] == 255  # centre is opaque


# ---- shutdown order ----


class Recorder:
    def __init__(self, name: str, log: list[str]) -> None:
        self.name, self.log = name, log

    def close(self, timeout_s: float = 5.0) -> None:
        self.log.append(f"{self.name}.close")

    def stop(self) -> None:
        self.log.append(f"{self.name}.stop")


def make_lifecycle(log: list[str]) -> app.Lifecycle:
    return app.Lifecycle(
        Recorder("session", log),  # type: ignore[arg-type]
        Recorder("tray", log),
        Recorder("hotkey", log),
        lambda: log.append("windows.close"),
    )


def test_quit_stops_run_and_approval_then_tray_then_hotkey_then_windows() -> None:
    log: list[str] = []
    make_lifecycle(log).quit()
    assert log == ["session.close", "tray.stop", "hotkey.stop", "windows.close"]


def test_cleanup_after_quit_does_nothing_more() -> None:
    log: list[str] = []
    lifecycle = make_lifecycle(log)
    lifecycle.quit()
    lifecycle.cleanup()  # run_ui's `finally` after webview.start returns
    lifecycle.quit()
    assert log.count("session.close") == 1 and log.count("tray.stop") == 1


def test_window_close_path_skips_window_destruction() -> None:
    log: list[str] = []
    make_lifecycle(log).cleanup()
    assert log == ["session.close", "tray.stop", "hotkey.stop"]


def test_session_close_denies_a_pending_approval_before_the_tray_goes() -> None:
    log: list[str] = []

    class Session(Recorder):
        def close(self, timeout_s: float = 5.0) -> None:
            log.extend(["approval.denied", "run.stopped"])

    lifecycle = app.Lifecycle(
        Session("s", log),  # type: ignore[arg-type]
        Recorder("tray", log),
        Recorder("hotkey", log),
        lambda: None,
    )
    lifecycle.quit()
    assert log[:3] == ["approval.denied", "run.stopped", "tray.stop"]


# ---- session swap after a settings change ----


class StubSession:
    def __init__(self) -> None:
        self.busy = False
        self.commands: list[protocol.UiCommand] = []
        self.closed = 0

    def start(self) -> None: ...

    def handle(self, command: protocol.UiCommand) -> None:
        self.commands.append(command)

    def close(self, timeout_s: float = 5.0) -> None:
        self.closed += 1


def make_holder() -> tuple[app.SessionHolder, list[StubSession]]:
    made: list[StubSession] = []

    def factory(sink: Any) -> StubSession:
        made.append(StubSession())
        return made[-1]

    return app.SessionHolder(factory, lambda e: None), made


def goal(text: str = "hi") -> protocol.SubmitGoal:
    return protocol.SubmitGoal(text=text)


def test_saved_settings_apply_at_the_next_goal_not_before() -> None:
    holder, made = make_holder()
    holder.handle(goal())
    holder.settings_saved()
    assert len(made) == 1  # nothing changes until a goal arrives
    holder.handle(protocol.Stop())
    assert len(made) == 1
    holder.handle(goal("next"))
    assert len(made) == 2 and made[0].closed == 1
    assert made[1].commands == [goal("next")]
    holder.handle(goal("again"))
    assert len(made) == 2  # swapped once


def test_a_run_in_progress_keeps_its_session() -> None:
    holder, made = make_holder()
    made[0].busy = True
    holder.settings_saved()
    holder.handle(goal())
    assert len(made) == 1 and made[0].commands == [goal()]
    made[0].busy = False
    holder.handle(goal("later"))
    assert len(made) == 2


def test_failed_rebuild_keeps_the_old_session_and_retries() -> None:
    made: list[StubSession] = []
    fail = threading.Event()

    def factory(sink: Any) -> StubSession:
        if fail.is_set():
            raise RuntimeError("bad file")
        made.append(StubSession())
        return made[-1]

    holder = app.SessionHolder(factory, lambda e: None)
    holder.settings_saved()
    fail.set()
    holder.handle(goal())
    assert len(made) == 1 and made[0].commands == [goal()]
    fail.clear()
    holder.handle(goal("2"))
    assert len(made) == 2


# ---- the page can open settings, never save through the island ----

SAVE_VALUES = {
    "language": "ru",
    "model_id": "m",
    "strong_model_id": "s",
    "approvals_modify": "text",
    "approvals_dangerous": "text",
    "hotkey": "ctrl+alt+d",
    "command_timeout_s": 30,
}


def test_island_bridge_opens_settings_and_refuses_save() -> None:
    opened: list[int] = []
    bridge = app.Bridge(
        StubSession(),
        app.EventPump(),
        object(),  # type: ignore[arg-type]
        lambda: opened.append(1),
    )
    assert bridge.send({"type": "open_settings"}) == "" and opened == [1]
    command = {"type": "save_settings", "values": SAVE_VALUES}
    assert bridge.send(command) == "invalid command" and opened == [1]


def test_bridge_without_settings_reports_it() -> None:
    bridge = app.Bridge(StubSession(), app.EventPump(), object())  # type: ignore[arg-type]
    assert bridge.send({"type": "open_settings"}) == "settings unavailable"


@pytest.mark.parametrize("name", ["send", "report_box", "page_ready", "activate"])
def test_island_bridge_api_is_unchanged(name: str) -> None:
    assert callable(getattr(app.Bridge, name))


def test_full_shutdown_order_is_voice_speech_session_tray_hotkeys_windows() -> None:
    log: list[str] = []
    lifecycle = app.Lifecycle(
        Recorder("session", log),  # type: ignore[arg-type]
        Recorder("tray", log),
        Recorder("hotkey", log),
        lambda: log.append("windows.close"),
        Recorder("voice", log),
        speech=Recorder("speech", log),
        stop_hotkey=Recorder("stop_hotkey", log),
    )
    lifecycle.quit()
    assert log == [
        "voice.close",
        "speech.close",
        "session.close",
        "tray.stop",
        "hotkey.stop",
        "stop_hotkey.stop",
        "windows.close",
    ]
