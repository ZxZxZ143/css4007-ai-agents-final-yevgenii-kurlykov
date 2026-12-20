"""Mouse and keyboard: pure logic and the batching rules with a fake system. No real input."""

from __future__ import annotations

import ctypes
import os
import sys
from collections.abc import Sequence

import pytest

from deskpilot.desktop.pointer import (
    CHORDS,
    JITTER_PX,
    Event,
    KeyEvent,
    MockInput,
    MouseEvent,
    TakeoverTracker,
    Win32Input,
    parse_chord,
    plan_text,
    to_absolute,
)
from deskpilot.desktop.types import AppWindow, DesktopError, Rect, Shot


class FakeSystem:
    """Stands in for the OS and for the hooks: every send is reported to the tracker as our own
    event unless `deaf` (a hook that sees nothing)."""

    def __init__(self) -> None:
        self.sent: list[list[Event]] = []
        self.held = False
        self.deaf = False
        self.cursor: tuple[int, int] | None = (7, 8)
        self.watching = 0
        self.closed = False
        self.tracker: TakeoverTracker | None = None

    def send(self, events: Sequence[Event]) -> None:
        self.sent.append(list(events))
        if self.tracker is not None and not self.deaf:
            self.tracker.on_press(ours=True)

    def person_holding(self) -> bool:
        return self.held

    def cursor_pos(self) -> tuple[int, int] | None:
        return self.cursor

    def watch(self, tracker: TakeoverTracker) -> None:
        self.watching += 1
        self.tracker = tracker

    def close(self) -> None:
        self.closed = True


def always() -> bool:
    return True


def make() -> tuple[Win32Input, FakeSystem]:
    system = FakeSystem()
    return Win32Input(system, sleep=lambda _s: None), system


# -- coordinates ---------------------------------------------------------------


@pytest.mark.parametrize(
    "virtual",
    [
        (0, 0, 1920, 1080),
        (-1920, 0, 3840, 1080),  # a monitor left of the primary one
        (-2560, -400, 5120, 1840),
        (0, 0, 2560, 1600),  # 125% / 150% scaled monitors in physical pixels
        (0, 0, 3840, 2160),
    ],
)
def test_absolute_coordinates_land_on_the_same_pixel(virtual: tuple[int, int, int, int]) -> None:
    left, top, width, height = virtual
    points = [(left, top), (left + width - 1, top + height - 1), (left + width // 3, top + 7)]
    for x, y in points:
        ax, ay = to_absolute(x, y, virtual)
        assert 0 <= ax <= 65535 and 0 <= ay <= 65535
        for divisor in (65535, 65536):  # both conventions of Windows
            assert left + ax * width // divisor == x
            assert top + ay * height // divisor == y


def test_point_outside_the_virtual_screen_is_refused() -> None:
    with pytest.raises(DesktopError) as err:
        to_absolute(1920, 0, (0, 0, 1920, 1080))
    assert err.value.kind == "unsupported"


def test_mapping_from_a_scaled_screenshot_at_150_percent() -> None:
    area = Rect(-1800, 100, -600, 1000)  # physical pixels of a 150% monitor, negative x
    win = AppWindow(1, 1, "a.exe", "a", "c", "t", area)
    shot = Shot("s", win, b"", 1200, 900)
    x, y = shot.to_screen(600, 450)
    assert area.contains(x, y)
    ax, _ = to_absolute(x, y, (-2560, 0, 5120, 1600))
    assert -2560 + ax * 5120 // 65536 == x


# -- clicks, wheel -------------------------------------------------------------


def test_drag_releases_button_on_interruption() -> None:
    layer, system = make()
    calls = iter([True, True, False])
    with pytest.raises(DesktopError):
        layer.drag([(10, 20), (30, 40)], lambda: next(calls))
    assert system.sent == [
        [MouseEvent("move", x=10, y=20)],
        [MouseEvent("down")],
        [MouseEvent("up")],
    ]


def test_drag_path_and_bounds() -> None:
    layer, system = make()
    layer.drag([(1, 2), (3, 4), (5, 6)], always)
    assert system.sent == [
        [MouseEvent("move", x=1, y=2)],
        [MouseEvent("down")],
        [MouseEvent("move", x=3, y=4)],
        [MouseEvent("move", x=5, y=6)],
        [MouseEvent("up")],
    ]
    with pytest.raises(DesktopError):
        layer.drag([(0, 0)] * 65, always)


def test_click_kinds() -> None:
    layer, system = make()
    layer.click(10, 20, "left", always)
    layer.click(10, 20, "double", always)
    layer.click(10, 20, "right", always)
    layer.click(10, 20, "hover", always)
    kinds = [[getattr(e, "kind", None) for e in batch] for batch in system.sent]
    assert kinds == [
        ["move"],
        ["down", "up"],
        ["move"],
        ["down", "up", "down", "up"],
        ["move"],
        ["down", "up"],
        ["move"],
    ]
    assert system.sent[0] == [MouseEvent("move", x=10, y=20)]
    assert system.sent[5][0].button == "right"  # type: ignore[union-attr]
    assert system.watching >= 1


def test_wheel_directions_and_batches() -> None:
    layer, system = make()
    layer.wheel(5, 5, "down", 7, always)
    deltas = [e.delta for b in system.sent[1:] for e in b]  # type: ignore[union-attr]
    assert deltas == [-120] * 7 and [len(b) for b in system.sent[1:]] == [5, 2]
    layer.wheel(5, 5, "right", 1, always)
    last = system.sent[-1][0]
    assert isinstance(last, MouseEvent) and last.kind == "hwheel" and last.delta == 120
    layer.wheel(5, 5, "left", 1, always)
    assert system.sent[-1][0].delta == -120  # type: ignore[union-attr]
    layer.wheel(5, 5, "up", 1, always)
    assert system.sent[-1][0].delta == 120  # type: ignore[union-attr]
    for bad in (0, 31):
        with pytest.raises(DesktopError):
            layer.wheel(5, 5, "up", bad, always)


# -- text ----------------------------------------------------------------------


def test_chunking_keeps_surrogate_pairs_together() -> None:
    text = "ab" + "\U0001f600" * 5 + "cdefghij"
    chunks = plan_text(text)
    assert "".join(chunks) == text
    for chunk in chunks:
        assert len(chunk.encode("utf-16-le")) // 2 <= 8
        assert chunk.encode("utf-16-le").decode("utf-16-le") == chunk  # no lone surrogate
    assert plan_text("") == []


@pytest.mark.parametrize("bad", ["a\nb", "a\tb", "a\rb", "x\x1by", "a​b", "a‮b"])
def test_control_characters_are_refused(bad: str) -> None:
    with pytest.raises(DesktopError) as err:
        plan_text(bad)
    assert err.value.kind == "unsupported"


def test_type_text_sends_unicode_packets_in_chunks() -> None:
    layer, system = make()
    layer.type_text("héllo \U0001f600 wörld", always)
    assert len(system.sent) >= 2
    units = [e.unit for batch in system.sent for e in batch if not e.up]  # type: ignore[union-attr]
    text = b"".join(u.to_bytes(2, "little") for u in units).decode("utf-16-le")
    assert text == "héllo \U0001f600 wörld"
    assert all(e.vk == 0 for batch in system.sent for e in batch)  # type: ignore[union-attr]


def test_too_long_text_is_refused() -> None:
    layer, system = make()
    with pytest.raises(DesktopError):
        layer.type_text("a" * 1001, always)
    assert system.sent == []


# -- keys ----------------------------------------------------------------------

ALLOWED = [
    "enter",
    "tab",
    "shift+tab",
    "escape",
    "space",
    "backspace",
    "delete",
    "left",
    "up",
    "right",
    "down",
    "shift+left",
    "shift+up",
    "shift+right",
    "shift+down",
    "home",
    "end",
    "pageup",
    "pagedown",
    "ctrl+home",
    "ctrl+end",
    "f2",
    "f5",
    "ctrl+a",
    "ctrl+c",
    "ctrl+x",
    "ctrl+z",
    "ctrl+y",
    "ctrl+f",
    "ctrl+s",
    "ctrl+n",
    "ctrl+t",
    "ctrl+tab",
]


def test_chord_table_is_exactly_the_allowed_set() -> None:
    assert set(CHORDS) == set(ALLOWED)


@pytest.mark.parametrize(
    "bad",
    [
        "win", "win+d", "alt+f4", "alt+tab", "ctrl+w", "ctrl+v", "ctrl+alt+delete",
        "ctrl+alt+t", "ctrl+shift+backspace", "ctrl+shift+space", "ctrl+shift+n", "a", "",
    ],
)  # fmt: skip
def test_forbidden_chords_are_refused(bad: str) -> None:
    layer, system = make()
    with pytest.raises(DesktopError) as err:
        layer.key(bad, always)
    assert err.value.kind == "unsupported" and system.sent == []


def test_key_events_order_and_case() -> None:
    layer, system = make()
    layer.key(" Ctrl+A ", always)
    assert system.sent == [
        [KeyEvent(0x11)],
        [KeyEvent(0x41), KeyEvent(0x41, up=True)],
        [KeyEvent(0x11, up=True)],
    ]
    assert parse_chord("enter") == (0x0D,)


# -- abort and release ---------------------------------------------------------


def test_still_ok_false_stops_and_releases_held_keys() -> None:
    layer, system = make()
    answers = iter([True, False])
    with pytest.raises(DesktopError) as err:
        layer.key("ctrl+a", lambda: next(answers))
    assert err.value.kind == "transient"
    assert system.sent == [[KeyEvent(0x11)], [KeyEvent(0x11, up=True)]]


def test_still_ok_is_asked_before_each_batch_and_false_first_sends_nothing() -> None:
    layer, system = make()
    asked: list[int] = []

    def ok() -> bool:
        asked.append(1)
        return True

    layer.type_text("x" * 20, ok)
    assert len(asked) == len(system.sent) == 3
    layer2, system2 = make()
    with pytest.raises(DesktopError):
        layer2.click(1, 1, "left", lambda: False)
    assert system2.sent == []


def test_exception_in_still_ok_still_releases() -> None:
    layer, system = make()
    calls = iter([True])

    def flaky() -> bool:
        return next(calls)

    with pytest.raises(StopIteration):
        layer.key("shift+tab", flaky)
    assert system.sent[-1] == [KeyEvent(0x10, up=True)]


def test_held_modifier_refuses_every_kind_of_action() -> None:
    layer, system = make()
    system.held = True
    for act in (
        lambda: layer.click(1, 1, "left", always),
        lambda: layer.type_text("a", always),
        lambda: layer.key("enter", always),
        lambda: layer.wheel(1, 1, "up", 1, always),
    ):
        with pytest.raises(DesktopError) as err:
            act()
        assert err.value.kind == "transient"
    assert system.sent == []


# -- takeover ------------------------------------------------------------------


def test_own_injected_events_never_count() -> None:
    t = TakeoverTracker()
    t.on_move(0, 0, ours=False)
    t.on_move(500, 500, ours=True)
    t.on_press(ours=True)
    t.on_move(502, 501, ours=False)  # jitter around our last position
    assert not t.active


def test_jitter_is_ignored_but_a_real_move_counts() -> None:
    t = TakeoverTracker()
    t.on_move(100, 100, ours=False)
    for dx, dy in [(1, 0), (-2, 1), (JITTER_PX, 0), (0, -JITTER_PX), (2, 2)]:
        t.on_move(100 + dx, 100 + dy, False)
    assert not t.active
    t.on_move(100 + JITTER_PX + 1, 100, False)
    assert t.active


def test_click_wheel_or_key_always_counts_and_mark_idle_resets() -> None:
    t = TakeoverTracker()
    t.on_press(False)
    assert t.active
    t.mark_idle()
    assert not t.active
    t.on_move(10, 10, False)
    t.on_move(10, 11, False)
    assert not t.active  # anchor was taken at the last seen position


def test_mark_idle_uses_the_latest_position_as_anchor() -> None:
    t = TakeoverTracker()
    t.on_move(0, 0, False)
    t.on_move(300, 300, False)
    assert t.active
    t.mark_idle()
    t.on_move(301, 300, False)
    assert not t.active


def test_win32_input_reports_takeover_and_mark_idle() -> None:
    layer, system = make()
    assert not layer.user_active()
    layer._tracker.on_press(False)
    assert layer.user_active()
    layer.mark_idle()
    assert not layer.user_active()
    layer.close()
    assert system.closed


def test_foreign_injected_input_counts_as_a_takeover() -> None:
    t = TakeoverTracker()
    t.on_move(0, 0, ours=False)
    t.on_press(ours=False)  # an on-screen keyboard or AutoHotkey: injected but not our cookie
    assert t.active
    t2 = TakeoverTracker()
    t2.mark_idle((0, 0))
    t2.on_move(500, 500, ours=False)
    assert t2.active


def test_release_events_alone_never_count() -> None:
    t = TakeoverTracker()
    t.on_press(ours=False, up=True)
    assert not t.active
    t.on_press(ours=False, up=False)
    assert t.active


def test_anchor_comes_from_the_cursor_position_at_mark_idle() -> None:
    t = TakeoverTracker()
    t.mark_idle((100, 100))
    t.on_move(102, 101, ours=False)  # the very first event after mark_idle is already judged
    assert not t.active
    t.on_move(140, 100, ours=False)
    assert t.active
    layer, system = make()
    system.cursor = (300, 300)
    layer.mark_idle()
    layer._tracker.on_move(302, 301, ours=False)
    assert not layer.user_active()
    layer._tracker.on_move(330, 300, ours=False)
    assert layer.user_active()


def test_own_cookie_is_random_per_process_and_set_on_our_events() -> None:
    from deskpilot.desktop import pointer

    assert 0 < pointer._COOKIE < 1 << 31 and pointer._COOKIE & 1
    assert ctypes.c_uint32(pointer._COOKIE).value == pointer._COOKIE


def test_hook_recognizes_only_injected_events_with_exact_cookie() -> None:
    from deskpilot.desktop import pointer

    class User32:
        def CallNextHookEx(self, *args: object) -> int:
            return 0

    system = object.__new__(pointer.Win32InputSystem)
    system._u = User32()
    system._tracker = pointer.TakeoverTracker()
    info = pointer._KeyHook()
    info.flags = pointer._INJECTED_KEY
    info.dwExtraInfo = ctypes.c_uint32(pointer._COOKIE).value
    system._on_key(0, 0x100, ctypes.addressof(info))
    assert system._tracker.own_seen == 1
    assert not system._tracker.active
    info.flags = 0
    system._on_key(0, 0x100, ctypes.addressof(info))
    assert system._tracker.active
    system._tracker.mark_idle()
    info.flags = pointer._INJECTED_KEY
    info.dwExtraInfo = pointer._COOKIE ^ 2
    system._on_key(0, 0x100, ctypes.addressof(info))
    assert system._tracker.active
    assert system._tracker.reason == "injected_press"


def test_run_aborts_before_every_batch_while_the_tracker_is_active() -> None:
    layer, system = make()
    layer.mark_idle()
    system.tracker.on_press(ours=False)  # the person pressed a key
    with pytest.raises(DesktopError) as err:
        layer.click(10, 10, "left", always)  # still_ok says yes, the tracker says no
    assert err.value.kind == "transient" and system.sent == []
    layer.mark_idle()
    answers = []

    def person_acts_after_the_first_batch() -> bool:
        answers.append(1)
        if len(answers) == 2:
            system.tracker.on_press(ours=False)
        return True

    with pytest.raises(DesktopError):
        layer.click(10, 10, "left", person_acts_after_the_first_batch)
    assert len(system.sent) == 1  # only the move went out


def test_deaf_hook_aborts_the_action_and_releases() -> None:
    layer, system = make()
    system.deaf = True
    with pytest.raises(DesktopError, match="watcher"):
        layer.key("ctrl+a", always)
    assert system.sent == [[KeyEvent(0x11)], [KeyEvent(0x11, up=True)]]


def test_physically_held_button_or_key_is_waited_for_then_refused() -> None:
    system = FakeSystem()
    waits: list[float] = []
    layer = Win32Input(system, sleep=waits.append)
    polls = iter([True, True, False])
    system.person_holding = lambda: next(polls)  # type: ignore[method-assign]
    layer.click(5, 5, "left", always)  # let go after two polls: fine
    assert len(waits) >= 2 and system.sent
    system.held = True
    system.person_holding = lambda: True  # type: ignore[method-assign]
    sent = len(system.sent)
    with pytest.raises(DesktopError, match="held"):
        layer.click(5, 5, "left", always)
    assert len(system.sent) == sent


def test_dead_watcher_restart_leaves_the_tracker_active() -> None:
    from deskpilot.desktop.pointer import Win32InputSystem

    class Dead:
        def is_alive(self) -> bool:
            return False

    class Fake(Win32InputSystem):
        def __init__(self) -> None:  # no Windows needed
            self._thread = Dead()  # type: ignore[assignment]
            self._hooked = True
            self._thread_id = 0
            self.started = 0

        def close(self) -> None:
            self._thread = None
            self._hooked = False

        def _pump(self) -> None:
            self.started += 1
            self._hooked = True
            self._ready.set()

    import threading

    fake = Fake()
    fake._ready = threading.Event()
    tracker = TakeoverTracker()
    fake.watch(tracker)
    assert fake.started == 1 and tracker.active  # nothing may be sent until mark_idle()


# -- mock ----------------------------------------------------------------------


def test_mock_input_records_and_simulates() -> None:
    mock = MockInput()
    mock.click(1, 2, "left", always)
    mock.wheel(1, 2, "down", 3, always)
    mock.type_text("hello wörld!", always)
    mock.key("enter", always)
    assert mock.events[0] == ("click", 1, 2, "left")
    assert mock.events[1] == ("wheel", 1, 2, "down", 3)
    assert mock.typed == "hello wörld!" and mock.events[-1] == ("key", "enter")
    assert not mock.user_active()
    mock.simulate_takeover()
    assert mock.user_active()
    mock.mark_idle()
    assert not mock.user_active()
    with pytest.raises(DesktopError):
        mock.key("win+d", always)
    with pytest.raises(DesktopError):
        mock.type_text("a\nb", always)


def test_mock_input_still_ok_failure_and_batch_counts() -> None:
    mock = MockInput()
    with pytest.raises(DesktopError) as err:
        mock.click(1, 1, "left", lambda: False)
    assert err.value.kind == "transient" and mock.events == []
    asked: list[int] = []

    def counting() -> bool:
        asked.append(1)
        return True

    mock.click(1, 1, "left", counting)  # move + press
    mock.click(1, 1, "hover", counting)  # move
    mock.wheel(1, 1, "down", 7, counting)  # move + 5 + 2
    mock.key("ctrl+a", counting)  # modifier + tap
    mock.key("enter", counting)
    assert len(asked) == 2 + 1 + 3 + 2 + 1
    mock.fail_after = len(asked) + 1
    with pytest.raises(DesktopError):
        mock.click(2, 3, "left", always)  # the move went out, the press did not
    assert mock.events[-1] == ("move", 2, 3)


def test_mock_input_refuses_what_the_real_layer_refuses() -> None:
    mock = MockInput()
    for act in (
        lambda: mock.click(1, 1, "triple", always),  # type: ignore[arg-type]
        lambda: mock.click("1", 1, "left", always),  # type: ignore[arg-type]
        lambda: mock.wheel(1, 1, "sideways", 1, always),  # type: ignore[arg-type]
        lambda: mock.wheel(1, 1, "up", 99, always),
    ):
        with pytest.raises(DesktopError) as err:
            act()
        assert err.value.kind == "unsupported"
    mock.simulate_takeover()
    with pytest.raises(DesktopError) as taken:
        mock.click(1, 1, "left", always)
    assert taken.value.kind == "transient" and mock.events == []


# -- manual live check ---------------------------------------------------------


@pytest.mark.live
@pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("DESKPILOT_LIVE_INPUT") != "1",
    reason="manual: moves the real mouse; set DESKPILOT_LIVE_INPUT=1 on an idle desktop",
)
def test_live_real_input_manual() -> None:
    """Manual check, never run by the agent: hover, click and type into a tkinter window of
    this test while the person keeps hands off, then verify hooks see the person's input."""
    import tkinter

    from deskpilot.desktop.pointer import Win32InputSystem

    root = tkinter.Tk()
    entry = tkinter.Entry(root)
    entry.pack()
    root.geometry("300x80+80+80")
    root.update()
    layer = Win32Input(Win32InputSystem())
    try:
        layer.mark_idle()
        x = root.winfo_rootx() + entry.winfo_x() + 10
        y = root.winfo_rooty() + entry.winfo_y() + 10
        layer.click(x, y, "left", always)
        layer.type_text("hello wörld", always)
        root.update()
        assert entry.get() == "hello wörld"
        assert not layer.user_active()  # our own events are not a takeover
    finally:
        layer.close()
        root.destroy()


@pytest.mark.parametrize(("swapped", "left", "right"), [(0, 0x0002, 0x0008), (1, 0x0008, 0x0002)])
def test_a_left_click_stays_a_left_click_with_swapped_buttons(swapped, left, right):
    from types import SimpleNamespace

    from deskpilot.desktop import pointer

    system = object.__new__(pointer.Win32InputSystem)  # nothing is sent: only _build is used
    system._u = SimpleNamespace(GetSystemMetrics=lambda index: swapped if index == 23 else 0)
    flags = [
        system._build(pointer.MouseEvent("down", b), (0, 0, 100, 100)).u.mi.dwFlags
        for b in ("left", "right")
    ]
    assert flags == [left, right]


def test_takeover_reason_is_bounded_and_cleared() -> None:
    tracker = TakeoverTracker()
    tracker.mark_idle((0, 0))
    tracker.on_move(10, 0, False)
    assert tracker.reason == "movement"
    tracker.on_press(False, reason="keyboard")
    assert tracker.reason == "movement"
    tracker.mark_idle()
    assert tracker.reason is None
    tracker.on_press(False, reason="keyboard")
    assert tracker.reason == "keyboard"


def test_ui_events_do_not_clear_external_takeover() -> None:
    tracker = TakeoverTracker()
    tracker.set_ui_prompt(True)
    tracker.on_move(10, 10, False)
    tracker.on_move(50, 50, False, ui=True)
    tracker.on_press(False, reason="mouse", ui=True)
    tracker.on_press(False, reason="keyboard", ui=True)
    assert not tracker.active
    tracker.on_press(False, reason="mouse")
    tracker.on_move(60, 60, False, ui=True)
    tracker.on_press(False, ui=True)
    assert tracker.active and tracker.reason == "mouse"


def test_acknowledgement_preserves_new_activity() -> None:
    tracker = TakeoverTracker()
    tracker.on_press(False, reason="mouse")
    active, seq = tracker.snapshot()
    assert active
    tracker.on_press(False, reason="keyboard")
    tracker.acknowledge(seq)
    assert tracker.active


def test_ui_movement_during_input_is_not_suppressed() -> None:
    tracker = TakeoverTracker()
    tracker.mark_idle((0, 0))
    tracker.on_move(100, 100, False, ui=True)
    assert tracker.active


def test_injected_movement_has_bounded_reason() -> None:
    tracker = TakeoverTracker()
    tracker.mark_idle((0, 0))
    tracker.on_move(100, 0, False, injected=True)
    assert tracker.reason == "injected_movement"


def test_picture_pixels_map_once_with_scaling_and_negative_offset() -> None:
    area = Rect(-1800, 100, -600, 1000)
    win = AppWindow(1, 1, "a.exe", "a", "c", "t", area)
    shot = Shot("s", win, b"", 600, 450)
    assert shot.to_screen(0, 0) == (-1799, 101)
    assert shot.to_screen(300, 225) == (-1199, 551)
    assert shot.to_screen(599, 449) == (-601, 999)
    with pytest.raises(ValueError):
        shot.to_screen(600, 0)
