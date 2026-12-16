"""Screenshots: marks, scaling, refusals and the image store, all with an injected grabber."""

from __future__ import annotations

import ctypes
import io
import sys

import pytest
from PIL import Image, ImageDraw

from deskpilot.desktop.screen import (
    KEEP_SHOTS,
    MAX_MARKS,
    ImageStore,
    MockScreen,
    Win32Screen,
    data_url,
    estimate_tokens,
    fit_size,
    looks_black,
    screen_to_picture,
    select_marks,
)
from deskpilot.desktop.types import (
    SHOT_MAX_H,
    SHOT_MAX_W,
    AppWindow,
    DesktopError,
    Rect,
    UiElement,
)

AREA = Rect(100, 50, 500, 350)  # 400 x 300


def make_window(rect: Rect = AREA, **kw: object) -> AppWindow:
    fields: dict[str, object] = {
        "hwnd": 10,
        "pid": 5,
        "exe": "app.exe",
        "image": "c:\\app\\app.exe",
        "class_name": "Cls",
        "title": "t",
        "rect": rect,
        "foreground": True,
    }
    return AppWindow(**{**fields, **kw})  # type: ignore[arg-type]


def element(rect: Rect, key: str = "e", **kw: object) -> UiElement:
    return UiElement(key=key, role="button", name="n", rect=rect, **kw)  # type: ignore[arg-type]


class Windows:
    def __init__(self, *wins: AppWindow) -> None:
        self.wins = list(wins)

    def windows(self) -> list[AppWindow]:
        return self.wins

    def window(self, hwnd: int) -> AppWindow | None:
        return next((w for w in self.wins if w.hwnd == hwnd), None)

    def foreground(self) -> AppWindow | None:
        return self.wins[0] if self.wins else None

    def activate(self, win: AppWindow) -> bool:
        return True


class FakeGrabber:
    def __init__(self, printed: Image.Image | None, copied: Image.Image | None = None) -> None:
        self.printed, self.copied = printed, copied
        self.copy_calls = 0

    def print_window(self, hwnd: int, width: int, height: int) -> Image.Image | None:
        return self.printed

    def copy_screen(self, rect: Rect) -> Image.Image:
        self.copy_calls += 1
        assert self.copied is not None
        return self.copied


def colorful(width: int, height: int) -> Image.Image:
    image = Image.new("RGB", (width, height), (240, 240, 240))
    ImageDraw.Draw(image).rectangle((5, 5, width // 2, height // 2), fill=(30, 120, 200))
    return image


def decode(png: bytes) -> Image.Image:
    return Image.open(io.BytesIO(png)).convert("RGB")


def test_scaling_never_upscales_and_keeps_aspect() -> None:
    assert fit_size(400, 300) == (400, 300)
    assert fit_size(2560, 1600) == (1280, 800)
    assert fit_size(3840, 1080) == (1280, 360)
    w, h = fit_size(1000, 2000)
    assert h == SHOT_MAX_H and w == 400 and w <= SHOT_MAX_W


def test_estimate_tokens_formula() -> None:
    assert estimate_tokens(1280, 800) == 40 * 25 * 1.2
    assert estimate_tokens(33, 33) == 5  # ceil(2*2*1.2)


def test_capture_scales_and_encodes_png_in_memory() -> None:
    win = make_window(Rect(0, 0, 2560, 1600))
    screen = Win32Screen(Windows(win), FakeGrabber(colorful(2560, 1600)))
    shot = screen.capture(win)
    assert (shot.width, shot.height) == (1280, 800)
    assert decode(shot.png).size == (1280, 800)
    assert shot.png[:4] == b"\x89PNG"
    assert "PNG" not in repr(shot) and "\\x89" not in repr(shot)
    assert data_url(shot).startswith("data:image/png;base64,")


def test_small_window_is_not_upscaled() -> None:
    win = make_window(AREA)
    shot = Win32Screen(Windows(win), FakeGrabber(colorful(400, 300))).capture(win)
    assert (shot.width, shot.height) == (400, 300)


def test_round_trip_picture_screen_picture_within_one_pixel() -> None:
    win = make_window(Rect(-1920, 100, 640, 1380))  # negative monitor, scaled by 2
    shot = Win32Screen(Windows(win), FakeGrabber(colorful(2560, 1280))).capture(win)
    assert (shot.width, shot.height) == (1280, 640)
    for px, py in [(0, 0), (1, 1), (640, 320), (1279, 639), (333, 17)]:
        sx, sy = shot.to_screen(px, py)
        assert win.rect.contains(sx, sy)
        bx, by = screen_to_picture(shot, sx, sy)
        assert abs(bx - px) <= 1 and abs(by - py) <= 1


def test_marks_are_numbered_clipped_and_in_screen_pixels() -> None:
    win = make_window(AREA)
    inside = element(Rect(150, 100, 250, 140), "a")
    edge = element(Rect(450, 300, 600, 500), "b")  # sticks out of the window
    outside = element(Rect(900, 900, 950, 950), "c")
    off = element(Rect(150, 160, 250, 190), "d", offscreen=True)
    secret = element(Rect(150, 200, 250, 230), "e", password=True)
    shot = Win32Screen(Windows(win), FakeGrabber(colorful(400, 300))).capture(
        win, (inside, edge, outside, off, secret)
    )
    assert [(m.number, m.element_key) for m in shot.marks] == [(1, "a"), (2, "b")]
    assert shot.marks[0].rect == inside.rect
    assert shot.marks[1].rect == Rect(450, 300, 500, 350)


def test_marks_are_capped() -> None:
    elements = tuple(element(Rect(110, 60, 120, 70), f"k{i}") for i in range(MAX_MARKS + 25))
    assert len(select_marks(elements, AREA)) == MAX_MARKS


def test_mark_label_is_drawn_above_the_box_and_box_is_visible() -> None:
    win = make_window(AREA)
    plain = Image.new("RGB", (400, 300), (255, 255, 255))
    target = element(Rect(200, 150, 300, 200), "x")  # picture box (100,100)-(199,149)
    shot = Win32Screen(Windows(win), FakeGrabber(plain)).capture(win, (target,))
    picture = decode(shot.png)
    assert picture.getpixel((100, 120)) != (255, 255, 255)  # left border
    assert picture.getpixel((150, 120)) == (255, 255, 255)  # box interior untouched
    assert picture.getpixel((101, 90)) != (255, 255, 255)  # label above the box


def test_mark_label_goes_inside_when_no_room_above() -> None:
    win = make_window(AREA)
    plain = Image.new("RGB", (400, 300), (255, 255, 255))
    top = element(Rect(100, 50, 200, 100), "x")
    picture = decode(Win32Screen(Windows(win), FakeGrabber(plain)).capture(win, (top,)).png)
    assert picture.getpixel((4, 4)) != (255, 255, 255)


def test_password_fields_are_painted_over_marked_or_not() -> None:
    win = make_window(AREA)
    white = Image.new("RGB", (400, 300), (255, 255, 255))
    secret = element(Rect(200, 150, 300, 200), "p", password=True)
    offscreen_secret = element(Rect(110, 60, 150, 80), "q", password=True, offscreen=True)
    shot = Win32Screen(Windows(win), FakeGrabber(white)).capture(win, (secret, offscreen_secret))
    picture = decode(shot.png)
    assert picture.getpixel((150, 125)) != (255, 255, 255)
    assert picture.getpixel((20, 20)) != (255, 255, 255)
    assert shot.marks == ()


def test_password_painting_follows_the_scale() -> None:
    win = make_window(Rect(0, 0, 2560, 1600))
    white = Image.new("RGB", (2560, 1600), (255, 255, 255))
    secret = element(Rect(1000, 800, 1400, 900), "p", password=True)
    picture = decode(Win32Screen(Windows(win), FakeGrabber(white)).capture(win, (secret,)).png)
    assert picture.getpixel((600, 425)) != (255, 255, 255)
    assert picture.getpixel((400, 425)) == (255, 255, 255)


def test_black_detection() -> None:
    assert looks_black(Image.new("RGB", (100, 100), (0, 0, 0)))
    assert looks_black(Image.new("RGB", (100, 100), (5, 5, 5)))
    almost = Image.new("RGB", (100, 100), (0, 0, 0))
    almost.putpixel((3, 3), (255, 255, 255))
    assert looks_black(almost)
    assert not looks_black(colorful(100, 100))
    dark_ui = Image.new("RGB", (100, 100), (30, 30, 30))
    assert not looks_black(dark_ui)


def test_black_picture_is_refused_when_the_window_may_be_covered() -> None:
    win = make_window(AREA, foreground=False)
    black = Image.new("RGB", (400, 300), (0, 0, 0))
    grabber = FakeGrabber(black, colorful(400, 300))
    with pytest.raises(DesktopError) as err:
        Win32Screen(Windows(win), grabber).capture(win)
    assert err.value.kind == "unsupported" and "black" in err.value.message
    assert grabber.copy_calls == 0


def test_fallback_screen_copy_when_in_front_and_uncovered() -> None:
    win = make_window(AREA)
    other = make_window(Rect(900, 900, 1000, 1000), hwnd=11)  # does not overlap
    grabber = FakeGrabber(None, colorful(400, 300))
    shot = Win32Screen(Windows(other, win), grabber).capture(win)
    assert grabber.copy_calls == 1 and shot.width == 400


def test_fallback_refused_when_another_window_covers_it() -> None:
    win = make_window(AREA)
    cover = make_window(Rect(300, 200, 700, 600), hwnd=11)  # listed above, overlaps
    grabber = FakeGrabber(None, colorful(400, 300))
    with pytest.raises(DesktopError):
        Win32Screen(Windows(cover, win), grabber).capture(win)
    assert grabber.copy_calls == 0


def test_fallback_that_is_black_too_is_refused() -> None:
    win = make_window(AREA)
    black = Image.new("RGB", (400, 300), (0, 0, 0))
    with pytest.raises(DesktopError, match="black"):
        Win32Screen(Windows(win), FakeGrabber(black, black)).capture(win)


@pytest.mark.parametrize(
    ("changes", "kind"),
    [
        ({"minimized": True}, "unsupported"),
        ({"own": True}, "permission"),
        ({"elevated": True}, "permission"),
        ({"rect": Rect(0, 0, 0, 0)}, "unsupported"),
    ],
)
def test_refused_windows(changes: dict[str, object], kind: str) -> None:
    win = make_window(**{"rect": AREA, **changes})
    with pytest.raises(DesktopError) as err:
        Win32Screen(Windows(win), FakeGrabber(colorful(400, 300))).capture(win)
    assert err.value.kind == kind


def test_gone_or_replaced_window_is_not_found() -> None:
    win = make_window(AREA)
    with pytest.raises(DesktopError) as gone:
        Win32Screen(Windows(), FakeGrabber(colorful(400, 300))).capture(win)
    assert gone.value.kind == "not_found"
    replaced = make_window(AREA, pid=99)
    with pytest.raises(DesktopError) as other:
        Win32Screen(Windows(replaced), FakeGrabber(colorful(400, 300))).capture(win)
    assert other.value.kind == "not_found"


def test_store_keeps_newest_three_and_never_reuses_ids() -> None:
    store = ImageStore()
    win = make_window(AREA)
    shots = [store.add(win, b"x", 1, 1, ()) for _ in range(KEEP_SHOTS + 2)]
    assert len({s.shot_id for s in shots}) == len(shots)
    assert [store.get(s.shot_id) is not None for s in shots] == [False, False, True, True, True]
    assert store.get("nope") is None
    store.clear()
    assert all(store.get(s.shot_id) is None for s in shots)
    assert store.add(win, b"x", 1, 1, ()).shot_id not in {s.shot_id for s in shots}


def test_win32_screen_stores_its_shots() -> None:
    win = make_window(AREA)
    screen = Win32Screen(Windows(win), FakeGrabber(colorful(400, 300)))
    shot = screen.capture(win)
    assert screen.store.get(shot.shot_id) is shot


def test_mock_screen_makes_a_picture_with_marks_and_can_fail() -> None:
    win = make_window(AREA)
    mock = MockScreen(300, 200)
    shot = mock.capture(win, (element(Rect(110, 60, 160, 90), "k"),))
    assert (shot.width, shot.height) == (300, 200)
    assert decode(shot.png).size == (300, 200)
    assert shot.marks[0].element_key == "k" and mock.calls == [win]
    mock.error = DesktopError("transient", "boom")
    with pytest.raises(DesktopError):
        mock.capture(win)


@pytest.mark.live
@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_live_capture_of_a_window_the_test_creates() -> None:
    """Screenshot of a small tkinter window of this test only. No input is sent."""
    import tkinter

    from deskpilot.desktop.screen import per_monitor_dpi

    root = tkinter.Tk()
    try:
        root.geometry("320x200+60+60")
        tkinter.Label(root, text="live", bg="#c83232", fg="white", font=("Arial", 40)).pack(
            fill="both", expand=True
        )
        root.update()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        raw = (ctypes.c_long * 4)()
        with per_monitor_dpi():
            ctypes.windll.user32.GetWindowRect(hwnd, raw)
        rect = Rect(*raw)
        win = make_window(rect, hwnd=hwnd, foreground=False)
        shot = Win32Screen(Windows(win)).capture(
            win, (element(Rect(rect.left + 20, rect.top + 20, rect.left + 120, rect.top + 70)),)
        )
        picture = decode(shot.png)
        assert shot.width == rect.width and picture.size == (shot.width, shot.height)
        assert looks_black(picture) is False
        red, green, _ = picture.getpixel((shot.width - 20, shot.height - 20))
        assert red > 150 and green < 90
    finally:
        root.destroy()
