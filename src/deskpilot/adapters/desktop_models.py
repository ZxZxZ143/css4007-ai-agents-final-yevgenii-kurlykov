"""Arguments and results of the desktop.* tools.

Window ids ("w3"), element refs ("e12") and picture ids are opaque ids issued by the run's
`DesktopRuntime`; the model never sees a raw handle. Names, titles, values and mark lines come
from other programs: they are listed in each tool's `untrusted_fields` and never grant anything.
"""

from __future__ import annotations

from typing import Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

WINDOW_ID: Final = r"^w\d{1,5}$"  # at most 6 characters
REF_ID: Final = r"^e\d{1,6}$"
SHOT_ID: Final = r"^[A-Za-z0-9_-]{1,40}$"
MAX_WHY_CHARS: Final = 200
MAX_TEXT_CHARS: Final = 1000

_WHY = Field(default=None, min_length=8, max_length=MAX_WHY_CHARS)


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class NoArgs(_Args):
    pass


class WindowArgs(_Args):
    window: str = Field(pattern=WINDOW_ID, max_length=6)


class UseArgs(WindowArgs):
    upgrade: bool = False


class ElementsArgs(WindowArgs):
    query: str | None = Field(default=None, min_length=1, max_length=80)
    offset: int = Field(default=0, ge=0, le=2000)


class ActArgs(_Args):
    ref: str = Field(pattern=REF_ID, max_length=7)
    action: Literal["invoke", "toggle", "select", "expand", "collapse", "focus"]


class SetTextArgs(_Args):
    ref: str = Field(pattern=REF_ID, max_length=7)
    text: str = Field(max_length=MAX_TEXT_CHARS)


class ScrollArgs(_Args):
    ref: str | None = Field(default=None, pattern=REF_ID, max_length=7)
    window: str | None = Field(default=None, pattern=WINDOW_ID, max_length=6)
    direction: Literal["up", "down", "left", "right"]
    pages: int = Field(default=1, ge=1, le=10)

    @model_validator(mode="after")
    def _one_target(self) -> Self:
        if (self.ref is None) == (self.window is None):
            raise ValueError("give exactly one of ref or window")
        return self


class PictureRegion(_Args):
    """Crop bounds in thousandths of the full picture, from its top-left corner."""

    left: int = Field(ge=0, le=999)
    top: int = Field(ge=0, le=999)
    right: int = Field(ge=1, le=1000)
    bottom: int = Field(ge=1, le=1000)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.left >= self.right or self.top >= self.bottom:
            raise ValueError("region bounds must be ordered")
        return self


class LookArgs(WindowArgs):
    why_not_elements: str | None = _WHY
    region: PictureRegion | None = None


class ClickArgs(_Args):
    shot_id: str = Field(pattern=SHOT_ID, max_length=40)
    mark: int | None = Field(default=None, ge=1, le=60)
    x: int | None = Field(default=None, ge=0, le=10000)
    y: int | None = Field(default=None, ge=0, le=10000)
    kind: Literal["left", "double", "right", "hover"] = "left"
    purpose: str | None = Field(default=None, min_length=1, max_length=MAX_WHY_CHARS)
    why_not_elements: str | None = _WHY

    @model_validator(mode="after")
    def _one_place(self) -> Self:
        by_point = self.x is not None and self.y is not None
        if (self.mark is None) == (not by_point) or (self.x is None) != (self.y is None):
            raise ValueError("give either mark, or both x and y")
        return self


class DragArgs(_Args):
    shot_id: str = Field(pattern=SHOT_ID, max_length=40)
    x1: int = Field(ge=0, le=10000)
    y1: int = Field(ge=0, le=10000)
    x2: int = Field(ge=0, le=10000)
    y2: int = Field(ge=0, le=10000)
    why_not_elements: str | None = _WHY


class TypeArgs(_Args):
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    window: str | None = Field(default=None, pattern=WINDOW_ID, max_length=6)
    why_not_elements: str | None = _WHY


class KeyArgs(_Args):
    chord: str = Field(min_length=1, max_length=40)
    window: str | None = Field(default=None, pattern=WINDOW_ID, max_length=6)
    why_not_elements: str | None = _WHY


class WindowInfo(BaseModel):
    id: str
    program: str
    title: str
    state: Literal["front", "open", "minimized"]
    controllable: bool
    reason: str = ""


class WindowsResult(BaseModel):
    windows: list[WindowInfo]
    more: int = 0


class UseResult(BaseModel):
    permission: str = "full_program"
    window: str
    program: str
    title: str
    front: bool


class ElementsResult(BaseModel):
    window: str
    title: str
    strategy: str = ""
    text: str
    total: int
    shown: int
    usable: int
    next_offset: int | None = None
    digest: str = ""  # what the whole window shows, no refs or keys: the graph compares it
    view: str = ""  # which view that digest is of (window, query, offset)


class ActionResult(BaseModel):
    """What one desktop action did. `changed` lines are read from the program: untrusted."""

    window: str
    changed: list[str] = Field(default_factory=list)
    effect: Literal["seen", "none"] = "none"
    verified: bool = False
    note: str = ""
    value: str = ""
    stroke_progress: Literal["changed", "unchanged", "unknown"] | None = None
    dialog_pending: bool = False
    controls: list[str] = Field(default_factory=list)


class LookResult(BaseModel):
    """A picture of one window. Only its id and size are here; the picture is in the image store."""

    shot_id: str
    window: str
    width: int
    height: int
    marks: list[str] = Field(default_factory=list)
    hidden_marks: int = 0
    digest: str = ""  # elements and pixels of the picture, for "nothing changed" checks
    view: str = ""
