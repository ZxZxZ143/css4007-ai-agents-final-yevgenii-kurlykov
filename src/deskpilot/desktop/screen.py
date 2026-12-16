"""One window's screenshot with numbered marks (the last rung of the desktop ladder).

`Win32Screen` captures a single window, never the whole screen: PrintWindow with
PW_RENDERFULLCONTENT first; a copy of the window's screen rectangle only as a fallback, and only
when that exact window is in front and no other window's rectangle overlaps it (otherwise the
copy would show another program, so it is refused). Minimized, gone, own and elevated windows,
and black pictures (protected content, failed render), are refused with a `DesktopError`.

Everything is in physical pixels: the DPI context is set per thread around each call and
restored, never process-wide. Pictures live in memory only (`ImageStore` keeps the newest few);
nothing is written to disk and `repr` never holds picture bytes. Passwords are painted over in
every picture, marked or not. Window titles and element names are untrusted data.
"""

from __future__ import annotations

import base64
import contextlib
import ctypes
import io
import math
import secrets
import sys
import threading
from collections import OrderedDict
from collections.abc import Iterator
from typing import Final, Protocol

from PIL import Image, ImageDraw, ImageFont

from deskpilot.desktop.types import (
    SHOT_MAX_H,
    SHOT_MAX_W,
    AppWindow,
    DesktopError,
    Mark,
    Rect,
    Shot,
    UiElement,
    WindowSource,
)

MAX_MARKS: Final = 60
KEEP_SHOTS: Final = 3
MAX_CAPTURE_PIXELS: Final = 64_000_000
BLACK_LEVEL: Final = 8  # luminance up to this counts as black
BLACK_SHARE: Final = 0.98  # share of black pixels that makes a picture "black"
_LABEL_SIZE: Final = 14
_BOX_WIDTH: Final = 2
_PAINT: Final = (96, 96, 96)
_COLORS: Final = (
    (200, 30, 30),
    (20, 90, 220),
    (0, 120, 50),
    (190, 90, 0),
    (130, 30, 170),
    (0, 120, 140),
)


# -- pure helpers --------------------------------------------------------------


def estimate_tokens(width: int, height: int) -> int:
    """Rough image cost in tokens: 32 px tiles, plus 20% overhead."""
    return math.ceil(math.ceil(width / 32) * math.ceil(height / 32) * 1.2)


def data_url(shot: Shot) -> str:
    return "data:image/png;base64," + base64.b64encode(shot.png).decode("ascii")


def fit_size(width: int, height: int) -> tuple[int, int]:
    """Size after scaling into SHOT_MAX_W x SHOT_MAX_H; never upscaled."""
    scale = min(1.0, SHOT_MAX_W / width, SHOT_MAX_H / height)
    return max(1, round(width * scale)), max(1, round(height * scale))


def screen_to_picture(shot: Shot, x: int, y: int) -> tuple[int, int]:
    """The picture pixel that shows a screen point (inverse of `Shot.to_screen`)."""
    area = shot.window.rect
    px = int((x - area.left) * shot.width / area.width)
    py = int((y - area.top) * shot.height / area.height)
    return min(shot.width - 1, max(0, px)), min(shot.height - 1, max(0, py))


def looks_black(image: Image.Image) -> bool:
    """Entirely or almost uniformly black: protected content or a failed render."""
    gray = image.convert("L")
    dark = sum(gray.histogram()[: BLACK_LEVEL + 1])
    return dark >= BLACK_SHARE * gray.width * gray.height


def _clip(rect: Rect, area: Rect) -> Rect | None:
    clipped = Rect(
        max(rect.left, area.left),
        max(rect.top, area.top),
        min(rect.right, area.right),
        min(rect.bottom, area.bottom),
    )
    return clipped if clipped.width > 0 and clipped.height > 0 else None


def select_marks(elements: tuple[UiElement, ...], area: Rect) -> list[tuple[UiElement, Rect]]:
    """Elements that get a number: on screen, not passwords, inside the window; at most 60."""
    chosen: list[tuple[UiElement, Rect]] = []
    for element in elements:
        if element.offscreen or element.password:
            continue
        clipped = _clip(element.rect, area)
        if clipped is not None:
            chosen.append((element, clipped))
        if len(chosen) == MAX_MARKS:
            break
    return chosen


def _picture_box(rect: Rect, area: Rect, image: Image.Image) -> tuple[int, int, int, int]:
    sx, sy = image.width / area.width, image.height / area.height
    return (
        round((rect.left - area.left) * sx),
        round((rect.top - area.top) * sy),
        round((rect.right - area.left) * sx) - 1,
        round((rect.bottom - area.top) * sy) - 1,
    )


def _paint_passwords(image: Image.Image, area: Rect, elements: tuple[UiElement, ...]) -> None:
    draw = ImageDraw.Draw(image)
    for element in elements:
        clipped = _clip(element.rect, area) if element.password else None
        if clipped is not None:
            draw.rectangle(_picture_box(clipped, area, image), fill=_PAINT)


def _draw_marks(
    image: Image.Image, area: Rect, marks: list[tuple[UiElement, Rect]]
) -> tuple[Mark, ...]:
    """Boxes and number labels at the final picture size. A label sits above its box, outside
    it, and only goes inside the top-left corner when there is no room above."""
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=_LABEL_SIZE)
    result: list[Mark] = []
    for number, (element, rect) in enumerate(marks, start=1):
        color = _COLORS[number % len(_COLORS)]
        left, top, right, bottom = _picture_box(rect, area, image)
        draw.rectangle(
            (left, top, max(left, right), max(top, bottom)), outline=color, width=_BOX_WIDTH
        )
        text = str(number)
        _, _, text_w, text_h = draw.textbbox((0, 0), text, font=font)
        label_w, label_h = text_w + 6, text_h + 4
        x = min(left, max(0, image.width - label_w))
        y = top - label_h if top - label_h >= 0 else top
        draw.rectangle((x, y, x + label_w - 1, y + label_h - 1), fill=color)
        draw.text((x + 3, y + 1), text, fill=(255, 255, 255), font=font)
        result.append(Mark(number, rect, element.key))
    return tuple(result)


def compose(
    image: Image.Image, area: Rect, elements: tuple[UiElement, ...]
) -> tuple[bytes, int, int, tuple[Mark, ...]]:
    """Paint passwords, scale down, draw marks, encode PNG. `image` covers `area` exactly."""
    picture = image.convert("RGB")
    _paint_passwords(picture, area, elements)
    size = fit_size(*picture.size)
    if size != picture.size:
        picture = picture.resize(size, Image.Resampling.LANCZOS)
    marks = _draw_marks(picture, area, select_marks(elements, area))
    out = io.BytesIO()
    picture.save(out, format="PNG")
    return out.getvalue(), picture.width, picture.height, marks


# -- image store ---------------------------------------------------------------


class ImageStore:
    """The newest few shots of a run, in memory. Shot ids are random and never reused."""

    def __init__(self, keep: int = KEEP_SHOTS) -> None:
        self._keep = keep
        self._shots: OrderedDict[str, Shot] = OrderedDict()
        self._used: set[str] = set()
        self._lock = threading.Lock()

    def add(
        self, window: AppWindow, png: bytes, width: int, height: int, marks: tuple[Mark, ...]
    ) -> Shot:
        with self._lock:
            shot_id = secrets.token_urlsafe(9)
            while shot_id in self._used:
                shot_id = secrets.token_urlsafe(9)
            self._used.add(shot_id)
            shot = Shot(shot_id, window, png, width, height, marks)
            self._shots[shot_id] = shot
            while len(self._shots) > self._keep:
                self._shots.popitem(last=False)
            return shot

    def get(self, shot_id: str) -> Shot | None:
        with self._lock:
            return self._shots.get(shot_id)

    def clear(self) -> None:
        with self._lock:
            self._shots.clear()


# -- Win32 backend -------------------------------------------------------------


class Grabber(Protocol):
    def print_window(self, hwnd: int, width: int, height: int) -> Image.Image | None: ...

    def copy_screen(self, rect: Rect) -> Image.Image: ...


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


_DPI_PER_MONITOR_V2: Final = -4
_PW_RENDERFULLCONTENT: Final = 2
_SRCCOPY_CAPTUREBLT: Final = 0x40CC0020


def _user32() -> ctypes.WinDLL:
    if sys.platform != "win32":
        raise DesktopError("unsupported", "screenshots need Windows")
    dll = ctypes.WinDLL("user32", use_last_error=True)
    dll.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    dll.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    return dll


@contextlib.contextmanager
def per_monitor_dpi() -> Iterator[None]:
    """Per-monitor v2 DPI awareness for this thread only; the previous context is restored."""
    user32 = _user32()
    previous = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(_DPI_PER_MONITOR_V2))
    try:
        yield
    finally:
        if previous:
            user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(previous))


class Win32Grabber:
    """GDI capture of one window or one screen rectangle. Handles are always released."""

    def __init__(self) -> None:
        vp = ctypes.c_void_p
        self._u = _user32()
        self._g = ctypes.WinDLL("gdi32", use_last_error=True)
        self._u.GetDC.argtypes, self._u.GetDC.restype = [vp], vp
        self._u.ReleaseDC.argtypes = [vp, vp]
        self._u.PrintWindow.argtypes = [vp, vp, ctypes.c_uint]
        g = self._g
        g.CreateCompatibleDC.argtypes, g.CreateCompatibleDC.restype = [vp], vp
        g.CreateDIBSection.argtypes = [
            vp,
            ctypes.POINTER(_BitmapInfoHeader),
            ctypes.c_uint,
            ctypes.POINTER(vp),
            vp,
            ctypes.c_uint,
        ]
        g.CreateDIBSection.restype = vp
        g.SelectObject.argtypes, g.SelectObject.restype = [vp, vp], vp
        g.DeleteObject.argtypes = [vp]
        g.DeleteDC.argtypes = [vp]
        g.BitBlt.argtypes = [vp, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        g.BitBlt.argtypes += [vp, ctypes.c_int, ctypes.c_int, ctypes.c_uint]

    @contextlib.contextmanager
    def _surface(self, width: int, height: int) -> Iterator[tuple[int, ctypes.c_void_p]]:
        header = _BitmapInfoHeader(ctypes.sizeof(_BitmapInfoHeader), width, -height, 1, 32, 0)
        bits = ctypes.c_void_p()
        dc = self._g.CreateCompatibleDC(None)
        if not dc:
            raise DesktopError("transient", "could not create a drawing surface")
        bitmap = old = None
        try:
            bitmap = self._g.CreateDIBSection(
                dc, ctypes.byref(header), 0, ctypes.byref(bits), None, 0
            )
            if not bitmap or not bits.value:
                raise DesktopError("transient", "could not allocate the picture")
            old = self._g.SelectObject(dc, bitmap)
            yield dc, bits
        finally:
            if old:
                self._g.SelectObject(dc, old)
            if bitmap:
                self._g.DeleteObject(bitmap)
            self._g.DeleteDC(dc)

    @staticmethod
    def _image(bits: ctypes.c_void_p, width: int, height: int) -> Image.Image:
        raw = ctypes.string_at(bits.value, width * height * 4)
        return Image.frombuffer("RGB", (width, height), raw, "raw", "BGRX", 0, 1).copy()

    def print_window(self, hwnd: int, width: int, height: int) -> Image.Image | None:
        with per_monitor_dpi(), self._surface(width, height) as (dc, bits):
            if not self._u.PrintWindow(ctypes.c_void_p(hwnd), dc, _PW_RENDERFULLCONTENT):
                return None
            return self._image(bits, width, height)

    def copy_screen(self, rect: Rect) -> Image.Image:
        with per_monitor_dpi(), self._surface(rect.width, rect.height) as (dc, bits):
            screen = self._u.GetDC(None)
            if not screen:
                raise DesktopError("transient", "could not read the screen")
            try:
                ok = self._g.BitBlt(
                    dc,
                    0,
                    0,
                    rect.width,
                    rect.height,
                    screen,
                    rect.left,
                    rect.top,
                    _SRCCOPY_CAPTUREBLT,
                )
            finally:
                self._u.ReleaseDC(None, screen)
            if not ok:
                raise DesktopError("transient", "the screen copy failed")
            return self._image(bits, rect.width, rect.height)


# -- layers --------------------------------------------------------------------


def _refuse_black() -> DesktopError:
    return DesktopError(
        "unsupported",
        "the window picture is black (protected content or the window could not be rendered); "
        "use UI elements or the keyboard instead",
    )


class Win32Screen:
    """`ScreenLayer` for one window at a time. `windows` re-reads the window before capturing."""

    def __init__(
        self,
        windows: WindowSource,
        grabber: Grabber | None = None,
        store: ImageStore | None = None,
    ) -> None:
        self._windows = windows
        self._grabber = grabber
        self.store = store if store is not None else ImageStore()

    def _check(self, win: AppWindow) -> AppWindow:
        current = self._windows.window(win.hwnd)
        if current is None or not win.same_window(current):
            raise DesktopError("not_found", "the window is gone or was replaced")
        if current.own:
            raise DesktopError("permission", "DeskPilot's own windows are not captured")
        if current.elevated:
            raise DesktopError("permission", "the window runs with higher rights; not captured")
        if current.minimized:
            raise DesktopError(
                "unsupported", "the window is minimized; bring it to the front first"
            )
        area = current.rect
        if area.width <= 0 or area.height <= 0 or area.width * area.height > MAX_CAPTURE_PIXELS:
            raise DesktopError("unsupported", "the window has no usable size")
        return current

    def _fully_visible(self, win: AppWindow) -> bool:
        """In front, and no window listed above it overlaps its rectangle."""
        if not win.foreground:
            return False
        for other in self._windows.windows():
            if other.hwnd == win.hwnd:
                return True
            if _clip(other.rect, win.rect) is not None:
                return False
        return False

    def capture(self, win: AppWindow, marks: tuple[UiElement, ...] = ()) -> Shot:
        current = self._check(win)
        area = current.rect
        grabber = self._grabber or Win32Grabber()
        try:
            image = grabber.print_window(current.hwnd, area.width, area.height)
            if image is None or looks_black(image):
                if not self._fully_visible(current):
                    raise _refuse_black()
                image = grabber.copy_screen(area)
                if looks_black(image):
                    raise _refuse_black()
        except OSError as exc:
            raise DesktopError("transient", f"capture failed: {exc.__class__.__name__}") from exc
        png, width, height, placed = compose(image, area, marks)
        return self.store.add(current, png, width, height, placed)


class MockScreen:
    """In-memory `ScreenLayer`: a generated picture of a given size, no Windows needed.

    `capture` records the window in `calls`; set `error` to make it raise.
    """

    def __init__(
        self, width: int = 640, height: int = 400, store: ImageStore | None = None
    ) -> None:
        self.width, self.height = width, height
        self.store = store if store is not None else ImageStore()
        self.calls: list[AppWindow] = []
        self.error: DesktopError | None = None

    def capture(self, win: AppWindow, marks: tuple[UiElement, ...] = ()) -> Shot:
        self.calls.append(win)
        if self.error is not None:
            raise self.error
        image = Image.new("RGB", (self.width, self.height), (235, 235, 235))
        ImageDraw.Draw(image).line((0, 0, self.width, self.height), fill=(40, 90, 160), width=3)
        png, width, height, placed = compose(image, win.rect, marks)
        return self.store.add(win, png, width, height, placed)
