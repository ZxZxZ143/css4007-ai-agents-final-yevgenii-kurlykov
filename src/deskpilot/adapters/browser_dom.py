"""DOM access for the interactive browser tools: one fixed JS reader, a live driver, a mock page.

Everything the policy decides on (`ElementInfo`) comes from one JS function that is installed as
an init script, so it runs before any page script. It captures the native getters first and keeps
them in a closure; the global is non-writable and non-configurable. A page therefore cannot
re-define the prototype getters the reader uses, nor replace the reader. What stays possible: the
page can still change the DOM or attributes at any time (the action-time re-read catches that),
cover an element with an overlay (Playwright's hit-target check refuses the click), show other text
than the DOM holds (CSS pseudo-elements, images) and run its own click handlers. A page that was
open before the init script was installed is refused until it is reloaded.

`LiveDriver` runs on the Playwright owner thread. `MockActions` offers the same behaviour on the
in-memory pages of `MockBrowserLayer`, deterministically, and can simulate a page that changes.
"""

from __future__ import annotations

import contextlib
import itertools
import re
import tempfile
import time
import weakref
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Final, Protocol
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

from deskpilot.adapters.base import ToolError
from deskpilot.adapters.browser import _VOID_TAGS, Page, UrlCheck, snapshot_page
from deskpilot.adapters.browser_policy import ElementInfo
from deskpilot.adapters.downloads import StoredFile
from deskpilot.limits import (
    BROWSER_CLICK_TIMEOUT_S,
    BROWSER_DOM_CHARS,
    BROWSER_DOWNLOAD_TIMEOUT_S,
    BROWSER_SETTLE_S,
)

CHANGED: Final = "the page changed; call browser.elements again"
STALE: Final = "unknown or stale element ref; call browser.elements again"
_OPTION_LIMIT: Final = 40
_DIALOG_WORDS: Final = {
    "confirm": "confirmation",
    "alert": "alert",
    "prompt": "prompt",
    "beforeunload": "leave-page",
}

INIT_SCRIPT: Final = (
    r"""
(() => {
  const NAME = '__deskpilot_dom__';
  const MAX = """
    + str(BROWSER_DOM_CHARS)
    + r""";
  const apply = Reflect.apply, gopd = Object.getOwnPropertyDescriptor;
  const define = Object.defineProperty, S = String;
  const sSlice = String.prototype.slice, sLower = String.prototype.toLowerCase;
  const sSplit = String.prototype.split, aJoin = Array.prototype.join;
  const getter = (C, n) => { const d = gopd(C.prototype, n); return d && d.get ? d.get : null; };
  const meth = (C, n) => { const d = gopd(C.prototype, n); return d && d.value ? d.value : null; };
  const rd = (f, o) => { if (!f) return undefined; try { return apply(f, o, []);
      } catch (e) { return undefined; } };
  const tagName = getter(Element, 'tagName'), isConn = getter(Node, 'isConnected');
  const textOf = getter(Node, 'textContent'), editableOf = getter(HTMLElement, 'isContentEditable');
  const getAttr = meth(Element, 'getAttribute'), matches = meth(Element, 'matches');
  const rectOf = meth(Element, 'getBoundingClientRect'), visOf = meth(Element, 'checkVisibility');
  const qsa = meth(Document, 'querySelectorAll'), byId = meth(Document, 'getElementById');
  const docUrl = getter(Document, 'URL'), rw = getter(DOMRect, 'width'), rh = getter(DOMRect,
      'height');
  const colLen = getter(HTMLCollection, 'length'), listLen = getter(NodeList, 'length');
  const optLen = getter(HTMLOptionsCollection, 'length');
  const control = (C) => ({
    form: getter(C, 'form'), value: getter(C, 'value'), type: getter(C, 'type'),
    checked: getter(C, 'checked'), labels: getter(C, 'labels'), formAction: getter(C, 'formAction'),
    selectedIndex: getter(C, 'selectedIndex'), options: getter(C, 'options'),
  });
  const kits = {
    input: control(HTMLInputElement), button: control(HTMLButtonElement),
    select: control(HTMLSelectElement), textarea: control(HTMLTextAreaElement),
  };
  const kit = (tag) => {
    switch (tag) {
      case 'input': return kits.input;
      case 'button': return kits.button;
      case 'select': return kits.select;
      case 'textarea': return kits.textarea;
      default: return null;
    }
  };
  const fMethod = getter(HTMLFormElement, 'method'), fAction = getter(HTMLFormElement, 'action');
  const fElements = getter(HTMLFormElement, 'elements');
  const aHref = getter(HTMLAnchorElement, 'href'), areaHref = getter(HTMLAreaElement, 'href');
  const oValue = getter(HTMLOptionElement, 'value'), oText = getter(HTMLOptionElement, 'text');
  const oOff = getter(HTMLOptionElement, 'disabled');
  const cut = (s) => (typeof s === 'string' ? apply(sSlice, s, [0, MAX]) : '');
  const attr = (el, n) => { const v = getAttr ? apply(getAttr, el, [n]) : null;
      return typeof v === 'string' ? cut(v) : null; };
  const attrS = (el, n) => { const v = attr(el, n); return v === null ? '' : v; };
  const txt = (el) => cut(rd(textOf, el));
  const isSubmit = (c) => {
    const tag = apply(sLower, S(rd(tagName, c) || ''), []);
    const k = kit(tag);
    const t = k && k.type ? rd(k.type, c) : '';
    return (tag === 'button' && t === 'submit') || (tag === 'input' && (t === 'submit' ||
        t === 'image'));
  };
  const visible = (el) => {
    try {
      if (visOf && !apply(visOf, el, [{ checkVisibilityCSS: true }])) return false;
      const r = apply(rectOf, el, []);
      return rd(rw, r) > 0 && rd(rh, r) > 0;
    } catch (e) { return false; }
  };
  const describe = (el) => {
    const tag = apply(sLower, S(rd(tagName, el) || ''), []);
    const k = kit(tag);
    const f = k && k.form ? rd(k.form, el) : null;
    const type = k && k.type ? S(rd(k.type, el) || '') : '';
    const secret = type === 'password' || type === 'file' || type === 'hidden';
    const parts = [];
    const add = (s) => { if (typeof s === 'string' && s !== '') parts[parts.length] = cut(s); };
    let by = '';
    const ids = attr(el, 'aria-labelledby');
    if (ids) {
      const list = apply(sSplit, ids, [' ']);
      for (let i = 0; i < list.length && i < 8; i++) {
        const ref = list[i] === '' ? null : apply(byId, document, [list[i]]);
        if (ref) by += txt(ref) + ' ';
      }
    }
    add(by);
    add(attr(el, 'aria-label'));
    const ls = k && k.labels ? rd(k.labels, el) : null;
    let own = '';
    const ln = ls ? rd(listLen, ls) : 0;
    for (let i = 0; i < ln && i < 5; i++) own += txt(ls[i]) + ' ';
    add(own);
    add(attr(el, 'title'));
    add(attr(el, 'alt'));
    const btn = tag === 'input' && (type === 'submit' || type === 'button' ||
        type === 'reset' || type === 'image');
    if (btn) add(attr(el, 'value'));
    const editable = rd(editableOf, el) === true;
    const plain = tag === 'input' || tag === 'textarea' || tag === 'select' || editable;
    const text = plain ? '' : txt(el);
    let name = '';
    for (let i = 0; i < parts.length && name === ''; i++) name = parts[i];
    if (name === '') name = plain ? attrS(el, 'placeholder') : text;
    let href = '';
    if (tag === 'a') href = cut(rd(aHref, el));
    else if (tag === 'area') href = cut(rd(areaHref, el));
    let fmethod = '', faction = '', frole = '', dfaction = '', dfmethod = '';
    if (f) {
      fmethod = cut(rd(fMethod, f)); faction = cut(rd(fAction, f)); frole = attrS(f, 'role');
      const els = rd(fElements, f);
      const n = els ? rd(colLen, els) : 0;
      for (let i = 0; i < n; i++) {
        if (isSubmit(els[i])) {
          const d = kit(apply(sLower, S(rd(tagName, els[i]) || ''), []));
          dfaction = attr(els[i], 'formaction') === null ? '' : cut(rd(d.formAction, els[i]));
          dfmethod = attrS(els[i], 'formmethod');
          break;
        }
      }
    }
    let value = '', selected = -1;
    const options = [];
    if (tag === 'select') {
      const os = rd(k.options, el);
      const n = os ? rd(optLen, os) : 0;
      selected = rd(k.selectedIndex, el);
      for (let i = 0; i < n && i < """
    + str(_OPTION_LIMIT)
    + r"""; i++) {
        options[options.length] = [cut(rd(oValue, os[i])), cut(rd(oText, os[i])), rd(oOff,
            os[i]) === true];
      }
      if (selected >= 0 && selected < options.length) value = options[selected][1];
    } else if (editable) value = txt(el);
    else if (k && k.value && !secret) value = cut(rd(k.value, el));
    const off = (k && apply(matches, el, [':disabled'])) || attr(el, 'aria-disabled') === 'true';
    return {
      tag, role: attrS(el, 'role'), type, name: attrS(el, 'name'), id: attrS(el, 'id'),
      autocomplete: attrS(el, 'autocomplete'), label: cut(apply(aJoin, parts, [' | '])),
      shown: cut(name), text, placeholder: attrS(el, 'placeholder'), href, target: attrS(el,
          'target'),
      fmethod, faction, frole, inform: !!f, aexp: attr(el, 'aria-expanded'),
      ahas: attr(el, 'aria-haspopup'), apress: attr(el, 'aria-pressed'), ce: attr(el,
          'contenteditable'),
      disabled: !!off, page_url: cut(rd(docUrl, document)), dfaction, dfmethod,
      visible: visible(el), connected: rd(isConn, el) === true, editable, value,
      checked: !!(k && k.checked && rd(k.checked, el) === true),
      readonly: attr(el, 'readonly') !== null, required: attr(el, 'required') !== null,
      options, selected: typeof selected === 'number' ? selected : -1,
    };
  };
  const SEL = 'a[href],area[href],button,input,select,textarea,summary,[contenteditable],[onclick],'
    + '[role=button],[role=link],[role=tab],[role=menuitem],[role=checkbox],[role=radio],'
    + '[role=switch],[role=option],[role=textbox],[role=searchbox],[role=combobox]';
  const collect = (limit) => {
    const all = apply(qsa, document, [SEL]);
    const n = rd(listLen, all) || 0;
    const infos = [], nodes = [];
    for (let i = 0; i < n && i < 3000 && infos.length < limit; i++) {
      const el = all[i];
      if (attr(el, 'type') !== null && apply(sLower, attr(el, 'type'), []) === 'hidden') continue;
      if (attr(el, 'contenteditable') === 'false') continue;
      const d = describe(el);
      if (!d.visible) continue;
      infos[infos.length] = d;
      nodes[nodes.length] = el;
    }
    return { infos, nodes };
  };
  const entry = (nodes, limit) => {
    if (!nodes) return collect(limit);
    const out = [];
    for (let i = 0; i < nodes.length; i++) out[out.length] = describe(nodes[i]);
    return out;
  };
  if (!Object.prototype.hasOwnProperty.call(window, NAME)) {
    define(window, NAME, { value: entry, writable: false, configurable: false, enumerable: false });
  }
})();
"""
)
CALL: Final = "([nodes, limit]) => window.__deskpilot_dom__(nodes, limit)"
READY: Final = "() => typeof window.__deskpilot_dom__ === 'function'"
_SCROLL: Final = """([mode]) => {
  const el = document.scrollingElement || document.documentElement;
  const h = window.innerHeight * 0.8;
  if (mode === 'down') window.scrollBy(0, h);
  else if (mode === 'up') window.scrollBy(0, -h);
  else if (mode === 'top') window.scrollTo(0, 0);
  else window.scrollTo(0, el.scrollHeight);
  return [window.scrollY, window.innerHeight, el.scrollHeight];
}"""


# ---- data ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Element:
    ref: str
    kind: str
    label: str
    value: str
    state: str
    href: str
    options: tuple[tuple[str, str], ...]
    info: ElementInfo


@dataclass(frozen=True)
class Snapshot:
    number: int
    url: str
    elements: tuple[Element, ...]
    more: bool


@dataclass(frozen=True)
class Target:
    ref: str
    expected: ElementInfo
    value: str = ""  # text to type, or the option to select


@dataclass(frozen=True)
class Operation:
    kind: str  # click, type, select, fill, scroll, download
    snapshot: int = 0
    targets: tuple[Target, ...] = ()
    submit: Target | None = None  # fill_form: the submit control
    press_enter: bool = False  # type: press Enter afterwards
    direction: str = ""
    save: Callable[[Path, str], StoredFile] | None = None


@dataclass(frozen=True)
class Effect:
    page: Page | None = None
    new_tab: bool = False
    navigated: bool = False
    dialogs: tuple[str, ...] = ()
    stored: StoredFile | None = None
    detail: str = ""


class InteractiveLayer(Protocol):
    def elements(self, check: UrlCheck) -> Snapshot: ...

    def act(self, op: Operation, check: UrlCheck) -> Effect: ...


def page_changed() -> ToolError:
    return ToolError("transient", CHANGED, retryable=False)


def _str(raw: Mapping[str, Any], key: str) -> str:
    value = raw.get(key)
    return value if isinstance(value, str) else ""


def _opt(raw: Mapping[str, Any], key: str) -> str | None:
    value = raw.get(key)
    return value if isinstance(value, str) else None


def info_from_raw(raw: Mapping[str, Any]) -> ElementInfo:
    return ElementInfo(
        tag=_str(raw, "tag").lower(),
        role=_str(raw, "role"),
        type=_str(raw, "type"),
        name_attr=_str(raw, "name"),
        id_attr=_str(raw, "id"),
        autocomplete=_str(raw, "autocomplete"),
        label=_str(raw, "label"),
        text=_str(raw, "text"),
        placeholder=_str(raw, "placeholder"),
        href=_str(raw, "href"),
        target=_str(raw, "target"),
        form_method=_str(raw, "fmethod"),
        form_action=_str(raw, "faction"),
        form_role=_str(raw, "frole"),
        in_form=raw.get("inform") is True,
        aria_expanded=_opt(raw, "aexp"),
        aria_haspopup=_opt(raw, "ahas"),
        aria_pressed=_opt(raw, "apress"),
        contenteditable=_opt(raw, "ce"),
        disabled=raw.get("disabled") is True,
        page_url=_str(raw, "page_url"),
        default_button_formaction=_str(raw, "dfaction"),
        default_button_formmethod=_str(raw, "dfmethod"),
    )


_TEXT_TYPES: Final = frozenset({"text", "email", "tel", "url", "number", ""})
_BUTTON_TYPES: Final = frozenset({"submit", "button", "reset", "image"})


def kind_of(info: ElementInfo, editable: bool) -> str:
    tag, kind, role = info.tag, info.type, (info.role.split() or [""])[0].lower()
    if tag in ("a", "area") and info.href:
        return "link"
    if tag == "input":
        if kind in _BUTTON_TYPES:
            return "button"
        if kind in ("search", "checkbox", "radio", "password", "file"):
            return "searchbox" if kind == "search" else kind
        return "textbox" if kind in _TEXT_TYPES else f"input-{kind}"
    if tag in ("textarea", "select", "button", "summary"):
        return tag
    if editable:
        return "editable"
    return role or tag


def _state(raw: Mapping[str, Any], info: ElementInfo, kind: str) -> str:
    states = ["disabled"] if info.disabled else []
    if kind in ("checkbox", "radio"):
        states.append("checked" if raw.get("checked") is True else "unchecked")
    if info.aria_expanded in ("true", "false"):
        states.append("expanded" if info.aria_expanded == "true" else "collapsed")
    if info.aria_pressed in ("true", "false"):
        states.append("pressed" if info.aria_pressed == "true" else "not pressed")
    states += [name for name in ("readonly", "required") if raw.get(name) is True]
    return ",".join(states)


def element_from_raw(ref: str, raw: Mapping[str, Any]) -> Element:
    info = info_from_raw(raw)
    kind = kind_of(info, raw.get("editable") is True)
    options = tuple(
        (str(o[0]), str(o[1]))
        for o in raw.get("options") or ()
        if isinstance(o, list) and len(o) > 1
    )
    return Element(
        ref=ref,
        kind=kind,
        label=_str(raw, "shown"),
        value="" if kind in ("checkbox", "radio") else _str(raw, "value"),
        state=_state(raw, info, kind),
        href=info.href if kind == "link" else "",
        options=options,
        info=info,
    )


def build_snapshot(
    number: int, url: str, raws: Sequence[Mapping[str, Any]], limit: int
) -> Snapshot:
    elements = tuple(element_from_raw(f"s{number}e{i}", raw) for i, raw in enumerate(raws[:limit]))
    return Snapshot(number=number, url=url, elements=elements, more=len(raws) > limit)


def dialog_notes(kinds: Sequence[str]) -> tuple[str, ...]:
    return tuple(
        f"the page showed a {_DIALOG_WORDS.get(kind, 'browser')} dialog; it was dismissed"
        for kind in kinds[:5]
    )


def pick_option(options: Sequence[Sequence[Any]], wanted: str) -> int | None:
    """Index of the enabled option whose value or label is `wanted` (exact, then ignoring case)."""
    for same in (lambda x: x == wanted, lambda x: str(x).casefold() == wanted.casefold()):
        for i, option in enumerate(options):
            if not option[2] and (same(option[0]) or same(option[1])):
                return i
    return None


def _same_text(typed: str, read: str, editable: bool) -> bool:
    def norm(text: str) -> str:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        return text.rstrip("\n") if editable else text

    return norm(typed) == norm(read)


# ---- live pages ----------------------------------------------------------------------------


class PageGuard:
    """Per-page event policy on the owner thread: dialogs are dismissed, downloads cancelled.

    A download is kept only while `expect_download` is open and only the first one.
    """

    def __init__(self) -> None:
        self._seen: weakref.WeakSet[Any] = weakref.WeakSet()
        self._dialogs: list[str] = []
        self._slot: list[Any] | None = None
        self.cancelled = 0  # downloads refused so far (nobody asked for them)

    def attach(self, page: Any) -> None:
        if page in self._seen:
            return
        self._seen.add(page)
        page.on("dialog", self._on_dialog)
        page.on("download", self._on_download)

    def _on_dialog(self, dialog: Any) -> None:
        with contextlib.suppress(Exception):
            self._dialogs.append(str(dialog.type))
            dialog.dismiss()

    def _on_download(self, download: Any) -> None:
        if self._slot is not None and not self._slot:
            self._slot.append(download)
            return
        self.cancelled += 1
        with contextlib.suppress(Exception):
            download.cancel()
        with contextlib.suppress(Exception):
            download.delete()

    def drain(self) -> tuple[str, ...]:
        seen, self._dialogs = tuple(self._dialogs), []
        return seen

    @contextlib.contextmanager
    def expect_download(self) -> Iterator[list[Any]]:
        self._slot = []
        try:
            yield self._slot
        finally:
            self._slot = None


@dataclass
class _Live:
    number: int
    page: Any
    url: str
    handles: tuple[Any, ...]

    def handle(self, ref: str) -> Any:
        match = re.fullmatch(rf"s{self.number}e(\d+)", ref)
        if match is None or int(match[1]) >= len(self.handles):
            raise ToolError("not_found", STALE)
        return self.handles[int(match[1])]


def _action_error(exc: Exception) -> ToolError:
    if "Timeout" in type(exc).__name__:
        message = "the element could not be used in time (hidden, covered or not stable)"
        return ToolError("timeout", message, retryable=False)
    return ToolError("transient", "the browser action failed; call browser.elements again", False)


class LiveDriver:
    """Interactive actions on Playwright pages. Every method runs on the owner thread."""

    def __init__(
        self,
        guard: PageGuard,
        pages: Callable[[], list[Any]],
        activate: Callable[[Any], None],
    ) -> None:
        self.guard = guard
        self._pages = pages
        self._activate = activate
        self._live: _Live | None = None
        self._numbers = itertools.count(1)

    def _release(self) -> None:
        live, self._live = self._live, None
        for handle in live.handles if live else ():
            with contextlib.suppress(Exception):
                handle.dispose()

    def elements(self, page: Any, limit: int) -> Snapshot:
        self._release()
        number = next(self._numbers)
        url = page.url
        if not url.lower().startswith(("http://", "https://")):
            raise ToolError("not_found", "no web page is open; call browser.navigate first")
        if page.evaluate(READY) is not True:
            raise ToolError(
                "transient",
                "this page was opened before the browser protection started; reload it with "
                "browser.navigate",
                retryable=False,
            )
        root = page.evaluate_handle(CALL, [None, limit + 1])
        try:
            raws = root.get_property("infos").json_value()
            nodes = root.get_property("nodes").get_properties()
            handles = tuple(nodes[str(i)].as_element() for i in range(min(len(raws), limit)))
        finally:
            root.dispose()
        self._live = _Live(number, page, url, handles)
        return build_snapshot(number, url, raws, limit)

    def act(self, page: Any, op: Operation, check: UrlCheck) -> Effect:
        self.guard.drain()
        try:
            if op.kind == "scroll":
                return self._scroll(page, op.direction)
            live = self._require(page, op)
            targets = (*op.targets, *((op.submit,) if op.submit else ()))
            rows = self._reread(page, live, targets)
            handles = [live.handle(t.ref) for t in targets]
            if op.kind == "download":
                return self._download(page, handles[0], op)
            if op.kind == "click":
                return self._press(page, check, lambda: self._click(handles[0]))
            return self._fill(page, check, op, handles, rows)
        except ToolError:
            raise
        except Exception as exc:
            raise _action_error(exc) from exc

    def _require(self, page: Any, op: Operation) -> _Live:
        live = self._live
        if live is None or live.number != op.snapshot or live.page is not page:
            raise page_changed()
        if page.is_closed() or page.url != live.url:
            raise page_changed()
        return live

    def _reread(self, page: Any, live: _Live, targets: Sequence[Target]) -> list[dict[str, Any]]:
        handles = [live.handle(t.ref) for t in targets]
        try:
            rows = page.evaluate(CALL, [handles, 0])
        except Exception:
            raise page_changed() from None
        for target, row in zip(targets, rows, strict=True):
            if not (row.get("connected") and row.get("visible")):
                raise page_changed()
            if info_from_raw(row) != target.expected:
                raise page_changed()
        return list(rows)

    @staticmethod
    def _click(handle: Any) -> None:
        handle.click(timeout=BROWSER_CLICK_TIMEOUT_S * 1000, no_wait_after=True)

    def _read_page(self, page: Any, check: UrlCheck) -> Page:
        if page.url == "about:blank":
            return Page("about:blank", "", 0, "", ())
        return snapshot_page(page, 200, check)

    def _press(self, page: Any, check: UrlCheck, do: Callable[[], None]) -> Effect:
        """Run a click or key press, wait briefly for a navigation or a new tab, read the result."""
        before, old = list(self._pages()), page.url
        do()
        page.wait_for_timeout(300)
        fresh = [p for p in self._pages() if p not in before and not p.is_closed()]
        target = fresh[-1] if fresh else page
        if fresh:
            self._activate(target)
        with contextlib.suppress(Exception):
            target.wait_for_load_state("domcontentloaded", timeout=BROWSER_SETTLE_S * 1000)
        result = self._read_page(target, check)
        navigated = target is not page or target.url != old
        return Effect(result, bool(fresh), navigated, self.guard.drain())

    def _fill(
        self,
        page: Any,
        check: UrlCheck,
        op: Operation,
        handles: list[Any],
        rows: list[dict[str, Any]],
    ) -> Effect:
        for target, handle, row in zip(op.targets, handles, rows, strict=False):
            if row.get("tag") == "select":
                self._choose(page, handle, row, target)
            else:
                self._type(handle, row, target)
        count = len(op.targets)
        detail = f"{count} field{'s' if count != 1 else ''} set; values read back"
        if op.submit is not None:
            return self._press(page, check, lambda: self._click(handles[-1]))
        if op.press_enter:
            return self._press(
                page,
                check,
                lambda: handles[0].press("Enter", timeout=BROWSER_CLICK_TIMEOUT_S * 1000),
            )
        return Effect(dialogs=self.guard.drain(), detail=detail)

    @staticmethod
    def _type(handle: Any, row: Mapping[str, Any], target: Target) -> None:
        editable = row.get("editable") is True
        handle.fill(target.value, timeout=BROWSER_CLICK_TIMEOUT_S * 1000)
        raw = handle.inner_text() if editable else handle.input_value()
        if not _same_text(target.value, raw, editable):
            raise ToolError("transient", "the typed text could not be verified in the field", False)

    @staticmethod
    def _choose(page: Any, handle: Any, row: Mapping[str, Any], target: Target) -> None:
        options = [o for o in row.get("options") or () if isinstance(o, list) and len(o) > 2]
        index = pick_option(options, target.value)
        if index is None:
            raise ToolError("invalid_args", "no such option in the list", retryable=False)
        handle.select_option(index=index, timeout=BROWSER_CLICK_TIMEOUT_S * 1000)
        if page.evaluate(CALL, [[handle], 0])[0].get("selected") != index:
            raise ToolError("transient", "the option could not be verified", retryable=False)

    def _scroll(self, page: Any, direction: str) -> Effect:
        y, height, total = page.evaluate(_SCROLL, [direction])
        spot = "top" if y <= 0 else "bottom" if y + height >= total - 1 else "middle"
        return Effect(detail=f"scrolled {direction}; now at the {spot} of the page")

    def _download(self, page: Any, handle: Any, op: Operation) -> Effect:
        assert op.save is not None
        start, began = page.url, time.monotonic()
        with self.guard.expect_download() as slot:
            self._click(handle)
            while not slot and time.monotonic() - began < BROWSER_DOWNLOAD_TIMEOUT_S:
                page.wait_for_timeout(200)
                if time.monotonic() - began > BROWSER_SETTLE_S and page.url != start:
                    break
        if not slot:
            raise ToolError("not_found", "the element did not start a download", retryable=False)
        download = slot[0]
        try:
            stored = op.save(Path(download.path()), str(download.suggested_filename))
        except ToolError:
            raise
        except Exception:
            raise ToolError("transient", "the download failed", retryable=False) from None
        finally:
            with contextlib.suppress(Exception):
                download.delete()
        return Effect(stored=stored, dialogs=self.guard.drain())


# ---- mock pages ----------------------------------------------------------------------------

_MOCK_ROLES: Final = frozenset(
    {"button", "link", "tab", "menuitem", "checkbox", "radio", "switch", "option", "textbox"}
    | {"searchbox", "combobox"}
)
_MOCK_HIDDEN: Final = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)
_MOCK_CONTROLS: Final = frozenset({"input", "button", "select", "textarea"})
_MOCK_INVISIBLE: Final = frozenset({"head", "script", "style", "template", "noscript", "title"})


class _MNode:
    def __init__(self, index: int, tag: str, attrs: dict[str, str], parent: _MNode | None) -> None:
        self.index, self.tag, self.attrs, self.parent = index, tag, attrs, parent
        self.chunks: list[str] = []
        self.hidden = (
            (parent is not None and parent.hidden)
            or tag in _MOCK_INVISIBLE
            or "hidden" in attrs
            or bool(_MOCK_HIDDEN.search(attrs.get("style", "")))
        )

    @property
    def text(self) -> str:
        return "".join(self.chunks)


class _Builder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.nodes: list[_MNode] = []
        self._stack: list[_MNode] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        parent = self._stack[-1] if self._stack else None
        node = _MNode(len(self.nodes), tag, {k: v or "" for k, v in attrs}, parent)
        self.nodes.append(node)
        if tag not in _VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i].tag == tag:
                del self._stack[i:]
                return

    def handle_data(self, data: str) -> None:
        for node in self._stack:
            node.chunks.append(data)


class MockDocument:
    """An HTML string as a DOM: the same raw facts as the JS reader gives for a live page."""

    def __init__(self, url: str, html: str, values: Mapping[tuple[str, int], str]) -> None:
        builder = _Builder()
        builder.feed(html)
        builder.close()
        self.url, self.nodes, self._values = url, builder.nodes, values
        self.candidates = [n for n in self.nodes if not n.hidden and self._interactive(n)]

    @staticmethod
    def _interactive(n: _MNode) -> bool:
        a = n.attrs
        if n.tag in ("a", "area"):
            return "href" in a
        if n.tag == "input":
            return a.get("type", "").lower() != "hidden"
        ce = a.get("contenteditable")
        if ce is not None and ce.lower() == "false":
            return False
        return (
            n.tag in ("button", "select", "textarea", "summary")
            or ce is not None
            or "onclick" in a
            or a.get("role", "").lower() in _MOCK_ROLES
        )

    def control_type(self, n: _MNode) -> str:
        kind = n.attrs.get("type", "").strip().lower()
        if n.tag == "button":
            return kind if kind in ("submit", "reset", "button") else "submit"
        return (kind or "text") if n.tag == "input" else ""

    def form_of(self, n: _MNode) -> _MNode | None:
        if n.tag not in _MOCK_CONTROLS:
            return None
        if "form" in n.attrs:
            wanted = n.attrs["form"]
            return next(
                (x for x in self.nodes if x.tag == "form" and x.attrs.get("id") == wanted), None
            )
        parent = n.parent
        while parent is not None and parent.tag != "form":
            parent = parent.parent
        return parent

    def submit_button(self, form: _MNode) -> _MNode | None:
        return next(
            (
                n
                for n in self.nodes
                if n.tag in ("button", "input")
                and self.form_of(n) is form
                and self.control_type(n) in ("submit", "image")
            ),
            None,
        )

    def _label_text(self, n: _MNode) -> str:
        found = ""
        for node in self.nodes:
            if node.tag == "label" and (
                (n.attrs.get("id") and node.attrs.get("for") == n.attrs["id"])
                or any(n is d for d in self._descendants(node))
            ):
                found += node.text + " "
        return found

    def _descendants(self, node: _MNode) -> Iterator[_MNode]:
        return (x for x in self.nodes if self._inside(x, node))

    @staticmethod
    def _inside(x: _MNode, root: _MNode) -> bool:
        parent = x.parent
        while parent is not None:
            if parent is root:
                return True
            parent = parent.parent
        return False

    def options_of(self, n: _MNode) -> list[list[Any]]:
        out: list[list[Any]] = []
        for o in self.nodes:
            if o.tag == "option" and self._inside(o, n):
                out.append([o.attrs.get("value", o.text), o.text, "disabled" in o.attrs])
        return out[:_OPTION_LIMIT]

    def describe(self, n: _MNode) -> dict[str, Any]:
        a, tag = n.attrs, n.tag
        form = self.form_of(n)
        kind = self.control_type(n)
        by = " ".join(
            x.text
            for i in a.get("aria-labelledby", "").split()
            for x in self.nodes
            if x.attrs.get("id") == i
        )
        own = self._label_text(n) if tag in _MOCK_CONTROLS else ""
        is_button = tag == "input" and kind in _BUTTON_TYPES
        sources = [by, a.get("aria-label", ""), own, a.get("title", ""), a.get("alt", "")]
        sources.append(a.get("value", "") if is_button else "")
        parts = [s for s in sources if s]
        ce = a.get("contenteditable")
        editable = ce is not None and ce.lower() != "false"
        plain = tag in ("input", "textarea", "select") or editable
        text = "" if plain else n.text
        shown = next(iter(parts), a.get("placeholder", "") if plain else text)
        href = urljoin(self.url, a["href"].strip()) if tag in ("a", "area") and "href" in a else ""
        row: dict[str, Any] = {
            "tag": tag.upper(),
            "role": a.get("role", ""),
            "type": kind,
            "name": a.get("name", ""),
            "id": a.get("id", ""),
            "autocomplete": a.get("autocomplete", ""),
            "label": " | ".join(parts),
            "shown": shown,
            "text": text,
            "placeholder": a.get("placeholder", ""),
            "href": href,
            "target": a.get("target", ""),
            "fmethod": "",
            "faction": "",
            "frole": "",
            "inform": form is not None,
            "aexp": a.get("aria-expanded"),
            "ahas": a.get("aria-haspopup"),
            "apress": a.get("aria-pressed"),
            "ce": ce,
            "disabled": "disabled" in a or a.get("aria-disabled") == "true",
            "page_url": self.url,
            "dfaction": "",
            "dfmethod": "",
            "visible": not n.hidden,
            "connected": True,
            "editable": editable,
            "checked": "checked" in a,
            "readonly": "readonly" in a,
            "required": "required" in a,
            "options": [],
            "selected": -1,
        }
        if form is not None:
            method = form.attrs.get("method", "get").strip().lower()
            row["fmethod"] = method if method in ("get", "post", "dialog") else "get"
            row["faction"] = urljoin(self.url, form.attrs.get("action", "").strip() or self.url)
            row["frole"] = form.attrs.get("role", "")
            button = self.submit_button(form)
            if button is not None:
                formaction = button.attrs.get("formaction")
                row["dfaction"] = "" if formaction is None else urljoin(self.url, formaction)
                row["dfmethod"] = button.attrs.get("formmethod", "")
        row["value"] = self.value_of(n, row)
        return row

    def value_of(self, n: _MNode, row: dict[str, Any]) -> str:
        typed = self._values.get((self.url, n.index))
        if n.tag == "select":
            options = row["options"] = self.options_of(n)
            wanted = typed if typed is not None else ""
            index = next((i for i, o in enumerate(options) if o[0] == wanted), 0)
            row["selected"] = index if options else -1
            return str(options[index][1]) if options else ""
        if row["type"] in ("password", "file", "hidden"):
            return ""
        if typed is not None:
            return typed
        if n.tag == "textarea":
            return n.text
        return n.attrs.get("value", "") if n.tag == "input" else ""


@dataclass(frozen=True)
class Submission:
    method: str
    url: str
    fields: dict[str, str]


@dataclass
class MockActions:
    """Interactive behaviour of `MockBrowserLayer`; state is public so tests can inspect it."""

    layer: Any
    values: dict[tuple[str, int], str] = field(default_factory=dict)
    submissions: list[Submission] = field(default_factory=list)
    downloads: dict[str, tuple[str, bytes]] = field(default_factory=dict)  # href -> (name, data)
    cancelled_downloads: int = 0
    pending_dialogs: list[str] = field(default_factory=list)
    scroll: int = 0
    _count: int = 0
    _snap: tuple[int, str, int] | None = None  # number, url, tab identity

    def _page(self) -> Page:
        page = self.layer.current()
        if page is None:
            raise ToolError("not_found", "no web page is open; call browser.navigate first")
        return page

    def _document(self, page: Page) -> MockDocument:
        html = self.layer.pages.get(page.url, (0, ""))[1]
        return MockDocument(page.url, html, self.values)

    def elements(self, limit: int) -> Snapshot:
        number = self._count = self._count + 1
        page = self._page()
        doc = self._document(page)
        raws = [doc.describe(n) for n in doc.candidates]
        self._snap = (number, page.url, id(self.layer._history))
        return build_snapshot(number, page.url, raws, limit)

    def act(self, op: Operation, check: UrlCheck) -> Effect:
        if op.kind == "scroll":
            self.scroll = max(0, min(5, self.scroll + {"down": 1, "up": -1}.get(op.direction, 0)))
            self.scroll = (
                0 if op.direction == "top" else 5 if op.direction == "bottom" else self.scroll
            )
            spot = "top" if self.scroll == 0 else "bottom" if self.scroll == 5 else "middle"
            return Effect(detail=f"scrolled {op.direction}; now at the {spot} of the page")
        page = self._page()
        doc = self._document(page)
        if self._snap != (op.snapshot, page.url, id(self.layer._history)):
            raise page_changed()
        targets = (*op.targets, *((op.submit,) if op.submit else ()))
        nodes: list[_MNode] = []
        for target in targets:
            index = int(target.ref.rsplit("e", 1)[1])
            if index >= len(doc.candidates):
                raise page_changed()
            node = doc.candidates[index]
            if info_from_raw(doc.describe(node)) != target.expected:
                raise page_changed()
            nodes.append(node)
        dialogs, self.pending_dialogs = tuple(self.pending_dialogs), []
        if op.kind == "download":
            return self._download(doc, nodes[0], op)
        if op.kind == "click":
            return self._click(doc, nodes[0], check, dialogs)
        return self._fill(doc, op, nodes, check, dialogs)

    def _fill(
        self, doc: MockDocument, op: Operation, nodes: list[_MNode], check: UrlCheck, dialogs: Any
    ) -> Effect:
        for target, node in zip(op.targets, nodes, strict=False):
            if node.tag == "select":
                options = doc.options_of(node)
                hit = next((o for o in options if target.value in (o[0], o[1]) and not o[2]), None)
                if hit is None:
                    raise ToolError("invalid_args", "no such option in the list", retryable=False)
                self.values[(doc.url, node.index)] = str(hit[0])
            else:
                self.values[(doc.url, node.index)] = target.value
        if op.submit is not None:
            return self._click(doc, nodes[-1], check, dialogs)
        if op.press_enter:
            form = doc.form_of(nodes[0])
            if form is not None:
                return self._submit(doc, form, check, dialogs)
        return Effect(dialogs=dialogs, detail="values set and read back")

    def _click(self, doc: MockDocument, node: _MNode, check: UrlCheck, dialogs: Any) -> Effect:
        if node.tag in ("a", "area") and "href" in node.attrs:
            href = urljoin(doc.url, node.attrs["href"].strip())
            if href in self.downloads:
                self.cancelled_downloads += 1  # a click never saves a download
                return Effect(page=self._page(), dialogs=dialogs)
            new_tab = node.attrs.get("target", "").lower() == "_blank"
            page = self.layer.new_tab(href, check)[1] if new_tab else self.layer.goto(href, check)
            return Effect(page, new_tab, True, dialogs)
        form = doc.form_of(node)
        if form is not None and doc.control_type(node) in ("submit", "image"):
            return self._submit(doc, form, check, dialogs)
        return Effect(page=self._page(), dialogs=dialogs)

    def _submit(self, doc: MockDocument, form: _MNode, check: UrlCheck, dialogs: Any) -> Effect:
        fields = {}
        for n in doc.nodes:
            if (
                n.tag in ("input", "select", "textarea")
                and doc.form_of(n) is form
                and n.attrs.get("name")
            ):
                row = doc.describe(n)
                if row["type"] in ("submit", "button", "image", "reset", "file"):
                    continue
                if n.tag == "select" and row["options"]:
                    value = str(row["options"][max(row["selected"], 0)][0])
                else:
                    value = row["value"]
                fields[n.attrs["name"]] = value
        method = form.attrs.get("method", "get").strip().lower()
        action = urljoin(doc.url, form.attrs.get("action", "").strip() or doc.url)
        self.submissions.append(Submission(method.upper(), action.split("?")[0], fields))
        base = urlsplit(action)
        query = urlencode(fields) if method != "post" else base.query
        full = urlunsplit((base.scheme, base.netloc, base.path, query, ""))
        target = next((u for u in (full, action.split("?")[0]) if u in self.layer.pages), None)
        if target is None:
            return Effect(page=self._page(), dialogs=dialogs)
        return Effect(self.layer.goto(target, check), False, True, dialogs)

    def _download(self, doc: MockDocument, node: _MNode, op: Operation) -> Effect:
        assert op.save is not None
        href = urljoin(doc.url, node.attrs.get("href", ""))
        if href not in self.downloads:
            raise ToolError("not_found", "the element did not start a download", retryable=False)
        name, data = self.downloads[href]
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp) / "download.tmp"
            temp.write_bytes(data)
            return Effect(stored=op.save(temp, name))

    def start_page_download(self) -> None:
        """A page starts a download by itself: it is cancelled and nothing is stored."""
        self.cancelled_downloads += 1
