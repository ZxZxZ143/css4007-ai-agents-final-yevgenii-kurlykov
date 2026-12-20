"""Shared contract of the desktop control package: data passed between its parts and the layers.

The ladder is: an existing tool or command, then UI Automation elements (`UiaLayer`), then one
window's screenshot plus mouse and keyboard (`ScreenLayer`, `InputLayer`). Every layer has a real
Win32 implementation and an in-memory mock; tests and `mode="mock"` never reach Windows.

All rectangles and points are physical screen pixels (per-monitor DPI aware), so they may be
negative on a monitor left of the primary one. Names, values, titles and pictures come from other
programs: untrusted data that can never grant permission or choose a risk class downwards.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Final, Literal, Protocol

MAX_ELEMENTS: Final = 400  # read from one window, before filtering and paging
MAX_NAME_CHARS: Final = 120
MAX_VALUE_CHARS: Final = 200
SHOT_MAX_W: Final = 1280
SHOT_MAX_H: Final = 800
MAX_TYPE_CHARS: Final = 1000

ElementAction = Literal["invoke", "toggle", "select", "expand", "collapse", "focus", "set_text"]
ClickKind = Literal["left", "double", "right", "hover"]
ScrollDirection = Literal["up", "down", "left", "right"]


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    @property
    def center(self) -> tuple[int, int]:
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom


@dataclass(frozen=True)
class AppWindow:
    """One top-level window. Identity is re-read before acting.

    For a UWP frame, `exe`, `image` and `pid` are those of the real app. A window that still
    shows ApplicationFrameHost is unidentified and the policy refuses it.
    """

    hwnd: int
    pid: int
    exe: str  # lower-case file name of the process image, e.g. "notepad.exe"
    image: str  # full image path
    class_name: str
    title: str  # untrusted
    rect: Rect
    minimized: bool = False
    foreground: bool = False
    elevated: bool = False  # higher integrity than DeskPilot, or unknown
    own: bool = False  # DeskPilot itself or its console

    def same_window(self, other: AppWindow | None) -> bool:
        """Same handle and owner (title, position and state may have changed)."""
        return other is not None and (self.hwnd, self.pid, self.image, self.class_name) == (
            other.hwnd,
            other.pid,
            other.image,
            other.class_name,
        )


def value_tag_of(value: str) -> str:
    """Length and a short hash of a whole value: a change beyond the clipped text still shows."""
    return f"{len(value)}:{hashlib.sha256(value.encode('utf-8', 'replace')).hexdigest()[:12]}"


@dataclass(frozen=True)
class UiElement:
    """One UI Automation element as read in a snapshot. `key` is opaque, for its layer only."""

    key: str
    role: str  # "button", "edit", "checkbox", "menuitem", "tab", "listitem", "link", "text", ...
    name: str  # untrusted, at most MAX_NAME_CHARS
    rect: Rect
    value: str = ""  # untrusted, at most MAX_VALUE_CHARS; always empty for passwords
    value_tag: str = ""  # length + short hash of the FULL value (never shown); empty for secrets
    automation_id: str = ""
    enabled: bool = True
    offscreen: bool = False
    focused: bool = False
    password: bool = False
    checked: bool | None = None
    expanded: bool | None = None
    selected: bool | None = None
    actions: frozenset[ElementAction] = field(default_factory=frozenset)
    parent_name: str = ""  # nearest named container, e.g. the dialog or group title (untrusted)


@dataclass(frozen=True)
class UiSnapshot:
    window: AppWindow
    elements: tuple[UiElement, ...]
    truncated: bool = False  # more than MAX_ELEMENTS or the read time limit was hit


@dataclass(frozen=True)
class Mark:
    """A numbered box drawn on a screenshot. The model names the number, code knows the place."""

    number: int
    rect: Rect  # screen pixels
    element_key: str = ""


@dataclass(frozen=True)
class Shot:
    """One window's picture, kept in memory only (never written to disk, traced or logged)."""

    shot_id: str
    window: AppWindow  # as it was when captured; `window.rect` is the captured area
    png: bytes = field(repr=False)
    width: int = 0  # picture size after scaling
    height: int = 0
    marks: tuple[Mark, ...] = ()

    crop: tuple[int, int, int, int] | None = None

    def to_screen(self, x: int, y: int) -> tuple[int, int]:
        """A pixel of the picture as a screen point. Raises ValueError outside the picture."""
        if not (0 <= x < self.width and 0 <= y < self.height):
            raise ValueError("the point is outside the screenshot")
        area = self.window.rect
        ox, oy, sw, sh = self.crop or (0, 0, self.width, self.height)
        return (
            area.left + min(area.width - 1, int((x + ox + 0.5) * area.width / sw)),
            area.top + min(area.height - 1, int((y + oy + 0.5) * area.height / sh)),
        )


class DesktopError(Exception):
    """A layer could not do what was asked. `kind` matches the tool error kinds."""

    def __init__(
        self,
        kind: Literal["not_found", "permission", "unsupported", "transient", "timeout"],
        message: str,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message


class WindowSource(Protocol):
    def stroke_blocker(
        self, hwnd: int, area: Rect, *, ignored: frozenset[int] = frozenset()
    ) -> int | None: ...

    def move_own_away(self, avoid: Rect, *, only_hwnd: int | None = None) -> bool: ...

    def stroke_clear(self, hwnd: int, area: Rect) -> bool: ...

    def windows(self) -> list[AppWindow]:
        """Visible, uncloaked top-level windows, front to back."""
        ...

    def window(self, hwnd: int) -> AppWindow | None:
        """The current state of one window, or None when it is gone."""
        ...

    def foreground(self) -> AppWindow | None: ...

    def activate(self, win: AppWindow) -> bool:
        """Bring the window to the front (restoring it); True only when it really is in front."""
        ...


class UiaLayer(Protocol):
    def paint_canvas(self, win: AppWindow) -> tuple[Rect, tuple[int, ...]]: ...

    def snapshot(self, win: AppWindow) -> UiSnapshot: ...

    def recovery_identity(self, win: AppWindow, key: str) -> tuple[int, ...] | str | None: ...

    def perform(self, win: AppWindow, key: str, action: ElementAction, text: str = "") -> None:
        """Act through a UIA pattern after re-checking that the element is the one that was read."""
        ...

    def scroll(self, win: AppWindow, key: str, direction: ScrollDirection, pages: int) -> None: ...

    def read(self, win: AppWindow, key: str) -> UiElement | None:
        """The element as it is now (used to verify), or None when it is gone."""
        ...

    def element_at(self, x: int, y: int) -> UiElement | None: ...

    def focused(self) -> UiElement | None: ...

    def close(self) -> None: ...


class ScreenLayer(Protocol):
    def capture(
        self, win: AppWindow, marks: tuple[UiElement, ...] = (), *, draw_marks: bool = True
    ) -> Shot:
        """Picture of this window only, with numbered boxes on `marks`. Refuses black pictures."""
        ...


class InputLayer(Protocol):
    """Mouse and keyboard. `still_ok` is asked right before each event batch; False aborts."""

    def click(self, x: int, y: int, kind: ClickKind, still_ok: StillOk) -> None: ...

    def wheel(
        self, x: int, y: int, direction: ScrollDirection, notches: int, still_ok: StillOk
    ) -> None: ...

    def type_text(self, text: str, still_ok: StillOk) -> None: ...

    def key(self, chord: str, still_ok: StillOk) -> None:
        """One chord from the fixed table, e.g. "enter", "ctrl+a"."""
        ...

    def user_active(self) -> bool:
        """The person used the mouse or keyboard since the last `mark_idle()` or our own input."""
        ...

    def mark_idle(self) -> None:
        """Start watching from now (run start, after an approval click, after "Continue")."""
        ...


class StillOk(Protocol):
    def __call__(self) -> bool: ...
