"""Screenshots: marks, scaling, refusals and the image store, all with an injected grabber."""

from __future__ import annotations

import ctypes
import dataclasses
import io
import sys
import threading
import time

import pytest
from PIL import Image, ImageDraw

from deskpilot.desktop.screen import (
    KEEP_SHOTS,
    MAX_ABANDONED,
    MAX_CAPTURE_PIXELS,
    MAX_MARKS,
    ImageStore,
    MockScreen,
    View,
    Win32Screen,
    data_url,
    estimate_tokens,
    fit_size,
    is_secret,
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
    Shot,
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


def element(rect: Rect, key: str = "e", role: str = "button", **kw: object) -> UiElement:
    return UiElement(key=key, role=role, name=kw.pop("name", "n"), rect=rect, **kw)  # type: ignore[arg-type]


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
    """`views` is the list of answers of `view()`, the last one repeats."""

    def __init__(
        self,
        printed: Image.Image | None,
        copied: Image.Image | None = None,
        views: list[View | None] | None = None,
    ) -> None:
        self.printed, self.copied = printed, copied
        self.views = views or [View(AREA, True, ())]
        self.copy_calls = 0

    def print_window(self, hwnd: int, area: Rect) -> Image.Image | None:
        return self.printed

    def copy_screen(self, rect: Rect) -> Image.Image:
        self.copy_calls += 1
        assert self.copied is not None
        return self.copied

    def view(self, hwnd: int) -> View | None:
        return self.views.pop(0) if len(self.views) > 1 else self.views[0]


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


def test_black_picture_is_refused_when_the_window_is_not_in_front() -> None:
    win = make_window(AREA, foreground=False)
    black = Image.new("RGB", (400, 300), (0, 0, 0))
    grabber = FakeGrabber(black, colorful(400, 300), views=[View(AREA, False, ())])
    with pytest.raises(DesktopError) as err:
        Win32Screen(Windows(win), grabber).capture(win)
    assert err.value.kind == "unsupported" and "black" in err.value.message
    assert grabber.copy_calls == 0


def test_fallback_screen_copy_when_in_front_and_uncovered() -> None:
    win = make_window(AREA)
    far = View(AREA, True, (Rect(900, 900, 1000, 1000),))  # a window above, but elsewhere
    grabber = FakeGrabber(None, colorful(400, 300), views=[far])
    shot = Win32Screen(Windows(win), grabber).capture(win)
    assert grabber.copy_calls == 1 and shot.width == 400


@pytest.mark.parametrize(
    "views",
    [
        [View(AREA, True, (Rect(300, 200, 700, 600),))],  # any visible window above (a tooltip)
        [View(AREA, False, ())],
        [None],
    ],
)
def test_fallback_refused_when_covered_behind_or_unknown(views: list[View | None]) -> None:
    win = make_window(AREA)
    grabber = FakeGrabber(None, colorful(400, 300), views=views)
    with pytest.raises(DesktopError):
        Win32Screen(Windows(win), grabber).capture(win)
    assert grabber.copy_calls == 0


def test_fallback_discarded_when_order_or_position_changes_during_the_copy() -> None:
    win = make_window(AREA)
    clear = View(AREA, True, ())
    for after in (View(Rect(0, 0, 400, 300), True, ()), View(AREA, True, (Rect(0, 0, 9, 9),))):
        grabber = FakeGrabber(None, colorful(400, 300), views=[clear, after])
        with pytest.raises(DesktopError) as err:
            Win32Screen(Windows(win), grabber).capture(win)
        assert err.value.kind == "transient" and grabber.copy_calls == 1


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


class Drifting(Windows):
    """The window moves after the first read."""

    def __init__(self, win: AppWindow) -> None:
        super().__init__(win)
        self.reads = 0

    def window(self, hwnd: int) -> AppWindow | None:
        self.reads += 1
        found = super().window(hwnd)
        if found is not None and self.reads > 1:
            return dataclasses.replace(found, rect=Rect(110, 50, 510, 350))
        return found


def test_window_that_moved_during_the_grab_is_refused() -> None:
    win = make_window(AREA)
    with pytest.raises(DesktopError) as err:
        Win32Screen(Drifting(win), FakeGrabber(colorful(400, 300))).capture(win)
    assert err.value.kind == "transient"


class Stuck:
    def __init__(self, release: threading.Event) -> None:
        self.release = release

    def print_window(self, hwnd: int, area: Rect) -> Image.Image | None:
        self.release.wait(5)
        return None

    def copy_screen(self, rect: Rect) -> Image.Image:
        raise AssertionError

    def view(self, hwnd: int) -> View | None:
        return None


def test_stuck_grab_times_out_and_stuck_threads_are_capped() -> None:
    win = make_window(AREA)
    release = threading.Event()
    screen = Win32Screen(Windows(win), Stuck(release), timeout=0.1)
    try:
        for _ in range(MAX_ABANDONED):
            with pytest.raises(DesktopError) as err:
                screen.capture(win)
            assert err.value.kind == "timeout"
        with pytest.raises(DesktopError, match="stuck"):
            screen.capture(win)
    finally:
        release.set()


def test_capture_pixel_cap() -> None:
    win = make_window(Rect(0, 0, 5000, 4000))
    with pytest.raises(DesktopError) as err:
        Win32Screen(Windows(win), FakeGrabber(None)).capture(win)
    assert err.value.kind == "unsupported" and MAX_CAPTURE_PIXELS == 16_000_000


@pytest.mark.parametrize(
    ("name", "automation_id", "role", "secret"),
    [
        ("Password", "", "edit", True),
        ("", "txtPin", "edit", True),
        ("Card CVV", "", "edit", True),
        ("Введите пароль", "", "edit", True),
        ("Код из SMS", "", "edit", True),
        ("", "new_password_field", "edit", True),
        ("Search", "", "edit", False),
        ("Shipping address", "", "edit", False),
        ("Password", "", "button", False),
    ],
)
def test_secret_detection_by_name_and_id(name: str, automation_id: str, role: str, secret: bool):
    el = UiElement("k", role, name, Rect(0, 0, 10, 10), automation_id=automation_id)
    assert is_secret(el) is secret


def test_secret_fields_are_painted_with_a_margin_before_marks() -> None:
    win = make_window(AREA)
    white = Image.new("RGB", (400, 300), (255, 255, 255))
    pin = element(Rect(200, 150, 300, 200), "pin", automation_id="txtPin", role="edit")
    shot = Win32Screen(Windows(win), FakeGrabber(white)).capture(win, (pin,))
    picture = decode(shot.png)
    assert [m.element_key for m in shot.marks] == ["pin"]  # marked, and still painted
    assert picture.getpixel((150, 125)) == (96, 96, 96)  # inside, under the box outline
    assert picture.getpixel((98, 98)) == (96, 96, 96)  # 4 px margin around (100..199, 100..149)
    assert picture.getpixel((90, 125)) == (255, 255, 255)


def test_password_beyond_the_mark_limit_is_still_painted() -> None:
    win = make_window(AREA)
    white = Image.new("RGB", (400, 300), (255, 255, 255))
    many = tuple(element(Rect(110, 60, 120, 70), f"k{i}") for i in range(MAX_MARKS + 20))
    secret = element(Rect(200, 150, 300, 200), "p", password=True)
    shot = Win32Screen(Windows(win), FakeGrabber(white)).capture(win, (*many, secret))
    assert len(shot.marks) == MAX_MARKS
    assert decode(shot.png).getpixel((150, 125)) == (96, 96, 96)


def test_capture_refused_when_a_secret_field_does_not_fit_the_window() -> None:
    win = make_window(AREA)
    white = Image.new("RGB", (400, 300), (255, 255, 255))
    stale = element(Rect(450, 300, 700, 400), "p", password=True)
    with pytest.raises(DesktopError) as err:
        Win32Screen(Windows(win), FakeGrabber(white)).capture(win, (stale,))
    assert err.value.kind == "transient"
    gone = element(Rect(450, 300, 700, 400), "p", password=True, offscreen=True)
    Win32Screen(Windows(win), FakeGrabber(white)).capture(win, (gone,))  # offscreen: no refusal


def test_mock_screen_applies_the_real_refusals_with_a_window_source() -> None:
    win = make_window(AREA)
    mock = MockScreen(windows=Windows(win))
    assert mock.capture(win).width == 640
    for changes, kind in (({"own": True}, "permission"), ({"minimized": True}, "unsupported")):
        bad = make_window(AREA, **changes)
        with pytest.raises(DesktopError) as err:
            MockScreen(windows=Windows(bad)).capture(bad)
        assert err.value.kind == kind
    with pytest.raises(DesktopError) as gone:
        MockScreen(windows=Windows()).capture(win)
    assert gone.value.kind == "not_found"
    with pytest.raises(DesktopError):
        MockScreen().capture(make_window(AREA, elevated=True))


@pytest.mark.live
@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_live_capture_crops_the_invisible_frame_exactly() -> None:
    """Screenshot of a small tkinter window of this test only (no input is sent): known colours
    sit at the four client corners; they must be at the right pixels of the picture."""
    import tkinter

    from deskpilot.desktop.screen import per_monitor_dpi

    user32, dwm = ctypes.windll.user32, ctypes.windll.dwmapi
    root = tkinter.Tk()
    try:
        root.geometry("320x200+60+60")
        corners = {
            (0.0, 0.0, "nw"): (255, 0, 0),
            (1.0, 0.0, "ne"): (0, 255, 0),
            (0.0, 1.0, "sw"): (0, 0, 255),
            (1.0, 1.0, "se"): (255, 255, 0),
        }
        for (rx, ry, anchor), (r, g, b) in corners.items():
            tkinter.Frame(root, bg=f"#{r:02x}{g:02x}{b:02x}", width=12, height=12).place(
                relx=rx, rely=ry, anchor=anchor
            )
        root.update()
        hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
        frame, client, origin = (ctypes.c_long * 4)(), (ctypes.c_long * 4)(), (ctypes.c_long * 2)()
        with per_monitor_dpi():
            dwm.DwmGetWindowAttribute(ctypes.c_void_p(hwnd), 9, frame, 16)  # extended frame
            user32.GetClientRect(ctypes.c_void_p(hwnd), client)
            user32.ClientToScreen(ctypes.c_void_p(hwnd), origin)
        area = Rect(*frame)
        win = make_window(area, hwnd=hwnd, foreground=False)
        result: list[Shot] = []
        worker = threading.Thread(
            target=lambda: result.append(Win32Screen(Windows(win)).capture(win))
        )
        worker.start()
        while worker.is_alive():  # the window belongs to this thread: keep serving its messages
            root.update()
            time.sleep(0.01)
        shot = result[0]
        picture = decode(shot.png)
        assert (shot.width, shot.height) == (area.width, area.height)
        left, top = origin[0] - area.left, origin[1] - area.top
        right, bottom = left + client[2] - 1, top + client[3] - 1
        assert picture.getpixel((left + 3, top + 3)) == (255, 0, 0)
        assert picture.getpixel((right - 3, top + 3)) == (0, 255, 0)
        assert picture.getpixel((left + 3, bottom - 3)) == (0, 0, 255)
        assert picture.getpixel((right - 3, bottom - 3)) == (255, 255, 0)
        assert picture.getpixel((left - 3, top - 3)) not in {(255, 0, 0), (0, 255, 0)}
    finally:
        root.destroy()


def test_crop_preserves_redaction_and_maps_to_full_window() -> None:
    from deskpilot.desktop.screen import compose

    win = make_window(Rect(-800, 100, 0, 700))
    secret = element(Rect(-600, 250, -400, 400), role="edit", password=True)
    button = element(Rect(-500, 350, -300, 500), key="button")
    image = Image.new("RGB", (400, 300), "white")
    png, width, height, marks = compose(image, win.rect, (secret, button), draw_marks=False)
    marked, _, _, marked_refs = compose(image, win.rect, (secret, button))
    assert marked_refs and marked != png
    store = ImageStore()
    original = store.add(win, png, width, height, marks)
    cropped = store.crop(original, (250, 250, 750, 750))
    assert (cropped.width, cropped.height) == (200, 150)
    assert cropped.window == win and not cropped.marks
    assert cropped.to_screen(0, 0) == original.to_screen(100, 75)
    assert cropped.to_screen(199, 149) == original.to_screen(299, 224)
    assert screen_to_picture(cropped, *cropped.to_screen(50, 40)) == (50, 40)
    with Image.open(io.BytesIO(cropped.png)) as image:
        assert image.getpixel((50, 30)) != (255, 255, 255)
        # Button outline would be drawn here on an annotated screenshot.
        assert image.getpixel((150, 100)) == (255, 255, 255)
