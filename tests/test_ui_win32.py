import pytest

from deskpilot.ui import win32
from deskpilot.ui.win32 import IslandBox, Rect


def test_region_rect_scales_css_px_to_device_px() -> None:
    box = IslandBox(x=187, y=12, w=126, h=36, radius=18)
    rect, radius = win32.region_rect(box, 1.5, 750, 990, pad_css=0) or (None, 0)
    assert rect == Rect(280, 18, 470, 72)  # 187*1.5=280.5 -> floor, 313*1.5=469.5 -> ceil
    assert radius == 27


def test_region_rect_pads_for_the_outline() -> None:
    rect, radius = win32.region_rect(IslandBox(100, 12, 100, 36, 18), 1.0, 500, 660) or (None, 0)
    assert rect == Rect(99, 11, 201, 49)
    assert radius == 19


def test_region_rect_clamps_to_the_window() -> None:
    box = IslandBox(x=-20, y=-5, w=600, h=900, radius=30)  # spring overshoot beyond the window
    rect, _ = win32.region_rect(box, 1.0, 500, 660) or (None, 0)
    assert rect == Rect(0, 0, 500, 660)


def test_region_rect_radius_never_exceeds_half_the_size() -> None:
    _, radius = win32.region_rect(IslandBox(10, 10, 20, 20, 500), 1.0, 500, 660) or (None, 0)
    assert radius == 11  # (20 + 2 px pad) // 2


@pytest.mark.parametrize(
    "box",
    [
        IslandBox(0, 0, 0, 10, 5),
        IslandBox(0, 0, 10, -1, 5),
        IslandBox(float("nan"), 0, 10, 10, 5),
        IslandBox(0, 0, float("inf"), 10, 5),
        IslandBox(900, 900, 10, 10, 5),  # entirely outside the window
    ],
)
def test_region_rect_rejects_invalid_or_outside_boxes(box: IslandBox) -> None:
    assert win32.region_rect(box, 1.0, 500, 660) is None


def test_region_rect_rejects_bad_scale() -> None:
    assert win32.region_rect(IslandBox(0, 0, 10, 10, 5), 0, 500, 660) is None


def test_top_centre_uses_the_work_area() -> None:
    work = Rect(0, 0, 1920, 1032)
    assert win32.top_centre(work, 500, 8) == (710, 8)
    assert win32.top_centre(Rect(-1920, 40, 0, 1040), 500, 8) == (-1210, 48)


def test_parse_hotkey() -> None:
    mods, vk = win32.parse_hotkey("Ctrl+Alt+Space")
    assert mods == win32.MOD_CONTROL | win32.MOD_ALT
    assert vk == 0x20
    assert win32.parse_hotkey("ctrl+shift+k") == (win32.MOD_CONTROL | win32.MOD_SHIFT, ord("K"))
    assert win32.parse_hotkey("win+f5") == (win32.MOD_WIN, 0x74)


@pytest.mark.parametrize("spec", ["", "space", "ctrl+", "ctrl+nope", "hyper+k", "ctrl+f13", "+k"])
def test_parse_hotkey_rejects_bad_specs(spec: str) -> None:
    with pytest.raises(ValueError, match="hotkey"):
        win32.parse_hotkey(spec)


def test_style_names() -> None:
    flags = win32.WS_EX_TOOLWINDOW | win32.WS_EX_TOPMOST | 0x1
    assert win32.style_names(flags) == ["WS_EX_TOPMOST", "WS_EX_TOOLWINDOW"]


def test_window_helpers_fail_clearly_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(win32, "IS_WINDOWS", False)
    monkeypatch.setattr(win32, "_libs", None)
    with pytest.raises(win32.Win32Unavailable):
        win32.find_window("x")
    with pytest.raises(win32.Win32Unavailable):
        win32.work_area()


def test_hotkey_listener_is_a_noop_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(win32, "IS_WINDOWS", False)
    listener = win32.HotkeyListener("ctrl+alt+space", lambda: None)
    assert listener.start() is False
    listener.stop()  # nothing to stop; must not raise


def test_the_emergency_stop_hotkey_parses_and_differs_from_the_chat_hotkey() -> None:
    stop = win32.parse_hotkey("ctrl+shift+backspace")
    assert stop == (win32.MOD_CONTROL | win32.MOD_SHIFT, 0x08)
    assert stop != win32.parse_hotkey("ctrl+shift+space")
    assert win32.parse_hotkey("Shift+CTRL+Backspace") == stop
    with pytest.raises(ValueError):
        win32.parse_hotkey("ctrl+shift+delete")  # only the keys that are needed
