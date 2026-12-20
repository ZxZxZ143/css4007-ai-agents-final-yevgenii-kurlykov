"""UI Automation layer: pure logic and mocks offline; a few `live` tests on a window of our own."""

from __future__ import annotations

import concurrent.futures
import ctypes
import itertools
import json
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from ctypes import wintypes
from dataclasses import replace
from typing import Any

import pytest

from deskpilot.desktop import uia
from deskpilot.desktop.types import (
    MAX_ELEMENTS,
    MAX_NAME_CHARS,
    MAX_VALUE_CHARS,
    AppWindow,
    DesktopError,
    ElementAction,
    Rect,
    ScrollDirection,
    UiElement,
)
from deskpilot.desktop.uia import ComtypesUia, MockUia, RawElement
from deskpilot.desktop.windows import MockWindowSource

BUTTON, CHECKBOX, EDIT, TEXT, PANE, WINDOW = 50000, 50002, 50004, 50020, 50033, 50032

_IDS = itertools.count(1)


def raw(
    control_type: int = BUTTON,
    name: str = "",
    *,
    rid: tuple[int, ...] | None = None,
    parent: int = -1,
    **fields: Any,
) -> RawElement:
    handle = object()
    return RawElement(
        handle=handle,
        runtime_id=rid if rid is not None else (42, next(_IDS)),
        control_type=control_type,
        name=name,
        parent=parent,
        **fields,
    )


class FakeBackend:
    """Scripted COM backend: the list it returns, effects of acting, optional blocking."""

    def __init__(self, tree: list[RawElement] | None = None) -> None:
        self.items = tree or []
        self.truncated = False
        self.acted: list[tuple[ElementAction, str]] = []
        self.scrolled: list[tuple[ScrollDirection, int]] = []
        self.block: threading.Event | None = None  # when set: act() waits for it
        self.reading_block: threading.Event | None = None
        self.thread_names: list[str] = []
        self.closed = False
        self.gone = False
        self.secret: list[RawElement] = []  # what the password search finds
        self.password_error: DesktopError | None = None
        self.root = 0x1001  # the window that holds every element

    def tree(self, hwnd: int, budget_s: float) -> tuple[list[RawElement], bool]:
        self.thread_names.append(threading.current_thread().name)
        if self.reading_block is not None:
            self.reading_block.wait(10)
        return list(self.items), self.truncated

    def passwords(self, hwnd: int) -> list[RawElement]:
        if self.password_error is not None:
            raise self.password_error
        return list(self.secret)

    def root_of(self, handle: Any) -> int:
        return self.root

    def container_of(self, handle: Any) -> str:
        names = uia.parent_names(self.items)
        return next((n for r, n in zip(self.items, names, strict=True) if r.handle is handle), "")

    def reread(self, handle: Any) -> RawElement | None:
        if self.gone:
            return None
        return next((r for r in self.items if r.handle is handle), None)

    def act(self, handle: Any, action: ElementAction, text: str) -> None:
        self.acted.append((action, text))
        if self.block is not None:
            self.block.wait(10)

    def scroll(self, handle: Any, direction: ScrollDirection, pages: int) -> None:
        self.scrolled.append((direction, pages))

    def at_point(self, x: int, y: int) -> tuple[RawElement, int] | None:
        return (self.items[0], self.root) if self.items else None

    def focus_owner(self) -> tuple[RawElement, int] | None:
        return (self.items[0], self.root) if self.items else None

    def close(self) -> None:
        self.closed = True


def make_layer(
    backend: FakeBackend, source: MockWindowSource | None = None, **kwargs: Any
) -> tuple[ComtypesUia, AppWindow, MockWindowSource]:
    source = source or MockWindowSource()
    win = source.window(0x1001) or source.add("Notes", exe="notepad.exe", hwnd=0x1001)
    layer = ComtypesUia(source, backend_factory=lambda: backend, **kwargs)
    return layer, win, source


# -- pure logic ----------------------------------------------------------------------------


def test_roles_are_plain_lower_case_words() -> None:
    assert uia.role_of(50000) == "button"
    assert uia.role_of(50002) == "checkbox"
    assert uia.role_of(50011) == "menuitem"
    assert uia.role_of(50019) == "tab"
    assert uia.role_of(50005) == "link"
    assert uia.role_of(99999) == "unknown"
    assert all(r == r.lower() and r.isalpha() for r in uia._ROLES.values())


def test_actions_follow_patterns_and_state() -> None:
    button = raw(patterns=frozenset({"invoke"}), focusable=True)
    assert uia.actions_of(button) == {"invoke", "focus"}
    assert uia.actions_of(replace(button, enabled=False)) == frozenset()
    box = raw(CHECKBOX, patterns=frozenset({"toggle"}), toggle=1)
    assert uia.actions_of(box) == {"toggle"}
    tree = raw(patterns=frozenset({"expand_collapse"}), expand=0)
    assert uia.actions_of(tree) == {"expand"}
    assert uia.actions_of(replace(tree, expand=1)) == {"collapse"}
    assert uia.actions_of(replace(tree, expand=2)) == {"expand", "collapse"}
    assert uia.actions_of(replace(tree, expand=3)) == frozenset()
    edit = raw(EDIT, patterns=frozenset({"value"}))
    assert uia.actions_of(edit) == {"set_text"}
    assert uia.actions_of(replace(edit, read_only=True)) == frozenset()
    titlebar = raw(50037, patterns=frozenset({"value"}))
    assert uia.actions_of(titlebar) == frozenset()
    assert uia.actions_of(raw(patterns=frozenset({"selection_item"}))) == {"select"}


def test_password_has_no_value_and_no_set_text() -> None:
    secret = raw(EDIT, "Password", value="hunter2", password=True, patterns=frozenset({"value"}))
    element = uia.to_element(secret, "k1")
    assert element.password is True
    assert element.value == ""
    assert "set_text" not in element.actions


def test_text_is_cleaned_and_cut() -> None:
    dirty = "Save‮​\x00 as\n\tfile" + "x" * 500
    element = uia.to_element(raw(name=dirty, value="a\x07b\nc" + "y" * 500), "k")
    assert element.name.startswith("Save as file")
    assert "‮" not in element.name and "\x00" not in element.name
    assert len(element.name) <= MAX_NAME_CHARS
    assert element.value.startswith("ab c")
    assert len(element.value) <= MAX_VALUE_CHARS


def test_state_fields() -> None:
    element = uia.to_element(
        raw(CHECKBOX, patterns=frozenset({"toggle", "selection_item"}), toggle=1, selected=False),
        "k",
    )
    assert element.checked is True and element.selected is False and element.expanded is None
    assert uia.to_element(raw(CHECKBOX, toggle=2), "k").checked is None


def test_parent_name_is_the_nearest_named_container() -> None:
    tree = [
        raw(WINDOW, "Settings"),
        raw(PANE, "", parent=0),
        raw(50026, "Network", parent=1),  # group
        raw(BUTTON, "Apply", parent=2),
        raw(TEXT, "Note", parent=3),  # a button is not a container
    ]
    assert uia.parent_names(tree) == ["", "Settings", "Settings", "Network", "Network"]


def test_choose_prefers_interactive_then_text_and_keeps_document_order() -> None:
    def el(role: str, name: str, *, off: bool = False, act: bool = False) -> UiElement:
        return UiElement(
            "k",
            role,
            name,
            Rect(0, 0, 1, 1),
            offscreen=off,
            actions=frozenset({"invoke"}) if act else frozenset(),
        )

    items = [el("pane", ""), el("text", "Label"), el("button", "OK", act=True), el("text", "")]
    assert uia.choose(items) == ([1, 2], False)
    many = [el("button", f"b{i}", act=True) for i in range(MAX_ELEMENTS)]
    many.insert(0, el("text", "first text"))  # loses to buttons when over the limit
    many.append(el("button", "off", off=True, act=True))
    kept, truncated = uia.choose(many)
    assert truncated and len(kept) == MAX_ELEMENTS
    assert kept == sorted(kept) and 0 not in kept and len(many) - 1 not in kept


def test_snapshot_caps_elements_and_reports_truncation() -> None:
    items = [raw(BUTTON, f"b{i}", patterns=frozenset({"invoke"})) for i in range(MAX_ELEMENTS + 30)]
    layer, win, _ = make_layer(FakeBackend(items))
    snap = layer.snapshot(win)
    assert len(snap.elements) == MAX_ELEMENTS and snap.truncated
    assert [e.name for e in snap.elements[:3]] == ["b0", "b1", "b2"]
    layer.close()


def test_backend_truncation_flag_is_passed_on() -> None:
    backend = FakeBackend([raw(BUTTON, "OK", patterns=frozenset({"invoke"}))])
    backend.truncated = True
    layer, win, _ = make_layer(backend)
    assert layer.snapshot(win).truncated
    layer.close()


# -- identity, refusals, acting -----------------------------------------------------------------


def _ready(
    *items: RawElement,
) -> tuple[ComtypesUia, AppWindow, MockWindowSource, FakeBackend, list[UiElement]]:
    backend = FakeBackend(list(items))
    layer, win, source = make_layer(backend)
    return layer, win, source, backend, list(layer.snapshot(win).elements)


def test_perform_acts_through_the_pattern() -> None:
    edit = raw(EDIT, "Body", patterns=frozenset({"value"}))
    ok = raw(BUTTON, "OK", patterns=frozenset({"invoke"}))
    layer, win, _, backend, els = _ready(edit, ok)
    layer.perform(win, els[0].key, "set_text", "hello")
    layer.perform(win, els[1].key, "invoke")
    assert backend.acted == [("set_text", "hello"), ("invoke", "")]
    assert layer.last_perform_pending is False
    layer.close()


def test_perform_refuses_a_changed_window() -> None:
    layer, win, source, backend, els = _ready(raw(BUTTON, "OK", patterns=frozenset({"invoke"})))
    source.close(win.hwnd)
    source.add("Other", exe="calc.exe", hwnd=win.hwnd)  # same handle, new owner
    with pytest.raises(DesktopError) as err:
        layer.perform(win, els[0].key, "invoke")
    assert err.value.kind == "not_found" and backend.acted == []
    layer.close()


def test_perform_refuses_a_changed_element() -> None:
    button = raw(BUTTON, "Start", patterns=frozenset({"invoke"}), rid=(1, 2))
    layer, win, _, backend, els = _ready(button)
    for changed in (
        replace(button, name="Stop"),
        replace(button, runtime_id=(1, 3)),
        replace(button, control_type=CHECKBOX),
    ):
        backend.items = [changed]
        with pytest.raises(DesktopError) as err:
            layer.perform(win, els[0].key, "invoke")
        assert err.value.kind == "not_found" and "changed" in err.value.message
    backend.gone = True
    with pytest.raises(DesktopError, match="gone"):
        layer.perform(win, els[0].key, "invoke")
    assert backend.acted == []
    layer.close()


def test_perform_refuses_disabled_readonly_password_and_unoffered() -> None:
    disabled = raw(BUTTON, "Off", enabled=False, patterns=frozenset({"invoke"}))
    readonly = raw(EDIT, "RO", read_only=True, patterns=frozenset({"value"}))
    secret = raw(EDIT, "Pass", password=True, patterns=frozenset({"value"}))
    plain = raw(TEXT, "Label")
    layer, win, _, backend, els = _ready(disabled, readonly, secret, plain)
    by_name = {e.name: e for e in els}
    checks = [("Off", "invoke", "unsupported"), ("RO", "set_text", "unsupported")]
    checks += [("Pass", "set_text", "permission"), ("Label", "invoke", "unsupported")]
    for name, action, kind in checks:
        with pytest.raises(DesktopError) as err:
            layer.perform(win, by_name[name].key, action, "x")  # type: ignore[arg-type]
        assert err.value.kind == kind, name
    assert backend.acted == []
    layer.close()


def test_unknown_key_and_other_windows_key_are_refused() -> None:
    layer, win, source, _, els = _ready(raw(BUTTON, "OK", patterns=frozenset({"invoke"})))
    with pytest.raises(DesktopError) as err:
        layer.perform(win, "nope", "invoke")
    assert err.value.kind == "not_found"
    other = source.add("Other", exe="calc.exe")
    with pytest.raises(DesktopError):
        layer.perform(other, els[0].key, "invoke")
    layer.close()


def test_elevated_window_is_refused() -> None:
    layer, win, source, _, _ = _ready()
    admin = source.add("Admin", exe="regedit.exe", elevated=True)
    with pytest.raises(DesktopError) as err:
        layer.snapshot(admin)
    assert err.value.kind == "permission"
    layer.close()


def test_text_limit() -> None:
    layer, win, _, _, els = _ready(raw(EDIT, "Body", patterns=frozenset({"value"})))
    with pytest.raises(DesktopError, match="too long"):
        layer.perform(win, els[0].key, "set_text", "x" * 5000)
    layer.close()


def test_read_returns_current_state_or_none() -> None:
    box = raw(CHECKBOX, "Opt", patterns=frozenset({"toggle"}), toggle=0, rid=(7,))
    layer, win, source, backend, els = _ready(box)
    assert layer.read(win, els[0].key).checked is False  # type: ignore[union-attr]
    backend.items = [replace(box, toggle=1)]
    assert layer.read(win, els[0].key).checked is True  # type: ignore[union-attr]
    backend.items = [replace(box, runtime_id=(8,))]
    assert layer.read(win, els[0].key) is None
    backend.gone = True
    assert layer.read(win, els[0].key) is None
    assert layer.read(win, "unknown") is None
    layer.close()


def test_an_old_key_works_after_a_re_read_only_while_the_element_is_the_same() -> None:
    button = raw(BUTTON, "OK", patterns=frozenset({"invoke"}))
    layer, win, _, backend, els = _ready(button)
    layer.snapshot(win)
    layer.perform(win, els[0].key, "invoke")
    assert backend.acted == [("invoke", "")]
    backend.items = [replace(button, name="Delete")]
    layer.snapshot(win)
    with pytest.raises(DesktopError):
        layer.perform(win, els[0].key, "invoke")
    assert len(backend.acted) == 1
    layer.close()


def test_scroll_clamps_pages() -> None:
    layer, win, _, backend, els = _ready(raw(50030, "Doc", patterns=frozenset({"scroll"})))
    layer.scroll(win, els[0].key, "down", 99)
    layer.scroll(win, els[0].key, "up", 0)
    assert backend.scrolled == [("down", uia.MAX_SCROLL_PAGES), ("up", 1)]
    backend.items = [replace(backend.items[0], name="Other")]
    with pytest.raises(DesktopError, match="changed"):
        layer.scroll(win, els[0].key, "down", 1)
    layer.close()


def test_element_at_and_focused_hide_passwords_and_register_keys() -> None:
    secret = raw(EDIT, "Pass", value="hunter2", password=True, patterns=frozenset({"value"}))
    backend = FakeBackend([secret])
    layer, win, _ = make_layer(backend)
    for found in (layer.element_at(5, 5), layer.focused()):
        assert found is not None and found.password and found.value == ""
        assert "set_text" not in found.actions and found.key
    with pytest.raises(DesktopError) as err:
        layer.perform(win, layer.focused().key, "set_text", "x")  # type: ignore[union-attr]
    assert err.value.kind == "permission"
    layer.close()


def test_element_from_unknown_window_is_not_shown() -> None:
    backend = FakeBackend([raw(BUTTON, "X", patterns=frozenset({"invoke"}))])
    layer = ComtypesUia(MockWindowSource(), backend_factory=lambda: backend)
    assert layer.element_at(1, 1) is None and layer.focused() is None
    layer.close()


# -- own and elevated windows, element ownership, password completeness -----------------------


def test_own_and_elevated_are_refused_from_the_current_window_not_the_callers_copy() -> None:
    item = raw(BUTTON, "Go", patterns=frozenset({"invoke", "scroll"}))
    layer, win, source, backend, els = _ready(item)
    forged = replace(win, own=False, elevated=False)
    for flag in ("own", "elevated"):
        source.update(win.hwnd, **{flag: True})
        calls = [
            lambda: layer.snapshot(forged),
            lambda: layer.perform(forged, els[0].key, "invoke"),
            lambda: layer.scroll(forged, els[0].key, "down", 1),
            lambda: layer.read(forged, els[0].key),
        ]
        for call in calls:
            with pytest.raises(DesktopError) as err:
                call()
            assert err.value.kind == "permission", flag
        assert layer.element_at(1, 1) is None and layer.focused() is None
        source.update(win.hwnd, **{flag: False})
    assert backend.acted == [] and backend.scrolled == []
    layer.close()


def test_element_at_and_focused_show_nothing_of_own_or_elevated_windows() -> None:
    backend = FakeBackend(
        [raw(EDIT, "Secret note", value="private", patterns=frozenset({"value"}))]
    )
    layer, win, source = make_layer(backend)
    assert layer.element_at(1, 1) is not None
    for flag in ("own", "elevated"):
        source.update(win.hwnd, **{flag: True})
        assert layer.element_at(1, 1) is None and layer.focused() is None
        source.update(win.hwnd, **{flag: False})
    layer.close()


def test_element_must_belong_to_the_window_it_is_used_with() -> None:
    layer, win, _, backend, els = _ready(raw(BUTTON, "Go", patterns=frozenset({"invoke"})))
    backend.root = 0x9999  # the element now reports another window as its root
    with pytest.raises(DesktopError) as err:
        layer.perform(win, els[0].key, "invoke")
    assert err.value.kind == "not_found" and "not in this window" in err.value.message
    with pytest.raises(DesktopError):
        layer.scroll(win, els[0].key, "down", 1)
    assert backend.acted == []
    layer.close()


def test_keys_remember_the_whole_window_identity() -> None:
    layer, win, _, backend, els = _ready(raw(BUTTON, "Go", patterns=frozenset({"invoke"})))
    other_owner = replace(win, pid=win.pid + 1)  # same handle, other process
    with pytest.raises(DesktopError):
        layer._entry(other_owner, els[0].key)
    assert layer.read(other_owner, els[0].key) is None
    layer.close()


def test_element_at_reports_the_owning_window_of_a_popup() -> None:
    source = MockWindowSource()
    main = source.add("App", hwnd=0x1001)
    backend = FakeBackend([raw(50011, "Open", patterns=frozenset({"invoke"}))])
    backend.root = main.hwnd  # a menu owned by the main window is rooted at its owner
    layer = ComtypesUia(source, backend_factory=lambda: backend)
    found = layer.element_at(3, 3)
    assert found is not None and layer.window_of(found.key) == main
    assert layer.window_of("nope") is None
    layer.perform(main, found.key, "invoke")
    layer.close()


def test_every_password_element_is_reported_even_beyond_the_cap() -> None:
    buttons = [raw(BUTTON, f"b{i}", patterns=frozenset({"invoke"})) for i in range(450)]
    hidden = raw(EDIT, "PIN", value="1234", password=True, patterns=frozenset({"value"}))
    backend = FakeBackend(buttons)
    backend.secret = [hidden]
    backend.truncated = True  # the time limit hit before the tree reached it
    layer, win, _ = make_layer(backend)
    snap = layer.snapshot(win)
    secrets = [e for e in snap.elements if e.password]
    assert len(secrets) == 1 and secrets[0].value == "" and snap.truncated
    assert len(snap.elements) == MAX_ELEMENTS
    layer.close()


def test_a_field_that_became_a_password_after_the_tree_was_read_is_secret() -> None:
    plain = raw(EDIT, "Field", value="hunter2", patterns=frozenset({"value"}), rid=(7, 7))
    backend = FakeBackend([plain])
    backend.secret = [replace(plain, handle=object(), value="", password=True)]
    layer, win, _ = make_layer(backend)
    (element,) = layer.snapshot(win).elements
    assert element.password and element.value == "" and element.value_tag == ""
    layer.close()


def test_a_password_seen_in_the_tree_is_not_listed_twice() -> None:
    both = raw(EDIT, "PIN", password=True, patterns=frozenset({"value"}), rid=(5, 5))
    backend = FakeBackend([both])
    backend.secret = [replace(both, handle=object())]
    layer, win, _ = make_layer(backend)
    assert [e.password for e in layer.snapshot(win).elements] == [True]
    layer.close()


def test_when_the_password_search_fails_the_snapshot_fails() -> None:
    backend = FakeBackend([raw(BUTTON, "OK", patterns=frozenset({"invoke"}))])
    layer, win, _ = make_layer(backend)
    for error in (DesktopError("transient", "x"), DesktopError("timeout", "y")):
        backend.password_error = error
        with pytest.raises(DesktopError) as err:
            layer.snapshot(win)
        assert err.value.kind == error.kind
    layer.close()


def test_a_slow_password_search_times_out_the_snapshot() -> None:
    backend = FakeBackend([raw(BUTTON, "OK", patterns=frozenset({"invoke"}))])
    gate = threading.Event()
    backend.passwords = lambda hwnd: (gate.wait(5), [])[1]  # type: ignore[method-assign]
    layer, win, _ = make_layer(backend, snapshot_timeout=0.3)
    with pytest.raises(DesktopError) as err:
        layer.snapshot(win)
    assert err.value.kind == "timeout"
    gate.set()
    layer.close()


def test_raw_element_repr_hides_values_and_handles() -> None:
    element = raw(EDIT, "PIN", value="topsecret-value", password=True)
    assert "topsecret-value" not in repr(element)
    assert "object object" not in repr(element)


def test_abandoned_workers_are_capped() -> None:
    made: list[FakeBackend] = []

    def factory() -> FakeBackend:
        backend = FakeBackend([raw(BUTTON, "OK", patterns=frozenset({"invoke"}))])
        backend.reading_block = gate
        made.append(backend)
        return backend

    gate = threading.Event()
    source = MockWindowSource()
    win = source.add("App", hwnd=0x1001)
    layer = ComtypesUia(source, backend_factory=factory, snapshot_timeout=0.1)
    for _ in range(uia.MAX_STUCK_WORKERS):
        with pytest.raises(DesktopError) as err:
            layer.snapshot(win)
        assert err.value.kind == "timeout"
    assert len(made) == uia.MAX_STUCK_WORKERS
    with pytest.raises(DesktopError) as err:
        layer.snapshot(win)
    assert err.value.kind == "timeout" and "not answering" in err.value.message
    assert len(made) == uia.MAX_STUCK_WORKERS  # no new thread was started
    gate.set()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:  # once the hung calls end, work resumes
        try:
            layer.snapshot(win)
            break
        except DesktopError:
            time.sleep(0.05)
    else:
        raise AssertionError("the layer did not recover")
    layer.close()


# -- modal dialog, timeouts, recovery -------------------------------------------------------------


def test_invoke_that_blocks_counts_as_performed_and_the_layer_recovers() -> None:
    backends: list[FakeBackend] = []

    def factory() -> FakeBackend:
        backend = FakeBackend([raw(BUTTON, "Open", patterns=frozenset({"invoke"}), rid=(9,))])
        backends.append(backend)
        return backend

    source = MockWindowSource()
    win = source.add("App", hwnd=0x1001)
    layer = ComtypesUia(source, backend_factory=factory, call_timeout=0.3)
    key = layer.snapshot(win).elements[0].key
    backends[0].block = threading.Event()
    started = time.monotonic()
    layer.perform(win, key, "invoke")  # does not raise, does not hang
    assert time.monotonic() - started < 2
    assert layer.last_perform_pending is True
    assert backends[0].acted == [("invoke", "")]
    # the next call works on a fresh worker while the old one is still stuck
    assert len(layer.snapshot(win).elements) == 1 and len(backends) == 2
    backends[0].block.set()
    layer.close()


def test_a_hung_read_times_out_then_recovers() -> None:
    backends: list[FakeBackend] = []

    def factory() -> FakeBackend:
        backend = FakeBackend([raw(BUTTON, "OK", patterns=frozenset({"invoke"}))])
        backends.append(backend)
        return backend

    source = MockWindowSource()
    win = source.add("App", hwnd=0x1001)
    layer = ComtypesUia(source, backend_factory=factory, snapshot_timeout=0.3, call_timeout=0.3)
    gate = threading.Event()
    layer.snapshot(win)  # creates the first worker
    backends[0].reading_block = gate
    with pytest.raises(DesktopError) as err:
        layer.snapshot(win)
    assert err.value.kind == "timeout"
    assert len(layer.snapshot(win).elements) == 1  # new worker, new backend
    assert len(backends) == 2
    gate.set()
    layer.close()


def test_a_blocked_non_invoke_action_is_a_timeout() -> None:
    backend = FakeBackend([raw(CHECKBOX, "Opt", patterns=frozenset({"toggle"}), toggle=0)])
    layer, win, _ = make_layer(backend, call_timeout=0.3)
    key = layer.snapshot(win).elements[0].key
    backend.block = threading.Event()
    with pytest.raises(DesktopError) as err:
        layer.perform(win, key, "toggle")
    assert err.value.kind == "timeout" and layer.last_perform_pending is False
    backend.block.set()
    layer.close()


def test_calls_run_on_one_worker_thread_and_close_stops_it() -> None:
    backend = FakeBackend([raw(BUTTON, "OK", patterns=frozenset({"invoke"}))])
    layer, win, _ = make_layer(backend)
    layer.snapshot(win)
    layer.snapshot(win)
    assert set(backend.thread_names) == {"deskpilot-uia"}
    assert threading.current_thread().name not in backend.thread_names
    layer.close()
    deadline = time.monotonic() + 2
    while not backend.closed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert backend.closed


def test_backend_crash_becomes_transient_without_data() -> None:
    class Broken(FakeBackend):
        def tree(self, hwnd: int, budget_s: float) -> tuple[list[RawElement], bool]:
            raise ValueError("secret title text")

    layer, win, _ = make_layer(Broken())
    with pytest.raises(DesktopError) as err:
        layer.snapshot(win)
    assert err.value.kind == "transient" and "secret" not in err.value.message
    layer.close()


def test_missing_comtypes_or_non_windows_is_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(DesktopError) as err:
        ComtypesUia()
    assert err.value.kind == "unsupported" and "Windows" in err.value.message
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(uia.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(DesktopError) as err:
        ComtypesUia()
    assert err.value.kind == "unsupported" and "comtypes" in err.value.message


def test_failed_backend_start_is_retried_on_the_next_call() -> None:
    attempts: list[int] = []

    def factory() -> FakeBackend:
        attempts.append(1)
        if len(attempts) == 1:
            raise DesktopError("unsupported", "no UI Automation here")
        return FakeBackend([raw(BUTTON, "OK", patterns=frozenset({"invoke"}))])

    source = MockWindowSource()
    win = source.add("App", hwnd=0x1001)
    layer = ComtypesUia(source, backend_factory=factory)
    with pytest.raises(DesktopError) as err:
        layer.snapshot(win)
    assert err.value.kind == "unsupported"
    assert len(layer.snapshot(win).elements) == 1
    layer.close()


def test_worker_futures_do_not_leak_between_calls() -> None:
    layer, win, _ = make_layer(FakeBackend([raw(BUTTON, "OK")]))
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        counts = list(pool.map(lambda _i: len(layer.snapshot(win).elements), range(8)))
    assert counts == [1] * 8
    layer.close()


# -- MockUia ------------------------------------------------------------------------------------


def _mock() -> tuple[MockUia, MockWindowSource, AppWindow]:
    source = MockWindowSource()
    win = source.add("Untitled - Notepad", exe="notepad.exe")
    return MockUia(source), source, win


def test_mock_scripted_dialog_and_toggle() -> None:
    mock, source, win = _mock()
    box = mock.add(win, "edit", "Text", actions={"set_text", "focus"})
    check = mock.add(win, "checkbox", "Wrap", actions={"toggle"}, checked=False)
    save = mock.add(win, "button", "Save", actions={"invoke"})
    dialog: list[AppWindow] = []

    def open_dialog() -> None:
        dialog.append(source.add("Save as", exe="notepad.exe", pid=win.pid))
        mock.add(dialog[0], "button", "Cancel", actions={"invoke"})

    mock.on(save, "invoke", open_dialog)
    assert [e.name for e in mock.snapshot(win).elements] == ["Text", "Wrap", "Save"]
    mock.perform(win, check.key, "toggle")
    assert mock.read(win, check.key).checked is True  # type: ignore[union-attr]
    mock.perform(win, box.key, "set_text", "hello")
    assert mock.read(win, box.key).value == "hello"  # type: ignore[union-attr]
    mock.perform(win, save.key, "invoke")
    assert [e.name for e in mock.snapshot(dialog[0]).elements] == ["Cancel"]
    assert source.foreground() == source.window(dialog[0].hwnd)
    assert ("perform", win.hwnd, check.key, "toggle", "") in mock.calls


def test_mock_refusals_match_the_real_layer() -> None:
    mock, source, win = _mock()
    secret = mock.add(win, "edit", "Pass", actions={"set_text"}, value="x", password=True)
    off = mock.add(win, "button", "Off", actions={"invoke"}, enabled=False)
    ok = mock.add(win, "button", "OK", actions={"invoke"})
    snap = mock.snapshot(win)
    assert snap.elements[0].value == "" and "set_text" not in snap.elements[0].actions
    for key, action, kind in [
        (secret.key, "set_text", "permission"),
        (off.key, "invoke", "unsupported"),
        (ok.key, "toggle", "unsupported"),
    ]:
        with pytest.raises(DesktopError) as err:
            mock.perform(win, key, action, "x")  # type: ignore[arg-type]
        assert err.value.kind == kind
    mock.change(ok.key, name="Cancel")
    with pytest.raises(DesktopError, match="changed"):
        mock.perform(win, ok.key, "invoke")
    mock.remove(ok.key)
    assert mock.read(win, ok.key) is None
    source.update(win.hwnd, pid=1)
    with pytest.raises(DesktopError, match="window"):
        mock.snapshot(win)


def test_mock_pending_and_scripted_failure() -> None:
    mock, _, win = _mock()
    button = mock.add(win, "button", "Open", actions={"invoke"})
    mock.pending_keys.add(button.key)
    mock.perform(win, button.key, "invoke")
    assert mock.last_perform_pending is True
    mock.fail_next["snapshot"] = DesktopError("timeout", "slow")
    with pytest.raises(DesktopError):
        mock.snapshot(win)
    assert mock.snapshot(win)


def test_mock_element_at_and_focused() -> None:
    mock, _, win = _mock()
    box = mock.add(win, "edit", "Text", actions={"focus"}, rect=Rect(0, 0, 50, 50))
    mock.perform(win, box.key, "focus")
    assert mock.focused().key == box.key  # type: ignore[union-attr]
    assert mock.element_at(10, 10).name == "Text"  # type: ignore[union-attr]
    assert mock.element_at(500, 500) is None


# -- live: a native window made by a child process of the test, nothing else is touched -----------
# The window lives in its own process, so DeskPilot's "own window" rule does not apply to it.

_CHILD = r"""
import ctypes, json, sys
from ctypes import wintypes
title, many = sys.argv[1], int(sys.argv[2])
u = ctypes.WinDLL("user32", use_last_error=True)
k = ctypes.WinDLL("kernel32")
L = ctypes.c_ssize_t
PROC = ctypes.WINFUNCTYPE(L, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
class WC(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("proc", PROC), ("cls", ctypes.c_int),
        ("wnd", ctypes.c_int), ("inst", wintypes.HANDLE), ("icon", wintypes.HANDLE),
        ("cur", wintypes.HANDLE), ("bg", wintypes.HANDLE), ("menu", wintypes.LPCWSTR),
        ("name", wintypes.LPCWSTR)]
u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
u.DefWindowProcW.restype = L
k.GetModuleHandleW.restype = wintypes.HANDLE
u.CreateWindowExW.restype = wintypes.HWND
u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HANDLE,
    wintypes.HANDLE, wintypes.LPVOID]
u.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
u.GetMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.UINT]
def say(*parts):
    print(*parts, flush=True)
def proc(hwnd, msg, wparam, lparam):
    if msg == 0x0111 and (wparam >> 16) == 0:
        if wparam & 0xFFFF == 101:
            say("click")
        elif wparam & 0xFFFF == 106:
            say("dialog_open")
            u.MessageBoxW(hwnd, "Modal body", title + " dialog", 0)
            say("dialog_closed")
    elif msg == 0x0002:
        u.PostQuitMessage(0)
        return 0
    return u.DefWindowProcW(hwnd, msg, wparam, lparam)
callback = PROC(proc)
inst = k.GetModuleHandleW(None)
name = "DeskPilotUiaChild"
u.RegisterClassW(ctypes.byref(WC(0, callback, 0, 0, inst, None, None, 6, None, name)))
size = (820, 720) if many else (420, 320)
main = u.CreateWindowExW(
    0, name, title, 0x00CF0000, 200, 120, size[0], size[1], None, None, inst, None)
kids = {}
def child(key, cls, text, style, ident, left, top, width=200, height=28):
    kids[key] = u.CreateWindowExW(
        0, cls, text, style, left, top, width, height, main, ident, inst, None)
child("button", "BUTTON", "Press me", 0x50010000, 101, 10, 10)
child("check", "BUTTON", "Tick me", 0x50010003, 102, 10, 50)
child("label", "STATIC", "Hello label", 0x50000000, 103, 10, 90)
child("edit", "EDIT", "", 0x50810080, 104, 10, 120)
child("modal", "BUTTON", "Open dialog", 0x50010000, 106, 10, 200)
for n in range(many):
    x, y = 230 + (n % 18) * 30, 10 + (n // 18) * 20
    child("m%d" % n, "BUTTON", "b%d" % n, 0x50010000, 200 + n, x, y, 28, 18)
child("secret", "EDIT", "hunter2", 0x508100A0, 105, 10, 160)
u.ShowWindow(main, 5)
named = {key: int(h or 0) for key, h in kids.items() if key[:1] != "m" or key == "modal"}
say(json.dumps({"hwnd": main, "kids": named}))
msg = wintypes.MSG()
while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
    u.TranslateMessage(ctypes.byref(msg))
    u.DispatchMessageW(ctypes.byref(msg))
"""


class OwnWindow:
    """A native window (button, checkbox, label, edit, password edit, dialog button).

    It runs in a child process; events it prints are counted here. `many` adds that many small
    buttons before the password edit, so the password field comes last in a very large tree.
    """

    def __init__(self, many: int = 0) -> None:
        self.title = f"DeskPilot UIA test {uuid.uuid4().hex[:8]}"
        self.many = many
        self.clicks = 0
        self.dialog_open = False
        self.hwnd = 0
        self.children: dict[str, int] = {}
        self._ready = threading.Event()
        self._proc: subprocess.Popen[str] | None = None

    def start(self) -> OwnWindow:
        self._proc = subprocess.Popen(
            [sys.executable, "-I", "-c", _CHILD, self.title, str(self.many)],
            stdout=subprocess.PIPE,
            text=True,
        )
        threading.Thread(target=self._listen, daemon=True).start()
        assert self._ready.wait(20) and self.hwnd
        return self

    def _listen(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        for line in self._proc.stdout:
            line = line.strip()
            if line.startswith("{"):
                info = json.loads(line)
                self.hwnd, self.children = info["hwnd"], info["kids"]
                self._ready.set()
            elif line == "click":
                self.clicks += 1
            elif line == "dialog_open":
                self.dialog_open = True
            elif line == "dialog_closed":
                self.dialog_open = False

    @staticmethod
    def _user32() -> Any:
        u = ctypes.WinDLL("user32")
        u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_void_p]
        u.SendMessageW.restype = ctypes.c_ssize_t
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        u.FindWindowW.restype = wintypes.HWND
        return u

    def text(self, name: str) -> str:
        buf = ctypes.create_unicode_buffer(256)
        self._user32().SendMessageW(self.children[name], 0x000D, 256, ctypes.addressof(buf))
        return buf.value  # WM_GETTEXT

    def checked(self) -> bool:
        return self._user32().SendMessageW(self.children["check"], 0x00F0, 0, 0) == 1  # BM_GETCHECK

    def stop(self) -> None:
        proc = self._proc
        if proc is None:
            return
        if self.hwnd:  # only the windows this object created
            u = self._user32()
            dialog = u.FindWindowW("#32770", self.title + " dialog")
            if dialog:
                u.PostMessageW(dialog, 0x0010, 0, 0)
            u.PostMessageW(self.hwnd, 0x0010, 0, 0)  # WM_CLOSE
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()  # our own child process
            proc.wait(5)


@pytest.fixture
def own_window() -> Iterator[OwnWindow]:
    window = OwnWindow().start()
    try:
        yield window
    finally:
        window.stop()


def _wait(check: Callable[[], bool], seconds: float = 3.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return check()


@pytest.mark.live
@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_live_read_type_and_press_in_our_own_window(own_window: OwnWindow) -> None:
    from deskpilot.desktop.windows import Win32WindowSource

    source = Win32WindowSource()
    win = source.window(own_window.hwnd)
    assert win is not None and win.title == own_window.title
    assert not win.elevated and not win.own
    assert win.rect.width > 300 and win.rect.height > 200
    layer = ComtypesUia(source)
    try:
        started = time.monotonic()
        snap = layer.snapshot(win)
        took = time.monotonic() - started
        print(f"LIVE snapshot: {took:.3f} s, {len(snap.elements)} elements")
        by_name = {e.name: e for e in snap.elements if e.role != "edit"}
        assert took < 5 and not snap.truncated
        button, check = by_name["Press me"], by_name["Tick me"]
        assert button.role == "button" and "invoke" in button.actions
        assert check.role == "checkbox" and "toggle" in check.actions and check.checked is False
        assert any(e.role == "text" and e.name == "Hello label" for e in snap.elements)
        edits = [e for e in snap.elements if e.role == "edit"]
        secret = next(e for e in edits if e.password)
        assert secret.value == "" and "set_text" not in secret.actions
        plain = next(e for e in edits if not e.password)
        assert "set_text" in plain.actions and button.rect.width > 0

        layer.perform(win, plain.key, "set_text", "typed by UIA")
        assert _wait(lambda: own_window.text("edit") == "typed by UIA")
        assert layer.read(win, plain.key).value == "typed by UIA"  # type: ignore[union-attr]
        layer.perform(win, check.key, "toggle")
        assert _wait(own_window.checked)
        assert layer.read(win, check.key).checked is True  # type: ignore[union-attr]
        layer.perform(win, button.key, "invoke")
        assert _wait(lambda: own_window.clicks == 1)
        with pytest.raises(DesktopError) as err:
            layer.perform(win, secret.key, "set_text", "x")
        assert err.value.kind == "permission"  # (a password edit never answers WM_GETTEXT)
        cx, cy = button.rect.center
        under = layer.element_at(cx, cy)
        assert under is not None and under.name == "Press me"
        assert win.same_window(layer.window_of(under.key))
        assert layer.focused() is None or layer.focused().password is False  # type: ignore[union-attr]
    finally:
        layer.close()


@pytest.mark.live
@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_live_changed_window_is_refused(own_window: OwnWindow) -> None:
    from deskpilot.desktop.windows import Win32WindowSource

    source = Win32WindowSource()
    win = source.window(own_window.hwnd)
    assert win is not None
    layer = ComtypesUia(source)
    try:
        key = next(e.key for e in layer.snapshot(win).elements if e.name == "Press me")
        stale = replace(win, pid=win.pid + 1)
        with pytest.raises(DesktopError) as err:
            layer.perform(stale, key, "invoke")
        assert err.value.kind == "not_found" and own_window.clicks == 0
    finally:
        layer.close()


@pytest.mark.live
@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_live_modal_dialog_does_not_block_and_its_elements_are_reachable(
    own_window: OwnWindow,
) -> None:
    from deskpilot.desktop.windows import Win32WindowSource

    source = Win32WindowSource()
    win = source.window(own_window.hwnd)
    assert win is not None
    layer = ComtypesUia(source, call_timeout=1.0)
    try:
        key = next(e.key for e in layer.snapshot(win).elements if e.name == "Open dialog")
        started = time.monotonic()
        layer.perform(win, key, "invoke")  # a native button returns at once; others may block
        assert time.monotonic() - started < 3
        assert _wait(lambda: own_window.dialog_open)
        names = {(e.role, e.name) for e in layer.snapshot(win).elements}
        assert ("text", "Modal body") in names, names  # popup of the same window is included
        buttons = [e for e in layer.snapshot(win).elements if e.role == "button"]
        ok = next(e for e in buttons if e.parent_name == own_window.title + " dialog")
        popup_hit = layer.element_at(*ok.rect.center)  # a button of the owned dialog
        assert popup_hit is not None and popup_hit.role == "button"
        assert win.same_window(layer.window_of(popup_hit.key))  # the dialog is its owner's
        layer.perform(win, ok.key, "invoke")
        assert _wait(lambda: not own_window.dialog_open)
    finally:
        layer.close()


def test_mock_refuses_own_and_elevated_and_hides_their_elements() -> None:
    mock, source, win = _mock()
    button = mock.add(win, "button", "Go", actions={"invoke"}, rect=Rect(0, 0, 50, 50))
    mock.snapshot(win)
    for flag in ("own", "elevated"):
        source.update(win.hwnd, **{flag: True})
        for call in (
            lambda: mock.snapshot(replace(win, own=False, elevated=False)),
            lambda: mock.perform(win, button.key, "invoke"),
            lambda: mock.read(win, button.key),
        ):
            with pytest.raises(DesktopError) as err:
                call()
            assert err.value.kind == "permission"
        assert mock.element_at(5, 5) is None and mock.focused() is None
        source.update(win.hwnd, **{flag: False})
    assert mock.window_of(button.key) == source.window(win.hwnd)
    assert mock.window_of("nope") is None


@pytest.mark.live
@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_live_password_field_is_reported_among_hundreds_of_elements() -> None:
    from deskpilot.desktop.windows import Win32WindowSource

    window = OwnWindow(many=450).start()
    try:
        source = Win32WindowSource()
        win = source.window(window.hwnd)
        assert win is not None and not win.own
        layer = ComtypesUia(source)
        try:
            started = time.monotonic()
            snap = layer.snapshot(win)
            print(f"LIVE big snapshot: {time.monotonic() - started:.3f} s, {len(snap.elements)}")
            assert snap.truncated and len(snap.elements) == MAX_ELEMENTS
            secrets = [e for e in snap.elements if e.password]
            assert len(secrets) == 1 and secrets[0].value == ""
            assert "set_text" not in secrets[0].actions
        finally:
            layer.close()
    finally:
        window.stop()


def test_com_at_point_uses_single_cached_call_and_handles_failure() -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from deskpilot.desktop.uia import _ComBackend

    class FakeComError(Exception):
        pass

    backend = _ComBackend.__new__(_ComBackend)
    backend._ui = SimpleNamespace(tagPOINT=lambda x, y: (x, y))
    backend._comtypes = SimpleNamespace(COMError=FakeComError)
    backend._cache_one = object()
    element = object()
    backend._auto = Mock()
    backend._auto.ElementFromPointBuildCache.return_value = element
    backend._raw = Mock(return_value="raw")
    backend.root_of = Mock(return_value=42)
    assert backend.at_point(3, 4) == ("raw", 42)
    backend._auto.ElementFromPointBuildCache.assert_called_once_with((3, 4), backend._cache_one)
    backend._auto.ElementFromPoint.assert_not_called()
    backend._auto.ElementFromPointBuildCache.side_effect = FakeComError()
    assert backend.at_point(3, 4) is None
    assert backend._raw.call_count == 1
