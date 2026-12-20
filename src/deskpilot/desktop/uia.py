"""UI Automation layer: read a window's controls and act on them through UIA patterns.

Structure, from the outside in:

* `ComtypesUia` implements `UiaLayer`. It owns the logic that must be right and is tested without
  Windows: role words, text cleaning, element choice and order, password handling, identity
  checks, key bookkeeping, timeouts.
* `_Worker` runs every COM call on one dedicated MTA thread (a queue, like the browser session).
  Each call has a timeout. When it expires the caller gets `DesktopError("timeout")`, the stuck
  thread is abandoned and the next call starts a fresh one, so a hung app never hangs DeskPilot.
* `UiaBackend` is the COM-level surface (`_ComBackend` for real, a fake one in tests). It returns
  plain `RawElement` records; comtypes is imported only when a backend is created.

Everything read from an application is untrusted data. Password fields are marked, their value is
never read into an element, and `set_text` is never offered or allowed for them.

`perform("invoke")` on a button that opens a modal dialog may not return until the dialog closes.
The call is limited to `CALL_TIMEOUT_S`; when the limit passes while the invoke itself was running,
the action counts as performed and `ComtypesUia.last_perform_pending` is True after the call
(false for every other outcome). The caller must then re-read the window instead of trusting a
result. `MockUia` has the same attribute.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import ctypes
import functools
import importlib.util
import itertools
import queue
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any, Final, Protocol

from deskpilot.desktop.secret_fields import is_secret
from deskpilot.desktop.types import (
    MAX_ELEMENTS,
    MAX_NAME_CHARS,
    MAX_TYPE_CHARS,
    MAX_VALUE_CHARS,
    AppWindow,
    DesktopError,
    ElementAction,
    Rect,
    ScrollDirection,
    UiElement,
    UiSnapshot,
    WindowSource,
    value_tag_of,
)
from deskpilot.desktop.windows import (
    MockWindowSource,
    Win32WindowSource,
    clean_text,
    physical_pixels,
)

CALL_TIMEOUT_S: Final = 3.0
SNAPSHOT_TIMEOUT_S: Final = 5.0
TREE_BUDGET_S: Final = 4.0  # the backend stops reading and reports truncation after this
MAX_RAW_NODES: Final = 2500
MAX_SCROLL_PAGES: Final = 10
MAX_ENTRIES: Final = 2000
MAX_PARENT_HOPS: Final = 64
_GA_ROOT: Final = 2
_GA_ROOTOWNER: Final = 3
MAX_STUCK_WORKERS: Final = 4  # abandoned threads that are still inside a hung call
_CONNECTION_TIMEOUT_MS: Final = 2000
_TRANSACTION_TIMEOUT_MS: Final = 2500

_ROLES: Final[dict[int, str]] = {
    50000: "button",
    50001: "calendar",
    50002: "checkbox",
    50003: "combobox",
    50004: "edit",
    50005: "link",
    50006: "image",
    50007: "listitem",
    50008: "list",
    50009: "menu",
    50010: "menubar",
    50011: "menuitem",
    50012: "progressbar",
    50013: "radiobutton",
    50014: "scrollbar",
    50015: "slider",
    50016: "spinner",
    50017: "statusbar",
    50018: "tablist",
    50019: "tab",
    50020: "text",
    50021: "toolbar",
    50022: "tooltip",
    50023: "tree",
    50024: "treeitem",
    50025: "custom",
    50026: "group",
    50027: "thumb",
    50028: "datagrid",
    50029: "dataitem",
    50030: "document",
    50031: "splitbutton",
    50032: "window",
    50033: "pane",
    50034: "header",
    50035: "headeritem",
    50036: "table",
    50037: "titlebar",
    50038: "separator",
    50039: "appbar",
}


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


_INTERACTIVE_ROLES: Final = _words(
    "button checkbox combobox edit link listitem menuitem radiobutton slider spinner splitbutton "
    "tab treeitem dataitem document scrollbar headeritem"
)
_TEXT_FIELD_ROLES: Final = _words("edit document combobox spinner custom dataitem")
_TEXT_ROLES: Final = _words("text image progressbar statusbar tooltip")
_CONTAINER_ROLES: Final = _words(
    "window pane group toolbar menu menubar list tree table datagrid tablist document statusbar "
    "titlebar header"
)
_ZERO: Final = Rect(0, 0, 0, 0)


def role_of(control_type: int) -> str:
    return _ROLES.get(control_type, "unknown")


@dataclass(frozen=True)
class RawElement:
    """One element as the backend read it, before cleaning and filtering."""

    handle: Any = field(repr=False)
    runtime_id: tuple[int, ...]
    control_type: int
    name: str = ""
    value: str = field(default="", repr=False)
    automation_id: str = ""
    rect: Rect = _ZERO
    enabled: bool = True
    offscreen: bool = False
    focused: bool = False
    focusable: bool = False
    password: bool = False
    read_only: bool = False
    toggle: int | None = None  # 0 off, 1 on, 2 indeterminate
    expand: int | None = None  # 0 collapsed, 1 expanded, 2 partial, 3 leaf
    selected: bool | None = None
    patterns: frozenset[str] = field(default_factory=frozenset)  # invoke toggle ... (see below)
    parent: int = -1  # index in the same list; -1 for a root
    hwnd: int = 0  # the element's own native window handle, 0 when it has none


# pattern names used in RawElement.patterns: invoke, toggle, selection_item, expand_collapse,
# value, scroll


class UiaBackend(Protocol):
    """COM-level operations. Called only on the worker thread."""

    def tree(self, hwnd: int, budget_s: float) -> tuple[list[RawElement], bool]:
        """Control-view elements of the window and its popups, document order; truncated flag."""
        ...

    def paint_canvas(self, hwnd: int, pid: int) -> tuple[Rect, tuple[int, ...]]:
        """Find one verified Paint canvas or raise."""
        ...

    def passwords(self, hwnd: int) -> list[RawElement]:
        """EVERY password element of the window and its popups, whatever the size of the tree.

        Must raise when the search could not be completed. Values are never read.
        """
        ...

    def root_of(self, handle: Any) -> int:
        """Top-level window (owner chain followed) that holds the element; 0 when unknown."""
        ...

    def container_of(self, handle: Any) -> str:
        """Live name of the nearest named container above the element, as `parent_names` gives
        it for a snapshot; "" when there is none or it cannot be read."""
        ...

    def reread(self, handle: Any) -> RawElement | None: ...

    def act(self, handle: Any, action: ElementAction, text: str) -> None: ...

    def scroll(self, handle: Any, direction: ScrollDirection, pages: int) -> None: ...

    def at_point(self, x: int, y: int) -> tuple[RawElement, int] | None:
        """The element under a screen point and its top-level window (see `root_of`)."""
        ...

    def focus_owner(self) -> tuple[RawElement, int] | None: ...

    def close(self) -> None: ...


# -- pure logic -------------------------------------------------------------------------


def actions_of(raw: RawElement) -> frozenset[ElementAction]:
    """What can be done to the element, derived from its patterns and state.

    `set_text` only for roles that really are text fields: some programs publish a (writable
    looking) value pattern on title bars and the like.
    """
    if not raw.enabled:
        return frozenset()
    found: set[ElementAction] = set()
    if "invoke" in raw.patterns:
        found.add("invoke")
    if "toggle" in raw.patterns:
        found.add("toggle")
    if "selection_item" in raw.patterns:
        found.add("select")
    if "expand_collapse" in raw.patterns and raw.expand in (0, 2):
        found.add("expand")
    if "expand_collapse" in raw.patterns and raw.expand in (1, 2):
        found.add("collapse")
    if raw.focusable:
        found.add("focus")
    editable = role_of(raw.control_type) in _TEXT_FIELD_ROLES
    if "value" in raw.patterns and editable and not raw.read_only and not raw.password:
        found.add("set_text")
    return frozenset(found)


def to_element(raw: RawElement, key: str, parent_name: str = "") -> UiElement:
    element = UiElement(
        key=key,
        role=role_of(raw.control_type),
        name=clean_text(raw.name, MAX_NAME_CHARS),
        rect=raw.rect,
        value="" if raw.password else clean_text(raw.value, MAX_VALUE_CHARS, collapse=False),
        automation_id=clean_text(raw.automation_id, MAX_NAME_CHARS),
        enabled=raw.enabled,
        offscreen=raw.offscreen,
        focused=raw.focused,
        password=raw.password,
        checked={0: False, 1: True}.get(raw.toggle) if raw.toggle is not None else None,
        expanded={0: False, 1: True}.get(raw.expand) if raw.expand is not None else None,
        selected=raw.selected,
        actions=actions_of(raw),
        parent_name=parent_name,
    )
    if is_secret(element):
        return replace(element, value="", value_tag="")
    tag = value_tag_of(raw.value) if raw.value else ""
    return replace(element, value_tag=tag)


def parent_names(raws: list[RawElement]) -> list[str]:
    """For each element, the name of its nearest named container ancestor."""
    context: list[str] = []  # name that the children of element i inherit
    result: list[str] = []
    for raw in raws:
        inherited = context[raw.parent] if raw.parent >= 0 else ""
        result.append(inherited)
        name = clean_text(raw.name, MAX_NAME_CHARS)
        is_container = role_of(raw.control_type) in _CONTAINER_ROLES
        context.append(name if is_container and name else inherited)
    return result


def _with_container(
    backend: UiaBackend, found: tuple[RawElement, int] | None
) -> tuple[RawElement, int, str] | None:
    return None if found is None else (*found, backend.container_of(found[0].handle))


def choose(elements: list[UiElement]) -> tuple[list[int], bool]:
    """Indexes of the elements to report, in document order, and whether some were left out.

    Password fields are always kept. Then interactive elements, then named text; those on screen
    before those off screen.
    """
    ranked: list[tuple[int, int]] = []
    for i, el in enumerate(elements):
        if el.password:
            ranked.append((-1, i))
            continue
        interactive = bool(el.actions - {"focus"}) or el.role in _INTERACTIVE_ROLES
        if interactive or (el.role in _TEXT_ROLES and el.name):
            ranked.append(((0 if interactive else 1) + (2 if el.offscreen else 0), i))
    ranked.sort()
    kept = sorted(i for _tier, i in ranked[:MAX_ELEMENTS])
    return kept, len(ranked) > MAX_ELEMENTS


# -- worker thread ----------------------------------------------------------------------


class _Worker:
    """One thread that owns a backend and runs jobs from a queue."""

    def __init__(self, factory: Callable[[], UiaBackend]) -> None:
        self._jobs: queue.Queue[tuple[Callable[[UiaBackend], Any], Any] | None] = queue.Queue()
        self.abandoned = False
        self._thread = threading.Thread(
            target=self._run, args=(factory,), daemon=True, name="deskpilot-uia"
        )
        self._thread.start()

    def alive(self) -> bool:
        return self._thread.is_alive()

    def submit(self, job: Callable[[UiaBackend], Any]) -> concurrent.futures.Future[Any]:
        future: concurrent.futures.Future[Any] = concurrent.futures.Future()
        self._jobs.put((job, future))
        return future

    def stop(self) -> None:
        self.abandoned = True
        self._jobs.put(None)

    def _run(self, factory: Callable[[], UiaBackend]) -> None:
        backend: UiaBackend | None = None
        failure: BaseException | None = None
        try:
            backend = factory()
        except BaseException as exc:
            failure = exc
            self.abandoned = True  # the next call builds a new worker (and tries again)
        while (item := self._jobs.get()) is not None:
            job, future = item
            if not future.set_running_or_notify_cancel():
                continue
            try:
                if failure is not None or backend is None:
                    raise failure or RuntimeError("no backend")
                with physical_pixels():
                    future.set_result(job(backend))
            except BaseException as exc:
                future.set_exception(exc)
            if self.abandoned:
                break
        if backend is not None:
            with contextlib.suppress(Exception):
                backend.close()


# -- the layer --------------------------------------------------------------------------


@dataclass(frozen=True)
class _Entry:
    win: AppWindow
    handle: Any
    runtime_id: tuple[int, ...]
    role: str
    name: str
    parent_name: str


def _require_support() -> None:
    if sys.platform != "win32":
        raise DesktopError("unsupported", "controlling other programs needs Windows")
    if importlib.util.find_spec("comtypes") is None:
        raise DesktopError(
            "unsupported", "the 'comtypes' package is missing; install it to control programs"
        )


def _default_backend() -> UiaBackend:
    _require_support()
    return _ComBackend()


class ComtypesUia:
    """`UiaLayer` over Windows UI Automation. See the module docstring for the guarantees."""

    def __init__(
        self,
        windows: WindowSource | None = None,
        *,
        backend_factory: Callable[[], UiaBackend] | None = None,
        call_timeout: float = CALL_TIMEOUT_S,
        snapshot_timeout: float = SNAPSHOT_TIMEOUT_S,
    ) -> None:
        if backend_factory is None:
            _require_support()
        self._factory = backend_factory or _default_backend
        self._windows = windows
        self._call_timeout, self._snapshot_timeout = call_timeout, snapshot_timeout
        self._lock = threading.RLock()
        self._worker: _Worker | None = None
        self._stuck: list[_Worker] = []
        self._entries: dict[str, _Entry] = {}
        self._counter = itertools.count(1)
        self.last_perform_pending = False

    # -- plumbing

    def _source(self) -> WindowSource:
        with self._lock:
            if self._windows is None:
                self._windows = Win32WindowSource()
            return self._windows

    def _run(self, job: Callable[[UiaBackend], Any], timeout: float) -> Any:
        with self._lock:
            if self._worker is None or self._worker.abandoned:
                self._stuck = [w for w in self._stuck if w.alive()]
                if len(self._stuck) >= MAX_STUCK_WORKERS:
                    raise DesktopError(
                        "timeout",
                        "several programs are not answering UI Automation; wait for them or "
                        "close them, then try again",
                    )
                self._worker = _Worker(self._factory)
            worker = self._worker
        future = worker.submit(job)
        try:
            return future.result(timeout)
        except concurrent.futures.TimeoutError:
            with self._lock:
                if self._worker is worker:
                    self._worker = None
                self._stuck.append(worker)
            worker.stop()  # a hung call keeps its thread; the next call gets a new one
            raise DesktopError("timeout", "the program did not answer in time") from None
        except DesktopError:
            raise
        except Exception as exc:
            raise DesktopError(
                "transient", f"UI Automation failed ({type(exc).__name__})"
            ) from None

    def _check_window(self, win: AppWindow) -> AppWindow:
        """The window as it is now: the same one, not DeskPilot's own, not elevated."""
        now = self._source().window(win.hwnd)
        if now is None or not now.same_window(win):
            raise DesktopError("not_found", "the window changed or was closed")
        if now.own:
            raise DesktopError("permission", "DeskPilot's own windows are never controlled")
        if now.elevated:
            raise DesktopError("permission", "the program runs with higher privileges")
        return now

    def paint_canvas(self, win: AppWindow) -> tuple[Rect, tuple[int, ...]]:
        """Read the unique canvas bounds and identity; callers must verify Paint executable."""
        self._check_window(win)
        rect, identity = self._run(
            lambda backend: backend.paint_canvas(win.hwnd, win.pid), self._snapshot_timeout
        )
        now = self._check_window(win)
        if (
            now.rect != win.rect
            or now.minimized
            or not identity
            or not rect.width
            or not rect.height
            or not now.rect.contains(rect.left, rect.top)
            or not now.rect.contains(rect.right - 1, rect.bottom - 1)
        ):
            raise DesktopError("not_found", "Paint canvas or window changed")
        return rect, identity

    def _entry(self, win: AppWindow, key: str) -> _Entry:
        with self._lock:
            entry = self._entries.get(key)
        if entry is None or not entry.win.same_window(win):
            raise DesktopError("not_found", "unknown element; read the window again")
        return entry

    @staticmethod
    def _check_same(entry: _Entry, raw: RawElement | None) -> RawElement:
        """The element must be the one that was read: same runtime id, role and name."""
        if raw is None:
            raise DesktopError("not_found", "the element is gone")
        same = (
            raw.runtime_id == entry.runtime_id
            and role_of(raw.control_type) == entry.role
            and clean_text(raw.name, MAX_NAME_CHARS) == entry.name
        )
        if not same:
            raise DesktopError("not_found", "the element changed since it was read")
        return raw

    @staticmethod
    def _check_inside(win: AppWindow, entry: _Entry, backend: UiaBackend) -> None:
        """The element itself says which window holds it (a popup counts as its owner's)."""
        if backend.root_of(entry.handle) != win.hwnd:
            raise DesktopError("not_found", "the element is not in this window")

    def _register(
        self,
        win: AppWindow,
        raw: RawElement,
        parent_name: str,
        draft: UiElement | None = None,
    ) -> UiElement:
        key = f"u{next(self._counter)}"
        element = (
            replace(draft, key=key) if draft is not None else to_element(raw, key, parent_name)
        )
        entry = _Entry(win, raw.handle, raw.runtime_id, element.role, element.name, parent_name)
        with self._lock:
            self._entries[key] = entry
            while len(self._entries) > MAX_ENTRIES:
                del self._entries[next(iter(self._entries))]
        return element

    # -- UiaLayer

    def snapshot(self, win: AppWindow) -> UiSnapshot:
        self._check_window(win)

        def read(backend: UiaBackend) -> tuple[list[RawElement], bool, list[RawElement]]:
            raws, cut = backend.tree(win.hwnd, TREE_BUDGET_S)
            return raws, cut, backend.passwords(win.hwnd)  # raises when it cannot finish

        raws, cut, secret = self._run(read, self._snapshot_timeout)
        # The password search has the last word: a field that became a password after the tree was
        # read (or shares its id with one) is treated as a password, never as ordinary text.
        secret_ids = {r.runtime_id for r in secret if r.runtime_id}
        raws = [
            replace(r, password=True, value="") if r.runtime_id in secret_ids else r for r in raws
        ]
        known = {r.runtime_id for r in raws if r.runtime_id}
        raws += [r for r in secret if not r.runtime_id or r.runtime_id not in known]
        names = parent_names(raws)
        draft = [to_element(r, "", n) for r, n in zip(raws, names, strict=True)]
        kept, over = choose(draft)
        # Older keys of the window stay usable (the oldest are dropped by `_register`): a picture's
        # marks outlive the re-reads around it, and every use re-checks the live element anyway.
        elements = tuple(self._register(win, raws[i], names[i], draft[i]) for i in kept)
        return UiSnapshot(win, elements, truncated=cut or over)

    def recovery_identity(self, win: AppWindow, key: str) -> tuple[int, ...] | None:
        try:
            entry = self._entry(win, key)
            return entry.runtime_id or None
        except DesktopError:
            return None

    def perform(self, win: AppWindow, key: str, action: ElementAction, text: str = "") -> None:
        self.last_perform_pending = False
        if action == "set_text" and len(text) > MAX_TYPE_CHARS:
            raise DesktopError("unsupported", "the text is too long")
        entry = self._entry(win, key)
        acting = threading.Event()

        def job(backend: UiaBackend) -> None:
            self._check_window(win)
            raw = self._check_same(entry, backend.reread(entry.handle))
            self._check_inside(win, entry, backend)
            if not raw.enabled:
                raise DesktopError("unsupported", "the element is disabled")
            if action == "set_text" and raw.password:
                raise DesktopError("permission", "password fields are never typed into")
            if action == "set_text" and raw.read_only:
                raise DesktopError("unsupported", "the field is read-only")
            if action not in actions_of(raw):
                raise DesktopError("unsupported", f"the element does not support '{action}'")
            acting.set()
            backend.act(entry.handle, action, text)

        try:
            self._run(job, self._call_timeout)
        except DesktopError as exc:
            if exc.kind == "timeout" and action == "invoke" and acting.is_set():
                self.last_perform_pending = True  # a modal dialog may be holding the call
                return
            raise

    def scroll(self, win: AppWindow, key: str, direction: ScrollDirection, pages: int) -> None:
        entry = self._entry(win, key)
        count = max(1, min(pages, MAX_SCROLL_PAGES))

        def job(backend: UiaBackend) -> None:
            self._check_window(win)
            self._check_same(entry, backend.reread(entry.handle))
            self._check_inside(win, entry, backend)
            backend.scroll(entry.handle, direction, count)

        self._run(job, self._call_timeout)

    def read(self, win: AppWindow, key: str) -> UiElement | None:
        with self._lock:
            entry = self._entries.get(key)
        if entry is None or not entry.win.same_window(win):
            return None
        try:
            self._check_window(win)
            raw, container = self._run(
                lambda b: (b.reread(entry.handle), b.container_of(entry.handle)),
                self._call_timeout,
            )
        except DesktopError as exc:
            if exc.kind == "not_found":
                return None
            raise
        if raw is None or raw.runtime_id != entry.runtime_id:
            return None
        return to_element(raw, key, container)

    def _expose(self, found: tuple[RawElement, int, str] | None) -> UiElement | None:
        if found is None:
            return None
        raw, root, container = found
        win = self._source().window(root) if root else None
        if win is None or win.own or win.elevated:
            return None  # nothing is shown about DeskPilot, elevated or unidentified windows
        return self._register(win, raw, container)

    def window_of(self, key: str) -> AppWindow | None:
        """The window that holds an element from `element_at` or `focused`.

        An element of a popup or menu owned by a window belongs to that window, so the answer
        is the window to pass to `perform` (and tools can tell a menu item of the target apart
        from an element of another program).
        """
        with self._lock:
            entry = self._entries.get(key)
        return entry.win if entry else None

    def element_at(self, x: int, y: int) -> UiElement | None:
        return self._expose(
            self._run(lambda b: _with_container(b, b.at_point(x, y)), self._call_timeout)
        )

    def focused(self) -> UiElement | None:
        return self._expose(
            self._run(lambda b: _with_container(b, b.focus_owner()), self._call_timeout)
        )

    def close(self) -> None:
        with self._lock:
            worker, self._worker = self._worker, None
            self._entries = {}
        if worker is not None:
            worker.stop()


# -- real COM backend -------------------------------------------------------------------

_COM_ERRORS: Final[dict[int, tuple[str, str]]] = {
    0x80040201: ("not_found", "the element is gone"),  # UIA_E_ELEMENTNOTAVAILABLE
    0x80040200: ("unsupported", "the element is disabled"),  # UIA_E_ELEMENTNOTENABLED
    0x80040204: ("unsupported", "the element does not support this"),  # UIA_E_NOTSUPPORTED
    0x80131509: ("unsupported", "the element cannot do this now"),  # UIA_E_INVALIDOPERATION
    0x80070005: ("permission", "access denied by the program"),  # E_ACCESSDENIED
    0x80010108: ("not_found", "the program closed"),  # RPC_E_DISCONNECTED
    0x800706BA: ("not_found", "the program closed"),  # RPC_S_SERVER_UNAVAILABLE
}
_CACHED_PROPS: Final = (
    "Name ControlType AutomationId IsEnabled IsOffscreen HasKeyboardFocus IsKeyboardFocusable "
    "BoundingRectangle IsPassword RuntimeId NativeWindowHandle ValueIsReadOnly ToggleToggleState "
    "ExpandCollapseExpandCollapseState SelectionItemIsSelected"
)
_SCROLL_DECREMENT, _SCROLL_NONE, _SCROLL_INCREMENT = 0, 2, 3  # ScrollAmount
_PATTERN_PROPS: Final = (
    ("invoke", "UIA_IsInvokePatternAvailablePropertyId"),
    ("toggle", "UIA_IsTogglePatternAvailablePropertyId"),
    ("selection_item", "UIA_IsSelectionItemPatternAvailablePropertyId"),
    ("expand_collapse", "UIA_IsExpandCollapsePatternAvailablePropertyId"),
    ("value", "UIA_IsValuePatternAvailablePropertyId"),
    ("scroll", "UIA_IsScrollPatternAvailablePropertyId"),
)


def _translate(fn: Callable[..., Any]) -> Callable[..., Any]:
    """COM errors become DesktopError with a plain, data-free message."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        from comtypes import COMError

        try:
            return fn(*args, **kwargs)
        except COMError as exc:
            kind, text = _COM_ERRORS.get(exc.args[0] & 0xFFFFFFFF, ("transient", "UI error"))
            raise DesktopError(kind, text) from None  # type: ignore[arg-type]

    return wrapper


class _ComBackend:
    """UI Automation through comtypes. Created, used and closed on the worker thread only."""

    def __init__(self) -> None:
        if "comtypes" not in sys.modules:
            sys.coinit_flags = 0  # COINIT_MULTITHREADED for the thread that imports comtypes
        import comtypes
        import comtypes.client

        self._comtypes = comtypes
        self._initialised = False
        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
            self._initialised = True
        except OSError:  # this thread was initialised differently already; it still works
            pass
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as ui

        self._ui = ui
        self._auto = comtypes.client.CreateObject(ui.CUIAutomation, interface=ui.IUIAutomation)
        try:
            second = self._auto.QueryInterface(ui.IUIAutomation2)
            second.ConnectionTimeout = _CONNECTION_TIMEOUT_MS
            second.TransactionTimeout = _TRANSACTION_TIMEOUT_MS
        except Exception:  # older systems: the default timeouts stay
            pass
        self._cache_tree = self._request(ui.TreeScope_Subtree, self._auto.ControlViewCondition)
        self._cache_one = self._request(ui.TreeScope_Element, None)
        user32 = ctypes.WinDLL("user32")
        user32.GetAncestor.restype = ctypes.c_void_p
        user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        user32.GetWindow.restype = ctypes.c_void_p
        user32.GetWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
        self._user32 = user32

    def _request(self, scope: int, condition: Any) -> Any:
        ui = self._ui
        request = self._auto.CreateCacheRequest()
        for name in _CACHED_PROPS.split():
            request.AddProperty(getattr(ui, f"UIA_{name}PropertyId"))
        for _name, prop in _PATTERN_PROPS:
            request.AddProperty(getattr(ui, prop))
        request.TreeScope = scope
        if condition is not None:
            request.TreeFilter = condition
        return request

    def close(self) -> None:
        if self._initialised:
            self._comtypes.CoUninitialize()

    # -- reading

    def _raw(self, el: Any, parent: int) -> RawElement:
        ui = self._ui
        get = el.GetCachedPropertyValue

        def number(prop: int) -> int | None:
            value = get(prop)
            return value if isinstance(value, int) else None

        def text(prop: int) -> str:
            value = get(prop)
            return value if isinstance(value, str) else ""

        patterns = frozenset(
            name for name, prop in _PATTERN_PROPS if get(getattr(ui, prop)) is True
        )
        rect = el.CachedBoundingRectangle
        runtime = get(ui.UIA_RuntimeIdPropertyId)
        control_type = number(ui.UIA_ControlTypePropertyId) or 0
        password = get(ui.UIA_IsPasswordPropertyId) is True
        value = ""  # read live, only for text fields; the value of a password is never asked for
        if "value" in patterns and not password and role_of(control_type) in _TEXT_FIELD_ROLES:
            try:
                got = el.GetCurrentPropertyValue(ui.UIA_ValueValuePropertyId)
                value = got if isinstance(got, str) else ""
            except self._comtypes.COMError:
                pass
        return RawElement(
            handle=el,
            runtime_id=tuple(runtime) if isinstance(runtime, tuple) else (),
            control_type=control_type,
            name=text(ui.UIA_NamePropertyId),
            value=value,
            automation_id=text(ui.UIA_AutomationIdPropertyId),
            rect=Rect(rect.left, rect.top, rect.right, rect.bottom),
            enabled=get(ui.UIA_IsEnabledPropertyId) is not False,
            offscreen=get(ui.UIA_IsOffscreenPropertyId) is True,
            focused=get(ui.UIA_HasKeyboardFocusPropertyId) is True,
            focusable=get(ui.UIA_IsKeyboardFocusablePropertyId) is True,
            password=password,
            read_only=get(ui.UIA_ValueIsReadOnlyPropertyId) is True,
            toggle=number(ui.UIA_ToggleToggleStatePropertyId) if "toggle" in patterns else None,
            expand=(
                number(ui.UIA_ExpandCollapseExpandCollapseStatePropertyId)
                if "expand_collapse" in patterns
                else None
            ),
            selected=(
                get(ui.UIA_SelectionItemIsSelectedPropertyId) is True
                if "selection_item" in patterns
                else None
            ),
            patterns=patterns,
            parent=parent,
            hwnd=number(ui.UIA_NativeWindowHandlePropertyId) or 0,
        )

    def _popups(self, hwnd: int) -> list[int]:
        """Other visible top-level windows of the same process that belong to this window."""
        user32 = self._user32
        pid, found = ctypes.c_ulong(), []
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        owner_pid = pid.value

        def owned_by_window(top: int) -> bool:
            current, hops = top, 0
            while current and hops < 8:
                if current == hwnd:
                    return True
                current, hops = user32.GetWindow(current, 4), hops + 1  # GW_OWNER
            return False

        def visit(top: int, _lparam: int) -> bool:
            other = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(top, ctypes.byref(other))
            if top != hwnd and user32.IsWindowVisible(top) and other.value == owner_pid:
                buf = ctypes.create_unicode_buffer(64)
                user32.GetClassNameW(top, buf, len(buf))
                if owned_by_window(top) or buf.value in ("#32768", "ComboLBox"):
                    found.append(top)
            return True

        callback = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)(visit)  # type: ignore[attr-defined]
        user32.EnumWindows(callback, 0)
        return found

    @_translate
    def tree(self, hwnd: int, budget_s: float) -> tuple[list[RawElement], bool]:
        deadline = time.monotonic() + budget_s
        raws: list[RawElement] = []
        truncated = False
        for root_hwnd in [hwnd, *self._popups(hwnd)]:
            try:
                root = self._auto.ElementFromHandle(root_hwnd).BuildUpdatedCache(self._cache_tree)
            except self._comtypes.COMError:
                if root_hwnd == hwnd:
                    raise
                continue  # a popup that vanished while reading
            stack = [(root, -1)]
            while stack:
                if len(raws) >= MAX_RAW_NODES or time.monotonic() > deadline:
                    return raws, True
                el, parent = stack.pop()
                raws.append(self._raw(el, parent))
                children = el.GetCachedChildren()
                if children:  # NULL for leaves; pushed reversed to pop in document order
                    count, index = children.Length, len(raws) - 1
                    stack.extend((children.GetElement(i), index) for i in range(count - 1, -1, -1))
        return raws, truncated

    @_translate
    def paint_canvas(self, hwnd: int, pid: int) -> tuple[Rect, tuple[int, ...]]:
        """Search the complete raw subtree; never infer uniqueness from a bounded snapshot."""
        ui = self._ui
        root = self._auto.ElementFromHandle(hwnd)
        condition = self._auto.CreatePropertyCondition(ui.UIA_AutomationIdPropertyId, "image")
        hits = root.FindAll(ui.TreeScope_Subtree, condition)
        if not hits or hits.Length != 1:
            raise DesktopError("not_found", "Paint canvas is missing or ambiguous")
        el = hits.GetElement(0)
        if (
            el.CurrentControlType != ui.UIA_GroupControlTypeId
            or el.CurrentClassName != "NamedContainerAutomationPeer"
            or el.CurrentAutomationId != "image"
            or el.CurrentProcessId != pid
            or not el.CurrentIsEnabled
            or el.CurrentIsOffscreen
        ):
            raise DesktopError("not_found", "Paint canvas identity is unknown")
        walker = self._auto.RawViewWalker
        current = el
        found = False
        for _ in range(MAX_PARENT_HOPS):
            current = walker.GetParentElement(current)
            if not current:
                break
            if current.CurrentProcessId != pid:
                break
            if (
                current.CurrentClassName == "ScrollViewer"
                and current.CurrentAutomationId == "scrollViewer"
            ):
                found = True
                break
        if not found or self.root_of(el) != hwnd:
            raise DesktopError("not_found", "Paint canvas ancestry is unknown")
        r = el.CurrentBoundingRectangle
        rid = el.GetRuntimeId()
        identity = tuple(rid) if rid else ()
        rect = Rect(r.left, r.top, r.right, r.bottom)
        if not identity or not rect.width or not rect.height:
            raise DesktopError("not_found", "Paint canvas bounds are unknown")
        return rect, identity

    @_translate
    def passwords(self, hwnd: int) -> list[RawElement]:
        ui = self._ui
        condition = self._auto.CreatePropertyCondition(ui.UIA_IsPasswordPropertyId, True)
        found: list[RawElement] = []
        for root_hwnd in [hwnd, *self._popups(hwnd)]:
            try:
                root = self._auto.ElementFromHandle(root_hwnd)
                hits = root.FindAllBuildCache(ui.TreeScope_Subtree, condition, self._cache_one)
            except self._comtypes.COMError:
                if root_hwnd == hwnd:
                    raise
                continue  # a popup that vanished while reading
            if hits:
                found.extend(self._raw(hits.GetElement(i), -1) for i in range(hits.Length))
        return found

    @_translate
    def root_of(self, handle: Any) -> int:
        walker, current = self._auto.ControlViewWalker, handle
        for _ in range(MAX_PARENT_HOPS):
            native = current.CurrentNativeWindowHandle
            if native:
                return int(self._user32.GetAncestor(native, _GA_ROOTOWNER) or 0)
            current = walker.GetParentElement(current)
            if not current:
                return 0
        return 0

    @_translate
    def container_of(self, handle: Any) -> str:
        walker, current = self._auto.ControlViewWalker, handle
        try:
            for _ in range(MAX_PARENT_HOPS):
                native = current.CurrentNativeWindowHandle
                if native and self._user32.GetAncestor(native, _GA_ROOT) == native:
                    return ""  # the top-level window: above it is only the desktop
                current = walker.GetParentElement(current)
                if not current:
                    return ""
                name = clean_text(current.CurrentName or "", MAX_NAME_CHARS)
                if name and role_of(current.CurrentControlType) in _CONTAINER_ROLES:
                    return name
        except self._comtypes.COMError:
            pass
        return ""

    @_translate
    def reread(self, handle: Any) -> RawElement | None:
        try:
            return self._raw(handle.BuildUpdatedCache(self._cache_one), -1)
        except self._comtypes.COMError as exc:
            if exc.args[0] & 0xFFFFFFFF in (0x80040201, 0x80010108, 0x800706BA):
                return None
            raise

    # -- acting

    def _pattern(self, handle: Any, pattern_id: int, iface: Any) -> Any:
        return handle.GetCurrentPattern(pattern_id).QueryInterface(iface)

    @_translate
    def act(self, handle: Any, action: ElementAction, text: str) -> None:
        ui = self._ui
        if action == "focus":
            handle.SetFocus()
        elif action == "invoke":
            self._pattern(handle, ui.UIA_InvokePatternId, ui.IUIAutomationInvokePattern).Invoke()
        elif action == "toggle":
            self._pattern(handle, ui.UIA_TogglePatternId, ui.IUIAutomationTogglePattern).Toggle()
        elif action == "select":
            pattern = self._pattern(
                handle, ui.UIA_SelectionItemPatternId, ui.IUIAutomationSelectionItemPattern
            )
            pattern.Select()
        elif action in ("expand", "collapse"):
            pattern = self._pattern(
                handle, ui.UIA_ExpandCollapsePatternId, ui.IUIAutomationExpandCollapsePattern
            )
            pattern.Expand() if action == "expand" else pattern.Collapse()
        elif action == "set_text":
            self._pattern(handle, ui.UIA_ValuePatternId, ui.IUIAutomationValuePattern).SetValue(
                text
            )

    @_translate
    def scroll(self, handle: Any, direction: ScrollDirection, pages: int) -> None:
        ui = self._ui
        vertical = direction in ("up", "down")
        amount = _SCROLL_INCREMENT if direction in ("down", "right") else _SCROLL_DECREMENT
        walker, current = self._auto.ControlViewWalker, handle
        for _ in range(6):  # the element itself, then up to five ancestors
            if current is None:
                break
            if current.GetCurrentPropertyValue(ui.UIA_IsScrollPatternAvailablePropertyId) is True:
                pattern = self._pattern(
                    current, ui.UIA_ScrollPatternId, ui.IUIAutomationScrollPattern
                )
                can = (
                    pattern.CurrentVerticallyScrollable
                    if vertical
                    else (pattern.CurrentHorizontallyScrollable)
                )
                if can:
                    for _page in range(pages):
                        pattern.Scroll(
                            _SCROLL_NONE if vertical else amount,
                            amount if vertical else _SCROLL_NONE,
                        )
                    return
            current = walker.GetParentElement(current)
        raise DesktopError("unsupported", "nothing here can scroll that way")

    # -- pointing

    @_translate
    def at_point(self, x: int, y: int) -> tuple[RawElement, int] | None:
        try:
            point = self._ui.tagPOINT(x, y)
            el = self._auto.ElementFromPointBuildCache(point, self._cache_one)
        except self._comtypes.COMError:
            return None
        return self._raw(el, -1), self.root_of(el)

    @_translate
    def focus_owner(self) -> tuple[RawElement, int] | None:
        try:
            el = self._auto.GetFocusedElement().BuildUpdatedCache(self._cache_one)
        except self._comtypes.COMError:
            return None
        return self._raw(el, -1), self.root_of(el)


# -- mock -------------------------------------------------------------------------------


def _tagged(el: UiElement) -> UiElement:
    """The mock keeps what a real layer does: a clipped value plus the tag of the whole one."""
    if not el.value or is_secret(el):
        return replace(el, value_tag="")
    return replace(el, value=el.value[:MAX_VALUE_CHARS], value_tag=value_tag_of(el.value))


class MockUia:
    """In-memory `UiaLayer` for tests (end to end with `MockWindowSource`).

    Typical use::

        src = MockWindowSource()
        win = src.add("Untitled - Notepad", exe="notepad.exe")
        uia = MockUia(src)
        box = uia.add(win, "edit", "Text editor", actions={"set_text", "focus"})
        ok = uia.add(win, "button", "OK", actions={"invoke"})
        uia.on(ok, "invoke", lambda: uia.add(dialog_win, "text", "Saved"))   # a side effect
        snap = uia.snapshot(win)             # elements in the order they were added
        uia.perform(win, box.key, "set_text", "hi")   # the element's value becomes "hi"
        uia.read(win, box.key)               # the element as it is now

    Built-in effects: `toggle` flips `checked`, `select` sets `selected`, `expand`/`collapse` set
    `expanded`, `focus` moves `focused` within the window, `set_text` sets `value`. The same
    refusals as the real layer apply (disabled, password, action not offered, changed window,
    changed or removed element). `change(key, **fields)` edits an element as the program would
    (a changed name makes later `perform` calls fail with "not_found"); `remove(key)` deletes it.
    `last_perform_pending` is True after an action in `pending_keys` (a modal dialog case).
    `calls` records `(method, hwnd_or_key, ...)` tuples; `fail_next[method] = DesktopError(...)`
    makes the next such call raise.
    """

    def __init__(self, windows: MockWindowSource | None = None) -> None:
        self._windows = windows
        self._elements: dict[int, list[UiElement]] = {}
        self._wins: dict[int, AppWindow] = {}
        self._seen: dict[str, tuple[str, str]] = {}  # key -> (role, name) when last snapshotted
        self._effects: dict[tuple[str, str], list[Callable[[], None]]] = {}
        self._counter = itertools.count(1)
        self.calls: list[tuple[Any, ...]] = []
        self.fail_next: dict[str, DesktopError] = {}
        self.pending_keys: set[str] = set()
        self.last_perform_pending = False

    # scripting

    def add(
        self,
        win: AppWindow,
        role: str,
        name: str,
        *,
        actions: set[ElementAction] | frozenset[ElementAction] = frozenset(),
        value: str = "",
        rect: Rect | None = None,
        password: bool = False,
        **fields: Any,
    ) -> UiElement:
        """Append an element to the window. Passwords get an empty value and no `set_text`."""
        key = f"m{next(self._counter)}"
        offered = frozenset(a for a in actions if not (password and a == "set_text"))
        element = UiElement(
            key=key,
            role=role,
            name=name,
            rect=rect
            or Rect(win.rect.left + 10, win.rect.top + 10, win.rect.left + 110, win.rect.top + 40),
            value="" if password else value,
            password=password,
            actions=offered,
            **fields,
        )
        element = _tagged(element)
        self._elements.setdefault(win.hwnd, []).append(element)
        self._wins.setdefault(win.hwnd, win)
        self._seen[key] = (role, name)
        return element

    def change(self, key: str, **fields: Any) -> UiElement:
        for items in self._elements.values():
            for i, el in enumerate(items):
                if el.key == key:
                    new = replace(el, **fields)
                    items[i] = _tagged(new) if "value" in fields else new
                    return items[i]
        raise KeyError(key)

    def remove(self, key: str) -> None:
        for items in self._elements.values():
            items[:] = [e for e in items if e.key != key]

    def on(self, element: UiElement, action: ElementAction, effect: Callable[[], None]) -> None:
        """Run `effect()` after `action` succeeded on the element."""
        self._effects.setdefault((element.key, action), []).append(effect)

    # helpers

    def _fail(self, method: str) -> None:
        if (error := self.fail_next.pop(method, None)) is not None:
            raise error

    def _current(self, hwnd: int) -> AppWindow | None:
        if self._windows is not None:
            return self._windows.window(hwnd)
        return self._wins.get(hwnd)

    def _window_ok(self, win: AppWindow) -> None:
        now = self._current(win.hwnd)
        if now is None or not now.same_window(win):
            raise DesktopError("not_found", "the window changed or was closed")
        if now.own:
            raise DesktopError("permission", "DeskPilot's own windows are never controlled")
        if now.elevated:
            raise DesktopError("permission", "the program runs with higher privileges")

    def _visible_window(self, hwnd: int) -> bool:
        """Elements of own, elevated or unknown windows are never shown."""
        now = self._current(hwnd)
        return now is not None and not now.own and not now.elevated

    def window_of(self, key: str) -> AppWindow | None:
        """The window that holds an element (as `ComtypesUia.window_of`)."""
        for hwnd, items in self._elements.items():
            if any(e.key == key for e in items):
                return self._current(hwnd)
        return None

    def _find(self, win: AppWindow, key: str) -> tuple[int, int, UiElement]:
        for i, el in enumerate(self._elements.get(win.hwnd, [])):
            if el.key == key:
                return win.hwnd, i, el
        raise DesktopError("not_found", "the element is gone")

    # UiaLayer

    def paint_canvas(self, win: AppWindow) -> tuple[Rect, tuple[int, ...]]:
        raise DesktopError("not_found", "No verified Paint canvas in the mock")

    def snapshot(self, win: AppWindow) -> UiSnapshot:
        self.calls.append(("snapshot", win.hwnd))
        self._fail("snapshot")
        self._window_ok(win)
        items = self._elements.get(win.hwnd, [])
        for el in items:
            self._seen[el.key] = (el.role, el.name)
        return UiSnapshot(win, tuple(items[:MAX_ELEMENTS]), truncated=len(items) > MAX_ELEMENTS)

    def recovery_identity(self, win: AppWindow, key: str) -> str | None:
        try:
            self._window_ok(win)
            self._find(win, key)
            return key
        except DesktopError:
            return None

    def perform(self, win: AppWindow, key: str, action: ElementAction, text: str = "") -> None:
        self.calls.append(("perform", win.hwnd, key, action, text))
        self._fail("perform")
        self.last_perform_pending = False
        self._window_ok(win)
        _hwnd, index, el = self._find(win, key)
        if self._seen.get(key) != (el.role, el.name):
            raise DesktopError("not_found", "the element changed since it was read")
        if not el.enabled:
            raise DesktopError("unsupported", "the element is disabled")
        if action == "set_text" and el.password:
            raise DesktopError("permission", "password fields are never typed into")
        if action not in el.actions:
            raise DesktopError("unsupported", f"the element does not support '{action}'")
        items = self._elements[win.hwnd]
        if action == "toggle":
            items[index] = replace(el, checked=not el.checked)
        elif action == "select":
            items[index] = replace(el, selected=True)
        elif action == "expand":
            items[index] = replace(el, expanded=True)
        elif action == "collapse":
            items[index] = replace(el, expanded=False)
        elif action == "set_text":
            items[index] = _tagged(replace(el, value=text))
        elif action == "focus":
            items[:] = [replace(e, focused=e.key == key) for e in items]
        for effect in self._effects.get((key, action), []):
            effect()
        self.last_perform_pending = key in self.pending_keys and action == "invoke"

    def scroll(self, win: AppWindow, key: str, direction: ScrollDirection, pages: int) -> None:
        self.calls.append(("scroll", win.hwnd, key, direction, pages))
        self._fail("scroll")
        self._window_ok(win)
        self._find(win, key)

    def read(self, win: AppWindow, key: str) -> UiElement | None:
        self.calls.append(("read", win.hwnd, key))
        self._fail("read")
        try:
            self._window_ok(win)
            return self._find(win, key)[2]
        except DesktopError as exc:
            if exc.kind == "not_found":
                return None
            raise

    def element_at(self, x: int, y: int) -> UiElement | None:
        self.calls.append(("element_at", x, y))
        self._fail("element_at")
        order = [w.hwnd for w in self._windows.windows()] if self._windows else list(self._elements)
        for hwnd in order:
            if not self._visible_window(hwnd):
                continue
            for el in reversed(self._elements.get(hwnd, [])):
                if el.rect.contains(x, y):
                    self._seen[el.key] = (el.role, el.name)
                    return el
        return None

    def focused(self) -> UiElement | None:
        self.calls.append(("focused",))
        self._fail("focused")
        front = self._windows.foreground() if self._windows else None
        hwnds = [front.hwnd] if front else list(self._elements)
        for hwnd in hwnds:
            if not self._visible_window(hwnd):
                continue
            for el in self._elements.get(hwnd, []):
                if el.focused:
                    self._seen[el.key] = (el.role, el.name)
                    return el
        return None

    def close(self) -> None:
        self.calls.append(("close",))
