"""One window's screenshot with numbered marks (the last rung of the desktop ladder).

`Win32Screen` captures a single window, never the whole screen: PrintWindow with
PW_RENDERFULLCONTENT first (into a surface of the full GetWindowRect size, then cropped to the
visible frame, because the invisible resize borders are part of it); a copy of the window's
screen rectangle only as a fallback, and only when that exact window is in front and no visible
top-level window above it (found by our own enumeration: untitled, menus, tooltips, layered)
overlaps it, with position and order unchanged after the copy; otherwise the copy would show
another program and is refused. Minimized, gone, own and elevated windows, windows that are not
DPI aware on a scaled monitor, and black pictures (protected content, failed render) are refused
with a `DesktopError`. The grab runs in a worker thread with a timeout.

Everything is in physical pixels: the DPI context is set per thread around each call and
restored, never process-wide. Pictures live in memory only (`ImageStore` keeps the newest few);
nothing is written to disk and `repr` never holds picture bytes. Password fields, and edit fields
whose name or automation id says password, PIN, CVV, passcode or code, are painted over (with a
margin) before marks are drawn, marked or not, but only those that the caller passes in `marks`
as UI Automation elements: in a window without UI Automation elements nothing can be detected,
so such a window may show secrets. Window titles and element names are untrusted data.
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
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Final, Protocol

from PIL import Image, ImageDraw, ImageFont

from deskpilot.desktop.secret_fields import is_secret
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
MAX_CAPTURE_PIXELS: Final = 16_000_000
GRAB_TIMEOUT_S: Final = 3.0
MAX_ABANDONED: Final = 2  # stuck grab threads tolerated before captures are refused
PAINT_MARGIN: Final = 4  # physical pixels around a secret field
FIT_TOLERANCE: Final = 2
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
    ox, oy, sw, sh = shot.crop or (0, 0, shot.width, shot.height)
    px = int((x - area.left) * sw / area.width) - ox
    py = int((y - area.top) * sh / area.height) - oy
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


def _fits(rect: Rect, area: Rect) -> bool:
    return (
        rect.left >= area.left - FIT_TOLERANCE
        and rect.top >= area.top - FIT_TOLERANCE
        and rect.right <= area.right + FIT_TOLERANCE
        and rect.bottom <= area.bottom + FIT_TOLERANCE
    )


def _paint_secrets(image: Image.Image, area: Rect, elements: tuple[UiElement, ...]) -> None:
    """Fill every secret field (plus a margin). A field that does not fit the window means the
    element list is stale: the capture is refused instead of showing a secret."""
    draw = ImageDraw.Draw(image)
    for element in elements:
        rect = element.rect
        if not is_secret(element) or rect.width <= 0 or rect.height <= 0:
            continue
        if not element.offscreen and not _fits(rect, area):
            raise DesktopError(
                "transient", "element positions do not match the window; read the elements again"
            )
        grown = Rect(
            rect.left - PAINT_MARGIN,
            rect.top - PAINT_MARGIN,
            rect.right + PAINT_MARGIN,
            rect.bottom + PAINT_MARGIN,
        )
        clipped = _clip(grown, area)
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
    image: Image.Image, area: Rect, elements: tuple[UiElement, ...], *, draw_marks: bool = True
) -> tuple[bytes, int, int, tuple[Mark, ...]]:
    """Paint secret fields, scale down, draw marks, encode PNG. `image` covers `area` exactly."""
    picture = image.convert("RGB")
    _paint_secrets(picture, area, elements)
    size = fit_size(*picture.size)
    if size != picture.size:
        picture = picture.resize(size, Image.Resampling.LANCZOS)
    marks = _draw_marks(picture, area, select_marks(elements, area)) if draw_marks else ()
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

    def crop(self, shot: Shot, region: tuple[int, int, int, int]) -> Shot:
        """Crop an already redacted fresh picture using thousandths of its size."""
        left, top, right, bottom = region
        x1, y1 = left * shot.width // 1000, top * shot.height // 1000
        x2, y2 = right * shot.width // 1000, bottom * shot.height // 1000
        if x2 <= x1 or y2 <= y1:
            raise ValueError("crop is too small for this picture")
        with Image.open(io.BytesIO(shot.png)) as image:
            cropped = image.crop((x1, y1, x2, y2))
            out = io.BytesIO()
            cropped.save(out, format="PNG")
        result = Shot(
            shot.shot_id,
            shot.window,
            out.getvalue(),
            x2 - x1,
            y2 - y1,
            (),
            (x1, y1, shot.width, shot.height),
        )
        with self._lock:
            if self._shots.get(shot.shot_id) is not shot:
                raise ValueError("picture is no longer available")
            self._shots[shot.shot_id] = result
        return result

    def get(self, shot_id: str) -> Shot | None:
        with self._lock:
            return self._shots.get(shot_id)

    def discard(self, shot_id: str) -> None:
        with self._lock:
            self._shots.pop(shot_id, None)

    def clear(self) -> None:
        with self._lock:
            self._shots.clear()


# -- Win32 backend -------------------------------------------------------------


@dataclass(frozen=True)
class View:
    """Where a window is: its full rectangle, whether it is the front window, and the
    rectangles of all visible top-level windows above it (front to back)."""

    rect: Rect
    in_front: bool
    above: tuple[Rect, ...]


class Grabber(Protocol):
    def print_window(self, hwnd: int, area: Rect) -> Image.Image | None:
        """The picture of `area` (the visible frame) rendered by the window itself."""
        ...

    def copy_screen(self, rect: Rect) -> Image.Image: ...

    def view(self, hwnd: int) -> View | None: ...


class _RectStruct(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long)]
    _fields_ += [("right", ctypes.c_long), ("bottom", ctypes.c_long)]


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
_GW_HWNDNEXT, _GA_ROOT, _DWMWA_CLOAKED = 2, 2, 14
_MAX_WINDOWS: Final = 4000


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
        u = self._u
        u.GetWindowRect.argtypes = [vp, ctypes.POINTER(_RectStruct)]
        u.GetTopWindow.argtypes, u.GetTopWindow.restype = [vp], vp
        u.GetWindow.argtypes, u.GetWindow.restype = [vp, ctypes.c_uint], vp
        u.IsWindowVisible.argtypes = [vp]
        u.GetForegroundWindow.restype = vp
        u.GetAncestor.argtypes, u.GetAncestor.restype = [vp, ctypes.c_uint], vp
        u.GetWindowDpiAwarenessContext.argtypes = [vp]
        u.GetWindowDpiAwarenessContext.restype = vp
        u.GetAwarenessFromDpiAwarenessContext.argtypes = [vp]
        u.MonitorFromWindow.argtypes, u.MonitorFromWindow.restype = [vp, ctypes.c_uint], vp
        self._shcore = ctypes.WinDLL("shcore")
        self._shcore.GetDpiForMonitor.argtypes = [vp, ctypes.c_int, *[ctypes.c_void_p] * 2]
        self._dwm = ctypes.WinDLL("dwmapi")
        self._dwm.DwmGetWindowAttribute.argtypes = [vp, ctypes.c_uint, vp, ctypes.c_uint]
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

    def _window_rect(self, hwnd: int) -> Rect | None:
        raw = _RectStruct()
        if not self._u.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(raw)):
            return None
        return Rect(raw.left, raw.top, raw.right, raw.bottom)

    def _scaling_problem(self, hwnd: int) -> bool:
        """A window that is not per-monitor aware on a scaled monitor is drawn at another size."""
        u = self._u
        awareness = u.GetAwarenessFromDpiAwarenessContext(
            u.GetWindowDpiAwarenessContext(ctypes.c_void_p(hwnd))
        )
        if awareness >= 2:
            return False
        monitor = u.MonitorFromWindow(ctypes.c_void_p(hwnd), 2)
        dpi_x, dpi_y = ctypes.c_uint(96), ctypes.c_uint(96)
        if self._shcore.GetDpiForMonitor(monitor, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y)):
            return True
        return dpi_x.value != (u.GetDpiForSystem() if awareness == 1 else 96)

    def print_window(self, hwnd: int, area: Rect) -> Image.Image | None:
        with per_monitor_dpi():
            full = self._window_rect(hwnd)
            if full is None or not (
                full.left <= area.left
                and full.top <= area.top
                and full.right >= area.right
                and full.bottom >= area.bottom
            ):
                raise DesktopError("transient", "the window moved; try again")
            if self._scaling_problem(hwnd):
                raise DesktopError(
                    "unsupported", "the window is not DPI aware on a scaled monitor; not captured"
                )
            with self._surface(full.width, full.height) as (dc, bits):
                if not self._u.PrintWindow(ctypes.c_void_p(hwnd), dc, _PW_RENDERFULLCONTENT):
                    return None
                image = self._image(bits, full.width, full.height)
        left, top = area.left - full.left, area.top - full.top
        return image.crop((left, top, left + area.width, top + area.height))

    def view(self, hwnd: int) -> View | None:
        u = self._u
        with per_monitor_dpi():
            own = self._window_rect(hwnd)
            if own is None:
                return None
            above: list[Rect] = []
            current = u.GetTopWindow(None)
            for _ in range(_MAX_WINDOWS):
                if not current:
                    return None
                if current == hwnd:
                    break
                rect = self._window_rect(current)
                if rect and rect.width > 0 and rect.height > 0 and self._visible(current):
                    above.append(rect)
                current = u.GetWindow(ctypes.c_void_p(current), _GW_HWNDNEXT)
            else:
                return None
            front = u.GetAncestor(u.GetForegroundWindow(), _GA_ROOT) == hwnd
            return View(own, bool(front), tuple(above))

    def _visible(self, hwnd: int) -> bool:
        if not self._u.IsWindowVisible(ctypes.c_void_p(hwnd)):
            return False
        cloaked = ctypes.c_int(0)
        self._dwm.DwmGetWindowAttribute(
            ctypes.c_void_p(hwnd), _DWMWA_CLOAKED, ctypes.byref(cloaked), 4
        )
        return not cloaked.value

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


def refuse_unsuitable(win: AppWindow) -> None:
    """Own, elevated and minimized windows are never captured."""
    if win.own:
        raise DesktopError("permission", "DeskPilot's own windows are not captured")
    if win.elevated:
        raise DesktopError("permission", "the window runs with higher rights; not captured")
    if win.minimized:
        raise DesktopError("unsupported", "the window is minimized; bring it to the front first")


def check_capturable(source: WindowSource, win: AppWindow) -> AppWindow:
    """Re-read the window and refuse it when it is gone, replaced or unsuitable."""
    current = source.window(win.hwnd)
    if current is None or not win.same_window(current):
        raise DesktopError("not_found", "the window is gone or was replaced")
    refuse_unsuitable(current)
    area = current.rect
    if area.width <= 0 or area.height <= 0 or area.width * area.height > MAX_CAPTURE_PIXELS:
        raise DesktopError("unsupported", "the window has no usable size")
    return current


class _Bounded:
    """Runs one call in a daemon thread with a timeout. Threads that never come back are
    counted; too many of them and further captures are refused."""

    def __init__(self, timeout: float = GRAB_TIMEOUT_S, cap: int = MAX_ABANDONED) -> None:
        self._timeout, self._cap = timeout, cap
        self._stuck: list[threading.Thread] = []

    def run[T](self, call: Callable[[], T]) -> T:
        self._stuck = [t for t in self._stuck if t.is_alive()]
        if len(self._stuck) >= self._cap:
            raise DesktopError("transient", "earlier captures are still stuck; try again later")
        done: list[tuple[T | None, BaseException | None]] = []

        def work() -> None:
            try:
                done.append((call(), None))
            except BaseException as exc:  # handed over to the caller
                done.append((None, exc))

        worker = threading.Thread(target=work, name="deskpilot-grab", daemon=True)
        worker.start()
        worker.join(self._timeout)
        if not done:
            self._stuck.append(worker)
            raise DesktopError("timeout", "the window did not deliver its picture in time")
        value, error = done[0]
        if error is not None:
            raise error
        return value  # type: ignore[return-value]


class Win32Screen:
    """`ScreenLayer` for one window at a time. `windows` re-reads the window before and after."""

    def __init__(
        self,
        windows: WindowSource,
        grabber: Grabber | None = None,
        store: ImageStore | None = None,
        timeout: float = GRAB_TIMEOUT_S,
    ) -> None:
        self._windows = windows
        self._grabber = grabber
        self._bounded = _Bounded(timeout)
        self.store = store if store is not None else ImageStore()

    def _grab(self, grabber: Grabber, hwnd: int, area: Rect) -> Image.Image:
        """Runs in the worker thread: only the grabber is touched here."""
        try:
            image = grabber.print_window(hwnd, area)
            if image is None or looks_black(image):
                image = self._copy_if_uncovered(grabber, hwnd, area)
        except OSError as exc:
            raise DesktopError("transient", f"capture failed: {exc.__class__.__name__}") from exc
        if image.size != (area.width, area.height):
            raise DesktopError("transient", "the picture does not match the window; try again")
        return image

    @staticmethod
    def _clear_view(grabber: Grabber, hwnd: int, area: Rect) -> View | None:
        view = grabber.view(hwnd)
        if view is None or not view.in_front or any(_clip(r, area) for r in view.above):
            return None
        return view

    def _copy_if_uncovered(self, grabber: Grabber, hwnd: int, area: Rect) -> Image.Image:
        before = self._clear_view(grabber, hwnd, area)
        if before is None:
            raise _refuse_black()
        image = grabber.copy_screen(area)
        if grabber.view(hwnd) != before:
            raise DesktopError("transient", "the window moved or was covered during the copy")
        if looks_black(image):
            raise _refuse_black()
        return image

    def capture_local(self, win: AppWindow, elements: tuple[UiElement, ...]) -> Image.Image:
        """Capture redacted pixels locally without marks or image-store persistence."""
        current = check_capturable(self._windows, win)
        area = current.rect
        grabber = self._grabber
        if grabber is None:
            grabber = self._grabber = Win32Grabber()
        image = self._bounded.run(lambda: self._grab(grabber, current.hwnd, area)).convert("RGB")
        after = self._windows.window(current.hwnd)
        if after is None or not current.same_window(after) or after.rect != area or after.minimized:
            raise DesktopError("transient", "the window changed while it was captured; try again")
        _paint_secrets(image, area, elements)
        return image

    def capture(
        self, win: AppWindow, marks: tuple[UiElement, ...] = (), *, draw_marks: bool = True
    ) -> Shot:
        current = check_capturable(self._windows, win)
        area = current.rect
        grabber = self._grabber
        if grabber is None:
            grabber = self._grabber = Win32Grabber()
        image = self._bounded.run(lambda: self._grab(grabber, current.hwnd, area))
        after = self._windows.window(current.hwnd)
        if after is None or not current.same_window(after) or after.rect != area or after.minimized:
            raise DesktopError("transient", "the window changed while it was captured; try again")
        png, width, height, placed = compose(image, area, marks, draw_marks=draw_marks)
        return self.store.add(current, png, width, height, placed)


class MockScreen:
    """In-memory `ScreenLayer`: a generated picture of a given size, no Windows needed.

    With `windows` (a `WindowSource`) it applies the same refusals as `Win32Screen` (gone,
    replaced, own, elevated, minimized, no usable size) and captures the window as read from the
    source; without it only the own/elevated/minimized flags of the given window are refused.
    `capture` records the window in `calls`; set `error` to make it raise.
    """

    def __init__(
        self,
        width: int = 640,
        height: int = 400,
        store: ImageStore | None = None,
        windows: WindowSource | None = None,
    ) -> None:
        self.width, self.height = width, height
        self.store = store if store is not None else ImageStore()
        self.windows = windows
        self.calls: list[AppWindow] = []
        self.error: DesktopError | None = None

    def capture(
        self, win: AppWindow, marks: tuple[UiElement, ...] = (), *, draw_marks: bool = True
    ) -> Shot:
        self.calls.append(win)
        if self.error is not None:
            raise self.error
        if self.windows is not None:
            win = check_capturable(self.windows, win)
        else:
            refuse_unsuitable(win)
        image = Image.new("RGB", (self.width, self.height), (235, 235, 235))
        ImageDraw.Draw(image).line((0, 0, self.width, self.height), fill=(40, 90, 160), width=3)
        png, width, height, placed = compose(image, win.rect, marks, draw_marks=draw_marks)
        return self.store.add(win, png, width, height, placed)
