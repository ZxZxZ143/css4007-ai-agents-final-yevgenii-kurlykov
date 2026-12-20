"""Per-run state of desktop control: ids, permissions, the ladder, hand-over and settling.

One `DesktopRuntime` belongs to one run. It creates the Windows layers lazily (mock layers in
mock mode), so importing DeskPilot never needs Pillow or comtypes. Nothing here decides risk: the
tools ask `deskpilot.desktop.policy` with state read from the layers, and the gate decides.

The ladder (code, not prompt): a window gets pictures, mouse and keyboard (`look`, `click`,
`type`, `key`) only after `desktop.elements` was read for it in this run AND one of
- the listing had at most DESKTOP_FEW_ELEMENTS usable elements, or
- an element action (act, set_text) on it failed or had no visible effect, or
- the model gave `why_not_elements` (a short reason, 8 to 200 chars, visible in the trace as a
  tool argument); the reason counts for that window until its elements are read again.

Hand-over: when the person touches the mouse or keyboard before or during an input action nothing
more is sent and `pause()` asks them. Only a yes continues; the interrupted action is never
repeated. Any other answer halts all desktop input for the run (`user_stopped` tells the graph
when the person stopped the run).
"""

from __future__ import annotations

import contextlib
import hashlib
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import count
from typing import Any, Final, Literal

from deskpilot.adapters.base import Lang, ToolError
from deskpilot.adapters.texts import one_line, quote
from deskpilot.desktop.policy import (
    DesktopSession,
    classify_element,
    is_paint_tool_toggle,
    window_problem,
)
from deskpilot.desktop.secret_fields import is_secret
from deskpilot.desktop.types import (
    MAX_VALUE_CHARS,
    AppWindow,
    DesktopError,
    InputLayer,
    Rect,
    ScreenLayer,
    Shot,
    StillOk,
    UiaLayer,
    UiElement,
    UiSnapshot,
    WindowSource,
)
from deskpilot.limits import (
    DESKTOP_FEW_ELEMENTS,
    DESKTOP_MAX_ACTIONS,
    DESKTOP_MAX_LISTINGS,
    DESKTOP_MAX_PICTURES,
    DESKTOP_SETTLE_S,
)
from deskpilot.policy.types import ActionRequest, RiskClass

Sig = tuple[str, str, str, str]
Counter = Literal["actions", "pictures", "listings"]
_CAPS: Final[dict[str, int]] = {
    "actions": DESKTOP_MAX_ACTIONS,
    "pictures": DESKTOP_MAX_PICTURES,
    "listings": DESKTOP_MAX_LISTINGS,
}
_POLL_S: Final = 0.1
_MAX_CHANGES: Final = 8
_MAX_AUTH: Final = 64
_CLEAR_PX: Final = 48
_MAX_FIELDS: Final = 2
LIST_AGAIN: Final = "call desktop.windows (and desktop.elements) again"


def read_key(el: UiElement) -> str:
    """What a field holds, for comparing: the tag of the whole value, else its text."""
    return el.value_tag or _norm(el.value)


def clipped(el: UiElement) -> bool:
    """The value is cut at the limit and no tag says what the rest is."""
    return not el.value_tag and len(el.value) >= MAX_VALUE_CHARS


def _norm(text: str) -> str:
    return " ".join(text.split())


def sig_of(el: UiElement) -> Sig:
    """What identifies an element across snapshots (keys are renewed by every snapshot)."""
    return el.role, el.name, el.automation_id, el.parent_name


def digest_of(elements: tuple[UiElement, ...]) -> str:
    """What a window shows, without refs or keys. Secret values never enter it."""
    rows = (
        (
            e.role,
            e.name,
            "" if is_secret(e) else (e.value_tag or e.value),
            e.checked,
            e.expanded,
            e.selected,
            e.enabled,
            e.offscreen,
        )
        for e in elements
    )
    return hashlib.sha256(repr(tuple(rows)).encode("utf-8")).hexdigest()[:16]


def interactive(el: UiElement) -> bool:
    return bool(el.actions - {"focus"})


def usable(el: UiElement) -> bool:
    return interactive(el) and el.enabled and not el.offscreen and not el.password


def center_inside(el: UiElement, win: AppWindow) -> bool:
    return win.rect.contains(*el.rect.center)


class UserStop:
    """Set when the person answered "stop" (or closed the window) during a hand-over."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def request(self) -> None:
        self._event.set()

    @property
    def requested(self) -> bool:
        return self._event.is_set()


class LazyImages:
    """The run's pictures. Pillow and the real `ImageStore` are loaded by the first desktop.look.

    `get` and `clear` are safe before that (nothing is stored); `deps.images` is this object, so
    the graph and the runner never need Pillow just to ask for a picture.
    """

    def __init__(self, store: Any = None) -> None:
        self._store = store
        self._lock = threading.Lock()

    def store(self) -> Any:
        with self._lock:
            if self._store is None:
                from deskpilot.desktop.screen import ImageStore

                self._store = ImageStore()
            return self._store

    def get(self, shot_id: str) -> Shot | None:
        store = self._store
        return store.get(shot_id) if store is not None else None  # type: ignore[no-any-return]

    def clear(self) -> None:
        store = self._store
        if store is not None:
            store.clear()


@dataclass(frozen=True)
class DesktopHooks:
    """Per-run replacements for the Windows layers (tests, the evaluation rig, demos)."""

    windows: WindowSource | None = None
    uia: UiaLayer | None = None
    screen: ScreenLayer | None = None
    input: InputLayer | None = None
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic


@dataclass(frozen=True)
class Entered:
    """Text DeskPilot put into one field, and what the field held right after."""

    typed: str
    key: str
    rect: Rect
    sole: bool  # the field holds nothing but DeskPilot's text


@dataclass
class _Win:
    win: AppWindow
    listed: bool = False
    usable: int = 0
    failed: bool = False
    why: str = ""
    digest: str | None = None
    last_focus: UiElement | None = None
    shots: set[str] = field(default_factory=set)
    own: dict[Sig, Entered] = field(default_factory=dict)  # fields DeskPilot wrote in
    recent: list[Sig] = field(default_factory=list)  # fields DeskPilot wrote, newest last


@dataclass(frozen=True)
class Ref:
    win_id: str
    key: str
    sig: Sig
    rect: Rect


@dataclass(frozen=True)
class MarkInfo:
    key: str
    sig: Sig
    enabled: bool
    element_rect: Rect  # as read in the snapshot taken for the picture
    mark_rect: Rect  # clipped to the window; its centre is the click point


@dataclass
class ShotInfo:
    win_id: str
    rect: Rect
    marks: dict[int, MarkInfo]
    items: tuple[UiElement, ...]  # the elements read right before the capture
    secrets: frozenset[tuple[Sig, Rect]] = frozenset()  # secret fields seen at the capture
    live: bool = True

    @property
    def known(self) -> tuple[Rect, ...]:
        return tuple(e.rect for e in self.items)


@dataclass(frozen=True)
class Before:
    title: str
    rect: Rect
    front: int
    siblings: frozenset[int]
    focus: Sig | None


@dataclass(frozen=True)
class Report:
    changed: list[str]
    effect: Literal["seen", "none"]
    dialog_pending: bool
    controls: tuple[UiElement, ...] = ()


class DesktopRuntime:
    def __init__(
        self,
        *,
        mode: Literal["mock", "real"] = "mock",
        language: Lang = "en",
        hooks: DesktopHooks | None = None,
        pause: Callable[[], bool] | None = None,
        stop: UserStop | None = None,
        cancel: threading.Event | None = None,
    ) -> None:
        self.mode = mode
        self.language: Lang = language
        self.session = DesktopSession()
        self.click_only_dispatch = False
        self.capture_bundle_dispatch = False
        self.stop = stop or UserStop()
        self._hooks = hooks or DesktopHooks()
        self._pause = pause
        self._cancel = cancel
        self._sleep, self._clock = self._hooks.sleep, self._hooks.clock
        self._windows: WindowSource | None = self._hooks.windows
        self._uia: UiaLayer | None = self._hooks.uia
        self._screen: ScreenLayer | None = self._hooks.screen
        self._input: InputLayer | None = self._hooks.input
        self._lock = threading.RLock()
        self._wins: dict[str, _Win] = {}
        self._listing_cache: tuple[float, AppWindow, UiSnapshot] | None = None
        self._refs: dict[str, Ref] = {}
        self._ref_by_key: dict[tuple[str, str], str] = {}
        self._shots: dict[str, ShotInfo] = {}
        self._auth: OrderedDict[str, tuple[Any, ...]] = OrderedDict()
        self._allowed = 0  # input batches that were let through in the current action
        self._used: dict[str, int] = dict.fromkeys(_CAPS, 0)
        self._ids = count(1)
        self._ref_ids = count(1)
        self._halted = False
        self._closed = False
        self._abort: str | None = None
        self.current: str | None = None
        self.recovery_evidence: tuple[str, str] | None = None
        self.timings: list[dict[str, Any]] = []
        self.images = LazyImages(getattr(self._hooks.screen, "store", None))

    @contextmanager
    def measure(self, operation: str) -> Iterator[None]:
        """Record duration and success; nested durations are inclusive and not additive."""
        start = time.perf_counter()
        ok = False
        try:
            yield
            ok = True
        finally:
            self.timings.append(
                {
                    "operation": operation,
                    "duration_ms": round((time.perf_counter() - start) * 1000, 3),
                    "ok": ok,
                }
            )

    def snapshot(self, win: AppWindow):
        self._listing_cache = None
        with self.measure("uia"):
            return self.uia.snapshot(win)

    def listing_snapshot(self, win: AppWindow, *, filtered: bool) -> tuple[UiSnapshot, bool]:
        """Reuse only a very recent observation of the same foreground window."""
        cached = self._listing_cache
        try:
            if self._input is None:
                return self.snapshot(win), False
            active = self._input.user_active()
            front = self.windows.foreground()
            if (
                filtered
                and cached is not None
                and not active
                and 0 <= self._clock() - cached[0] <= 5.0
                and cached[1].same_window(win)
                and cached[1].title == win.title
                and cached[1].rect == win.rect
                and not win.minimized
                and front is not None
                and front.same_window(win)
                and front.title == win.title
                and front.rect == win.rect
            ):
                return cached[2], True
            snap = self.snapshot(win)
            after = self.window_of(self.win_id(win))
            front = self.windows.foreground()
            if (
                not self._input.user_active()
                and front is not None
                and front.same_window(win)
                and after.same_window(win)
                and after.title == win.title
                and after.rect == win.rect
                and front.title == win.title
                and front.rect == win.rect
                and not after.minimized
            ):
                self._listing_cache = (self._clock(), win, snap)
            return snap, False
        except Exception:
            self._listing_cache = None
            raise

    # -- layers (created on first use) ------------------------------------------

    @contextmanager
    def guard(self) -> Iterator[None]:
        """A layer's DesktopError becomes a typed ToolError with its own message."""
        try:
            yield
        except DesktopError as exc:
            raise ToolError(exc.kind, exc.message) from None

    def _open(self) -> None:
        if self._closed:
            raise ToolError("permission", "The run has ended; desktop control is closed.")

    @staticmethod
    def _unsupported(exc: Exception) -> ToolError:
        if isinstance(exc, DesktopError):
            return ToolError(exc.kind, exc.message)
        needs = getattr(exc, "name", None) or "a library"
        return ToolError(
            "unsupported", f"desktop control needs {needs} (and Windows); it is not available here"
        )

    @property
    def windows(self) -> WindowSource:
        self._open()
        with self._lock:
            if self._windows is None:
                try:
                    if self.mode == "mock":
                        from deskpilot.desktop.windows import MockWindowSource

                        self._windows = MockWindowSource()
                    else:
                        from deskpilot.desktop.windows import Win32WindowSource

                        self._windows = Win32WindowSource()
                except (ImportError, DesktopError) as exc:
                    raise self._unsupported(exc) from None
            return self._windows

    @property
    def uia(self) -> UiaLayer:
        self._open()
        with self._lock:
            if self._uia is None:
                try:
                    if self.mode == "mock":
                        from deskpilot.desktop.uia import MockUia

                        self._uia = MockUia(self.windows)  # type: ignore[arg-type]
                    else:
                        from deskpilot.desktop.uia import ComtypesUia

                        self._uia = ComtypesUia(self.windows)
                except (ImportError, DesktopError) as exc:
                    raise self._unsupported(exc) from None
            return self._uia

    @property
    def screen(self) -> ScreenLayer:
        self._open()
        with self._lock:
            if self._screen is None:
                try:
                    store = self.images.store()
                except ImportError:
                    raise ToolError(
                        "unsupported", "pictures need Pillow, which is not installed"
                    ) from None
                try:
                    if self.mode == "mock":
                        from deskpilot.desktop.screen import MockScreen

                        self._screen = MockScreen(store=store)
                    else:
                        from deskpilot.desktop.screen import Win32Screen

                        self._screen = Win32Screen(self.windows, store=store)
                except (ImportError, DesktopError) as exc:
                    raise self._unsupported(exc) from None
            return self._screen

    @property
    def input(self) -> InputLayer:
        self._open()
        with self._lock:
            if self._input is None:
                try:
                    if self.mode == "mock":
                        from deskpilot.desktop.pointer import MockInput

                        self._input = MockInput()
                    else:
                        from deskpilot.desktop.pointer import Win32Input

                        self._input = Win32Input()
                except (ImportError, DesktopError) as exc:
                    raise self._unsupported(exc) from None
                with self.guard():
                    self._input.mark_idle()  # watching starts now: earlier input is no takeover
            return self._input

    # -- ids ---------------------------------------------------------------------

    def win_id(self, win: AppWindow) -> str:
        with self._lock:
            for wid, state in self._wins.items():
                if state.win.same_window(win):
                    state.win = win
                    return wid
            wid = f"w{next(self._ids)}"
            self._wins[wid] = _Win(win)
            return wid

    def state(self, wid: str) -> _Win:
        state = self._wins.get(wid)
        if state is None:
            raise ToolError("not_found", f"Unknown window id; {LIST_AGAIN}.")
        return state

    def window_of(self, wid: str, *, allow_problem: bool = False) -> AppWindow:
        """The window as it is now. Closed, replaced or never controllable ones are errors."""
        state = self.state(wid)
        try:
            cur = self.windows.window(state.win.hwnd)
        except DesktopError as exc:
            raise self._unsupported(exc) from None
        if cur is None:
            raise ToolError("not_found", f"The window {wid} was closed; {LIST_AGAIN}.")
        if not cur.same_window(state.win):
            raise ToolError("not_found", f"The window {wid} was replaced; {LIST_AGAIN}.")
        state.win = cur
        problem = None if allow_problem else window_problem(cur, self.language)
        if problem:
            raise ToolError("permission", problem)
        return cur

    def describe(self, win: AppWindow) -> str:
        return f"{quote(win.title, 60)} ({one_line(win.exe, 40, exact=True) or '?'})"

    def issue_ref(self, wid: str, el: UiElement) -> str:
        with self._lock:
            ref = self._ref_by_key.get((wid, el.key))
            if ref is None or self._refs[ref].sig != sig_of(el):
                ref = f"e{next(self._ref_ids)}"
                self._ref_by_key[(wid, el.key)] = ref
            self._refs[ref] = Ref(wid, el.key, sig_of(el), el.rect)
            return ref

    def ref(self, ref: str) -> Ref:
        found = self._refs.get(ref)
        if found is None:
            raise ToolError("not_found", "Unknown element id; call desktop.elements again.")
        return found

    def resolve(self, ref_id: str, win: AppWindow) -> UiElement:
        """The element as it is now: same identity as listed, else a clear "list again" error."""
        info = self.ref(ref_id)
        try:
            with self.measure("uia"):
                el = self.uia.read(win, info.key)
            if el is not None and sig_of(el) == info.sig:
                return el
            same = [e for e in self.snapshot(win).elements if sig_of(e) == info.sig]
        except DesktopError as exc:
            raise ToolError(exc.kind, exc.message) from None
        exact = [e for e in same if e.rect == info.rect] or same
        if len(exact) != 1:
            raise ToolError(
                "not_found", "The element changed or is gone; call desktop.elements again."
            )
        with self._lock:  # keys are renewed by every snapshot; the ref stays the same
            self._refs[ref_id] = Ref(info.win_id, exact[0].key, info.sig, exact[0].rect)
            self._ref_by_key[(info.win_id, exact[0].key)] = ref_id
        return exact[0]

    # -- pictures -----------------------------------------------------------------

    def add_shot(self, wid: str, shot: Shot, info: ShotInfo) -> None:
        with self._lock:
            self.drop_shots(wid)
            self._shots[shot.shot_id] = info
            self._wins[wid].shots.add(shot.shot_id)

    def drop_shots(self, wid: str) -> None:
        """One action per picture: every older picture of the window becomes unusable."""
        with self._lock:
            for shot_id in self._wins[wid].shots:
                self._shots[shot_id].live = False

    def shot(self, shot_id: str) -> tuple[Shot, ShotInfo]:
        info = self._shots.get(shot_id)
        shot = self.images.get(shot_id)
        if info is None or shot is None:
            raise ToolError(
                "not_found", "Unknown picture id; take a new picture with desktop.look."
            )
        if not info.live:
            raise ToolError(
                "not_found",
                "The picture is out of date (one action per picture); take a new one with"
                " desktop.look.",
            )
        return shot, info

    # -- permission and approvals ---------------------------------------------------

    def covers(self, action: ActionRequest) -> bool:
        """The gate's `app_session` hook: the program of the target has the needed permission."""
        try:
            args = dict(action.args)
            wid = args.get("window")
            if "ref" in args and args["ref"] is not None:
                wid = self.ref(str(args["ref"])).win_id
            elif "shot_id" in args:
                wid = self._shots[str(args["shot_id"])].win_id
            wid = wid or self.current
            if wid is None:
                return False
            win = self.window_of(str(wid), allow_problem=True)
            if action.tool == "desktop.look":
                return self.session.controls(win) and self.session.captures(win)
            if action.tool == "desktop.act" and args.get("action") == "toggle":
                if self.session.controls(win):
                    return True
                el = self.resolve(str(args.get("ref", "")), win)
                return self.session.clicks(win) and is_paint_tool_toggle(el, "toggle", win)
            if action.tool == "desktop.act" and args.get("action") == "select":
                if self.session.controls(win):
                    return True
                el = self.resolve(str(args.get("ref", "")), win)
                return (
                    self.session.clicks(win)
                    and el.role.lower() == "tab"
                    and bool(el.name.strip())
                    and usable(el)
                    and "select" in el.actions
                    and classify_element(el, "invoke", win) is RiskClass.MODIFY
                )
            if action.tool == "desktop.elements" or (
                action.tool == "desktop.act" and args.get("action") == "invoke"
            ):
                return self.session.controls(win) or self.session.clicks(win)
            return self.session.controls(win)
        except Exception:  # fail closed
            return False

    @property
    def has_permission(self) -> bool:
        """The person gave this run a per-program permission (for the approval channel)."""
        with self.session._lock:
            return bool(
                self.session._control or self.session._capture or self.session._click_windows
            )

    def require_control(self, win: AppWindow, *, clicks: bool = False) -> None:
        if not self.session.controls(win) and not (clicks and self.session.clicks(win)):
            if self.session.clicks(win):
                raise ToolError(
                    "permission",
                    "Limited window access. Request desktop.use with upgrade=true for fresh "
                    "approval of full program control.",
                )
            raise ToolError(
                "permission",
                "DeskPilot may not control this program yet; ask with desktop.use first.",
            )

    def remember(self, key: str, risk: Any, sig: tuple[Any, ...]) -> None:
        """What was shown for approval. A new proposal replaces it; `recall` uses it once."""
        self._auth.pop(key, None)
        self._auth[key] = (risk, sig)
        while len(self._auth) > _MAX_AUTH:
            self._auth.popitem(last=False)

    def recall(self, key: str) -> tuple[Any, tuple[Any, ...]]:
        found = self._auth.pop(key, None)
        if found is None:
            raise ToolError("permission", "The action was not prepared; propose it again.")
        return found  # type: ignore[return-value]

    # -- text DeskPilot wrote in this run ------------------------------------------------------

    def note_entered(
        self, wid: str, typed: str, after: UiElement, *, before: UiElement | None = None
    ) -> None:
        """Remember text DeskPilot put into a field, with what the field held right after.

        `before` is the field before keys were typed into it: earlier text of DeskPilot stays
        part of what a card shows, and text of the person stays the person's. Without it the
        text replaced the whole content.
        """
        state = self.state(wid)
        if not typed.strip() or is_secret(after):
            return
        sig = sig_of(after)
        sole = True
        if before is not None:
            sole = self.own_text(wid, before)
            earlier = state.own.get(sig)
            if earlier is not None and earlier.key == read_key(before):
                typed = earlier.typed + typed
        state.own[sig] = Entered(typed, read_key(after), after.rect, sole)
        state.recent = [*(s for s in state.recent if s != sig), sig][-_MAX_FIELDS:]

    def live_entered(self, wid: str, win: AppWindow) -> tuple[tuple[str, ...], bool]:
        """Texts DeskPilot entered that the SAME fields still hold now (read again right now).

        An entry is dropped when its field changed, is empty, is secret or is gone. When the
        window cannot be read, the entries are kept and the second value is True ("may still
        be in the field").
        """
        state = self.state(wid)
        if not state.recent:
            return (), False
        try:
            elements = self.snapshot(win).elements
        except DesktopError:
            return tuple(state.own[s].typed for s in state.recent if s in state.own), True
        kept: list[str] = []
        for sig in list(state.recent):
            noted = state.own[sig]
            found = [e for e in elements if sig_of(e) == sig]
            el = next((e for e in found if e.rect == noted.rect), found[0] if found else None)
            if el is None or is_secret(el) or read_key(el) != noted.key or not read_key(el):
                state.own.pop(sig, None)
                state.recent.remove(sig)
                continue
            kept.append(noted.typed)
        return tuple(kept), False

    def own_text(self, wid: str, el: UiElement) -> bool:
        """The field is empty or holds what DeskPilot put there (and nobody changed it)."""
        if not el.value and not el.value_tag:
            return True
        if clipped(el):
            return False  # the whole value is not known: ask
        known = self.state(wid).own.get(sig_of(el))
        return known is not None and known.sole and known.key == read_key(el)

    # -- caps and ladder ---------------------------------------------------------------

    def check_cap(self, kind: Counter) -> None:
        if self._used[kind] >= _CAPS[kind]:
            raise ToolError(
                "permission",
                f"The limit of {_CAPS[kind]} desktop {kind} for this run is reached; finish the"
                " task honestly with what is done.",
            )

    def spend(self, kind: Counter) -> None:
        self.check_cap(kind)
        if kind in ("actions", "pictures"):
            self._listing_cache = None
        self._used[kind] += 1

    def listed(self, wid: str, usable_count: int, digest: str, focus: UiElement | None) -> None:
        state = self.state(wid)
        state.listed, state.usable, state.digest, state.why = True, usable_count, digest, ""
        state.last_focus = focus

    def ladder(self, wid: str, why: str | None) -> None:
        """Raise a helpful error unless this window may use pictures, mouse and keyboard now."""
        state = self.state(wid)
        if not state.listed:
            raise ToolError(
                "permission",
                "Read the window's UI elements first with desktop.elements; pictures, mouse and"
                " keyboard come after that.",
            )
        if why:
            state.why = why.strip()
        if state.usable <= DESKTOP_FEW_ELEMENTS or state.failed or state.why:
            return
        raise ToolError(
            "permission",
            f"The window has {state.usable} usable UI elements: use desktop.act and"
            " desktop.set_text first. Pictures, mouse and keyboard are allowed when an element"
            f" action failed or had no visible effect, when a window has at most"
            f" {DESKTOP_FEW_ELEMENTS} usable elements, or when you give why_not_elements (a"
            " short reason, 8 to 200 characters).",
        )

    def element_outcome(self, wid: str, *, failed: bool) -> None:
        self.state(wid).failed = failed

    # -- run state, takeover, abort ------------------------------------------------------

    def check_run(self) -> None:
        if self._halted:
            raise self._halt_error()
        if self._cancel is not None and self._cancel.is_set():
            raise ToolError("permission", "The run was cancelled; nothing was sent.")

    def _halt_error(self) -> ToolError:
        return ToolError(
            "permission",
            "The person took over and did not allow DeskPilot to continue. Do not use the"
            " computer any more; finish with an honest report of what was done.",
        )

    def halt(self) -> None:
        self._halted = True
        self.images.clear()

    def takeover_error(self) -> ToolError:
        """Ask the person (blocking). Continue: read again. Anything else: halt all input."""
        reason_getter = getattr(self.input, "takeover_reason", None)
        reason = reason_getter() if callable(reason_getter) else None
        if reason not in {
            "movement",
            "mouse",
            "keyboard",
            "watcher_restart",
            "press",
            "injected_movement",
            "injected_press",
        }:
            reason = "unknown"
        acknowledge = getattr(self.input, "acknowledge_takeover", None)
        if callable(acknowledge):
            acknowledge()
        self.before_user()
        try:
            with self.measure("takeover"):
                go = self._pause is not None and self._pause() is True
        except Exception:  # the pause callback is user-interface code; fail closed
            go = False
        finally:
            self.after_user()
            if self.timings and self.timings[-1].get("operation") == "takeover":
                self.timings[-1]["reason"] = reason
        if not go:
            self.halt()
            return self._halt_error()
        return ToolError(
            "not_found",
            "The person used the computer, so this action was not repeated; read the window"
            " again (desktop.elements or desktop.look) before going on.",
        )

    def check_takeover(self) -> None:
        with self.guard():
            active = self.input.user_active()
        if active:
            raise self.takeover_error()

    def begin_input(self) -> None:
        self._allowed, self._abort = 0, None
        self._input_started = time.perf_counter()
        self._input_timing_start = len(self.timings)

    def input_error(self, exc: DesktopError, wid: str | None = None) -> ToolError:
        """Translate a stopped input action by the reason `still_ok` recorded.

        Pictures of the window stop being usable once anything may have been sent.
        """
        from deskpilot.desktop.pointer import WatcherTimeout

        if isinstance(exc, WatcherTimeout):
            candidates = self.timings[getattr(self, "_input_timing_start", len(self.timings)) :]
            record = next((r for r in reversed(candidates) if r.get("operation") == "click"), None)
            if record is None:
                started = getattr(self, "_input_started", time.perf_counter())
                record = {
                    "operation": "input",
                    "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                    "ok": False,
                }
                self.timings.append(record)
            record["reason"] = "watcher_timeout"
        reason, self._abort = self._abort, None
        sent = self._allowed > 0
        if sent and wid is not None:
            self.drop_shots(wid)
        try:
            active = self.input.user_active()
        except DesktopError:
            active = False
        if reason == "takeover" or (reason is None and active):
            return self.takeover_error()  # also when the person acted right after the check
        if reason == "cancel":
            return ToolError(
                "permission",
                "The run was cancelled; input stopped." + (" Part of it was sent." if sent else ""),
            )
        if reason in ("window", "focus"):
            return ToolError(
                "not_found",
                "The window or the focused element changed; "
                + (
                    "part of the input may already have been delivered."
                    if sent
                    else "nothing was sent."
                )
                + " Read the window again.",
            )
        return ToolError(exc.kind, exc.message)

    def activate(self, wid: str) -> AppWindow:
        """Bring the target in front again (the island may be on top) and re-read it."""
        win = self.window_of(wid)
        try:
            if not self.windows.activate(win):
                raise ToolError("not_found", "The window could not be brought to the front.")
        except DesktopError as exc:
            raise ToolError(exc.kind, exc.message) from None
        return self.window_of(wid)

    def own_covers(self, point: tuple[int, int]) -> bool:
        """DeskPilot's own (always-on-top) window is the top window at this screen point."""
        with self.guard():
            top = next(
                (w for w in self.windows.windows() if not w.minimized and w.rect.contains(*point)),
                None,
            )
        return top is not None and top.own

    def clear_own(self, point: tuple[int, int]) -> bool:
        """Move DeskPilot's own windows off the point (never another program's). True if clear."""
        mover = getattr(self.windows, "move_own_away", None)
        if mover is None:
            return False
        box = Rect(
            point[0] - _CLEAR_PX, point[1] - _CLEAR_PX, point[0] + _CLEAR_PX, point[1] + _CLEAR_PX
        )
        try:
            mover(box)
        except DesktopError:
            return False
        return not self.own_covers(point)

    def still_ok(
        self, wid: str, rect: Rect | None = None, focus: Callable[[], bool] | None = None
    ) -> StillOk:
        """Asked before every input batch. Never True by default: it re-reads the world."""
        base = self.state(wid).win

        def check() -> bool:
            if self._cancel is not None and self._cancel.is_set():
                self._abort = "cancel"
                return False
            try:
                active = self.input.user_active()
                cur = self.windows.window(base.hwnd)
            except (DesktopError, ToolError):
                self._abort = "window"
                return False
            if active:
                self._abort = "takeover"
                return False
            if (
                cur is None
                or not cur.same_window(base)
                or cur.own
                or cur.elevated
                or cur.minimized
                or not cur.foreground
                or window_problem(cur, self.language) is not None
                or (rect is not None and cur.rect != rect)
            ):
                self._abort = "window"
                return False
            if focus is not None and not focus():
                self._abort = "focus"
                return False
            self._allowed += 1
            return True

        return check

    def before_user(self) -> None:
        layer = self._input
        setter = getattr(layer, "set_ui_prompt", None)
        if callable(setter):
            setter(True)

    def after_user(self) -> None:
        """Invalidate the listing after an answer without discarding external activity."""
        self._listing_cache = None
        layer = self._input
        if layer is None:
            return
        setter = getattr(layer, "set_ui_prompt", None)
        if callable(setter):
            setter(False)
        # Never clear unrelated user input here.

    # -- what an action did -----------------------------------------------------------------

    def before(self, wid: str) -> Before:
        win = self.window_of(wid)
        with self.guard():
            everyone = self.windows.windows()
        front = next((w.hwnd for w in everyone if w.foreground), 0)
        focus = self.state(wid).last_focus
        return Before(
            win.title,
            win.rect,
            front,
            frozenset(w.hwnd for w in everyone if w.pid == win.pid),
            sig_of(focus) if focus else None,
        )

    def settle(self, hwnd: int) -> tuple[AppWindow | None, list[AppWindow]]:
        """Wait (shortly) until the window's title, place and the window count stop changing."""
        with self.measure("settle"), self.guard():
            return self._settle(hwnd)

    def _settle(self, hwnd: int) -> tuple[AppWindow | None, list[AppWindow]]:
        deadline, last = self._clock() + DESKTOP_SETTLE_S, None
        interval = _POLL_S
        while True:
            cur = self.windows.window(hwnd)
            everyone = self.windows.windows()
            now = (cur and (cur.title, cur.rect, cur.foreground), len(everyone))
            if now == last or self._clock() >= deadline:
                return cur, everyone
            if last is not None:
                interval = min(interval * 2, _POLL_S * 2)
            last = now
            self._sleep(min(interval, max(0.0, deadline - self._clock())))

    def report(self, wid: str, before: Before, *, pending: bool = False) -> Report:
        """Settle, then say what changed so the model needs no extra call to see the result."""
        state = self.state(wid)
        base = state.win
        cur, everyone = self.settle(base.hwnd)
        changed: list[str] = []
        if cur is None or not cur.same_window(base):
            changed.append("the window is gone")
        else:
            state.win = cur
            if cur.title != before.title:
                changed.append(f"title: {quote(before.title, 50)} -> {quote(cur.title, 50)}")
            if cur.rect != before.rect:
                changed.append("the window was moved or resized")
        for other in everyone:
            if other.pid == base.pid and other.hwnd not in before.siblings:
                changed.append(f"new window of the program: {quote(other.title, 50)}")
        front = next((w for w in everyone if w.foreground), None)
        if front is not None and front.hwnd != before.front and not front.own:
            changed.append(f"front window: {quote(front.title, 50)}")
        controls: tuple[UiElement, ...] = ()
        if cur is not None and cur.same_window(base) and not pending:
            with self.measure("verification"):
                updates, controls = self._read_back(wid, cur, before)
                changed.extend(updates)
        if pending:
            state.digest = None
        return Report(
            changed[:_MAX_CHANGES],
            "seen" if changed else "none",
            pending,
            controls,
        )

    def _read_back(
        self, wid: str, cur: AppWindow, before: Before
    ) -> tuple[list[str], tuple[UiElement, ...]]:
        state = self.state(wid)
        try:
            snap = self.snapshot(cur)
        except DesktopError:
            return [], ()
        out: list[str] = []
        digest = digest_of(snap.elements)
        if state.digest is not None and digest != state.digest:
            out.append("the window content changed")
        state.digest = digest
        focus = next((e for e in snap.elements if e.focused and not is_secret(e)), None)
        state.last_focus = focus
        if focus is not None and sig_of(focus) != before.focus:
            out.append(f"focus: {focus.role} {quote(focus.name, 50)}")
        return out, snap.elements

    # -- end of run -----------------------------------------------------------------------------

    def close(self) -> None:
        """Hooks, COM worker, pictures and permissions. Safe to call twice."""
        with self._lock:
            layers = (self._input, self._uia)
            self._input = self._uia = None
            self._closed = self._halted = True
            self.session = DesktopSession()
            self._listing_cache = None
            self._refs.clear()
            self._shots.clear()
        self.images.clear()
        restore = getattr(self._windows, "restore_own", None)
        if restore is not None:
            with contextlib.suppress(Exception):  # must not hide the run's real outcome
                restore()
        for layer in layers:
            setter = getattr(layer, "set_ui_prompt", None)
            if callable(setter):
                with contextlib.suppress(Exception):
                    setter(False)
            closer = getattr(layer, "close", None)
            if closer is not None:
                try:
                    closer()
                except Exception:  # cleaning up must not hide the run's real outcome
                    continue

    @property
    def user_stopped(self) -> bool:
        return self.stop.requested
