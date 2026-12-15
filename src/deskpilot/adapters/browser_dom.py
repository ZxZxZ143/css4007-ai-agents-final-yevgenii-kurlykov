"""DOM access for the interactive browser tools: one fixed JS reader, a live driver, a mock page.

Everything the policy decides on (`ElementInfo`) comes from one JS function, installed as an init
script so that it runs before the page's own scripts. It keeps the native getters and methods it
needs in a closure, builds records and lists without a prototype (so setters or `toJSON` the page
adds to Object.prototype or Array.prototype are never reached), uses no iteration protocol or
regular expression, and returns JSON text. Each node is described in its own call, so no array of
nodes passes through page-visible code. The reader still runs in the page's own JS world: a page
that breaks Playwright's own plumbing makes the tool fail (closed), it does not change the answer.

What stays possible and is only partly covered: the page can change the DOM at any time (the
action-time re-read, the hover re-check and the pre-submit re-check catch what they read); a
handler added with addEventListener is invisible (only inline `on*` attributes are seen); mouse
down/up handlers run between the last check and the click; the page can show other text than the
DOM holds (CSS pseudo-elements, images); typing into a search field runs the site's own input
handlers (the data they could send is limited by the egress rule). Downloads: a link is fetched by
navigating to its verified href with the response made an attachment, and only the download of
that navigation is kept; a control that is clicked keeps the first download and refuses when a
second starts within a short window (a later second one is only cancelled). A page that was open
before the init script was installed is refused until it is reloaded.

`LiveDriver` runs on the Playwright owner thread. `MockActions` offers the same behaviour on the
in-memory pages of `MockBrowserLayer`, deterministically, and can simulate a page that changes.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import re
import tempfile
import time
import weakref
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Final, Protocol
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

from deskpilot.adapters.base import ToolError
from deskpilot.adapters.browser import _VOID_TAGS, Page, UrlCheck, snapshot_page
from deskpilot.adapters.browser_policy import ElementInfo
from deskpilot.adapters.downloads import MAX_DOWNLOAD_BYTES, StoredFile, pdf_name
from deskpilot.limits import (
    BROWSER_CLICK_TIMEOUT_S,
    BROWSER_DOM_CHARS,
    BROWSER_DOWNLOAD_TIMEOUT_S,
    BROWSER_SETTLE_S,
)

CHANGED: Final = "the page changed; call browser.elements again"
STALE: Final = "unknown or stale element ref; call browser.elements again"
CHANGED_FILLED: Final = (
    "the page changed while the fields were filled: they are filled but nothing was sent; "
    "call browser.elements again"
)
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
  const define = Object.defineProperty, S = String, setProto = Reflect.setPrototypeOf;
  const makeObject = Object.create, stringify = JSON.stringify, json = JSON;
  const sSlice = String.prototype.slice, sLower = String.prototype.toLowerCase;
  const sSplit = String.prototype.split, aJoin = Array.prototype.join;
  const getter = (C, n) => { const d = gopd(C.prototype, n); return d && d.get ? d.get : null; };
  const meth = (C, n) => { const d = gopd(C.prototype, n); return d && d.value ? d.value : null; };
  const rd = (f, o) => { if (!f) return undefined; try { return apply(f, o, []);
      } catch (e) { return undefined; } };
  // Records and lists have no prototype: assignment cannot reach a setter the page installed on
  // Object.prototype or Array.prototype, and JSON.stringify finds no toJSON.
  const rec = () => makeObject(null);
  const list = () => { const a = []; setProto(a, null); return a; };
  const push = (a, v) => { a[a.length] = v; };
  const tagName = getter(Element, 'tagName'), isConn = getter(Node, 'isConnected');
  const textOf = getter(Node, 'textContent'), editableOf = getter(HTMLElement, 'isContentEditable');
  const getAttr = meth(Element, 'getAttribute'), matches = meth(Element, 'matches');
  const attrNames = meth(Element, 'getAttributeNames');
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
  const lower = (s) => apply(sLower, S(s || ''), []);
  const hasHandler = (el) => {
    const names = attrNames ? rd(attrNames, el) : null;
    const n = names ? names.length : 0;
    for (let i = 0; i < n && i < 200; i++) {
      if (apply(sSlice, lower(names[i]), [0, 2]) === 'on') return true;
    }
    return false;
  };
  const isSubmit = (c) => {
    const tag = lower(rd(tagName, c));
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
    const tag = lower(rd(tagName, el));
    const k = kit(tag);
    const f = k && k.form ? rd(k.form, el) : null;
    const type = k && k.type ? S(rd(k.type, el) || '') : '';
    const secret = type === 'password' || type === 'file' || type === 'hidden';
    const parts = list();
    const add = (s) => { if (typeof s === 'string' && s !== '') push(parts, cut(s)); };
    let by = '';
    const ids = attr(el, 'aria-labelledby');
    if (ids) {
      const names = apply(sSplit, ids, [' ']);
      for (let i = 0; i < names.length && i < 8; i++) {
        const ref = names[i] === '' ? null : apply(byId, document, [names[i]]);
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
          const d = kit(lower(rd(tagName, els[i])));
          dfaction = attr(els[i], 'formaction') === null ? '' : cut(rd(d.formAction, els[i]));
          dfmethod = attrS(els[i], 'formmethod');
          break;
        }
      }
    }
    let ownAction = '';
    if (k && k.formAction && attr(el, 'formaction') !== null) ownAction = cut(rd(k.formAction, el));
    let value = '', selected = -1;
    const options = list();
    if (tag === 'select') {
      const os = rd(k.options, el);
      const n = os ? rd(optLen, os) : 0;
      selected = rd(k.selectedIndex, el);
      for (let i = 0; i < n && i < """
    + str(_OPTION_LIMIT)
    + r"""; i++) {
        const o = list();
        push(o, cut(rd(oValue, os[i]))); push(o, cut(rd(oText, os[i])));
        push(o, rd(oOff, os[i]) === true);
        push(options, o);
      }
      if (selected >= 0 && selected < options.length) value = options[selected][1];
    } else if (editable) value = txt(el);
    else if (k && k.value && !secret) value = cut(rd(k.value, el));
    const off = (k && apply(matches, el, [':disabled'])) || attr(el, 'aria-disabled') === 'true';
    const r = rec();
    r.tag = tag; r.role = attrS(el, 'role'); r.type = type; r.name = attrS(el, 'name');
    r.id = attrS(el, 'id'); r.autocomplete = attrS(el, 'autocomplete');
    r.label = cut(apply(aJoin, parts, [' | '])); r.shown = cut(name); r.text = text;
    r.placeholder = attrS(el, 'placeholder'); r.href = href; r.target = attrS(el, 'target');
    r.fmethod = fmethod; r.faction = faction; r.frole = frole; r.inform = !!f;
    r.aexp = attr(el, 'aria-expanded'); r.ahas = attr(el, 'aria-haspopup');
    r.apress = attr(el, 'aria-pressed'); r.ce = attr(el, 'contenteditable');
    r.disabled = !!off; r.page_url = cut(rd(docUrl, document)); r.dfaction = dfaction;
    r.dfmethod = dfmethod; r.ownaction = ownAction; r.ownmethod = attrS(el, 'formmethod');
    r.owntarget = attrS(el, 'formtarget'); r.inline = hasHandler(el);
    r.visible = visible(el); r.connected = rd(isConn, el) === true; r.editable = editable;
    r.value = value; r.checked = !!(k && k.checked && rd(k.checked, el) === true);
    r.readonly = attr(el, 'readonly') !== null; r.required = attr(el, 'required') !== null;
    r.options = options; r.selected = typeof selected === 'number' ? selected : -1;
    return r;
  };
  const SEL = 'a[href],area[href],button,input,select,textarea,summary,[contenteditable],[onclick],'
    + '[role=button],[role=link],[role=tab],[role=menuitem],[role=checkbox],[role=radio],'
    + '[role=switch],[role=option],[role=textbox],[role=searchbox],[role=combobox]';
  const toJson = (v) => apply(stringify, json, [v]);
  const collect = (limit) => {
    const all = apply(qsa, document, [SEL]);
    const n = rd(listLen, all) || 0;
    const infos = list(), nodes = list();
    for (let i = 0; i < n && i < 3000 && infos.length < limit; i++) {
      const el = all[i];
      if (attr(el, 'type') !== null && lower(attr(el, 'type')) === 'hidden') continue;
      if (attr(el, 'contenteditable') === 'false') continue;
      const d = describe(el);
      if (!d.visible) continue;
      push(infos, d);
      push(nodes, el);
    }
    const out = rec();
    out.json = toJson(infos); out.nodes = nodes;
    return out;
  };
  // entry(null, limit) lists the page; entry(node) describes one node. Both return JSON text.
  const entry = (node, limit) => (node ? toJson(describe(node)) : collect(limit));
  if (!Object.prototype.hasOwnProperty.call(window, NAME)) {
    define(window, NAME, { value: entry, writable: false, configurable: false, enumerable: false });
  }
})();
"""
)
CALL_PAGE: Final = "(limit) => window.__deskpilot_dom__(null, limit)"
CALL_NODE: Final = "(node) => window.__deskpilot_dom__(node, 0)"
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
    value: str = ""  # text to type, the option to select, or "on" / "off" for a checkbox or radio


@dataclass(frozen=True)
class Operation:
    kind: str  # click, type, select, fill, scroll, download, download_url, check (verify only)
    snapshot: int = 0
    targets: tuple[Target, ...] = ()
    submit: Target | None = None  # fill_form: the submit control
    press_enter: bool = False  # type: press Enter afterwards
    direction: str = ""
    save: Callable[[Path, str], StoredFile] | None = None
    url: str = ""  # download_url: the checked address to fetch as an attachment
    page_url: str = ""  # download_url: the page the approval was about ("" for a link by URL)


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
        formaction=_str(raw, "ownaction"),
        formmethod=_str(raw, "ownmethod"),
        formtarget=_str(raw, "owntarget"),
        inline_handler=raw.get("inline") is True,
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

    A download is kept only while `expect_download` is open, and only one (the first, or the first
    that the `match` predicate accepts).
    """

    def __init__(self) -> None:
        self._seen: weakref.WeakSet[Any] = weakref.WeakSet()
        self._dialogs: list[str] = []
        self._slot: list[Any] | None = None
        self._match: Callable[[Any], bool] | None = None
        self.extra = 0  # downloads that started while one was already kept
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
        if self._slot is not None:
            if not self._slot and (self._match is None or self._match(download)):
                self._slot.append(download)
                return
            if self._slot:
                self.extra += 1
        self.cancelled += 1
        with contextlib.suppress(Exception):
            download.cancel()
        with contextlib.suppress(Exception):
            download.delete()

    def drain(self) -> tuple[str, ...]:
        seen, self._dialogs = tuple(self._dialogs), []
        return seen

    @contextlib.contextmanager
    def expect_download(self, match: Callable[[Any], bool] | None = None) -> Iterator[list[Any]]:
        """Keep the first download (or the first one `match` accepts); cancel the others."""
        self._slot, self._match, self.extra = [], match, 0
        try:
            yield self._slot
        finally:
            self._slot = self._match = None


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


_SLICE_MS: Final = 200
_LATE_MS: Final = 800
_HTTP: Final = ("http://", "https://")
_LINK_TIMEOUT_MS: Final = 15000
_LINK_FAILED: Final = "the link could not be opened (blocked or failed); nothing was stored"
_NO_DOWNLOAD: Final = "the link did not start a download"
_REDIRECT_BLOCKED: Final = (
    "the link redirects to an address that is not allowed; nothing was stored"
)
_PAGE_NOT_FILE: Final = "the link opens a page, not a file; nothing was stored"
_HTML_TYPES: Final = ("text/html", "application/xhtml")
_NAMED: Final = re.compile(r"filename\*?\s*=[^;]*\.[a-z0-9]{1,10}[\"']?\s*(;|$)", re.IGNORECASE)


class _LinkNav:
    """Turns the main-frame document response of one link navigation into an attachment.

    Only the chain of the first main-frame document (redirects share one network id) is touched;
    error statuses and HTML pages are answered with an empty 204, so the page stays as it was.
    """

    def __init__(self, check: UrlCheck) -> None:
        self.check = check
        self.href = ""  # the URL of our own request (without fragment)
        self.net = ""
        self.url = ""  # the final URL whose response was made an attachment
        self.error = ""
        self.pdf = False  # the response says application/pdf
        self.named = False  # the server gave a file name with an extension

    def paused(self, cdp: Any, event: Mapping[str, Any], main: str) -> None:
        rid = str(event["requestId"])
        try:
            self._decide(cdp, rid, event, main)
        except Exception:
            self.error = _LINK_FAILED
            with contextlib.suppress(Exception):
                cdp.send("Fetch.fulfillRequest", {"requestId": rid, "responseCode": 204})

    def _redirect(
        self, cdp: Any, rid: str, event: Mapping[str, Any], headers: list[dict[str, Any]]
    ) -> None:
        """A redirect target the network rules refuse ends the navigation here, page untouched."""
        where = next((str(h["value"]) for h in headers if h["name"].lower() == "location"), "")
        try:
            self.href = self.check(urljoin(str(event["request"]["url"]), where)).split("#", 1)[0]
        except Exception:
            self.error = _REDIRECT_BLOCKED
            cdp.send("Fetch.failRequest", {"requestId": rid, "errorReason": "Aborted"})
            return
        cdp.send("Fetch.continueResponse", {"requestId": rid})

    def _decide(self, cdp: Any, rid: str, event: Mapping[str, Any], main: str) -> None:
        net = str(event.get("networkId", ""))
        first = event.get("frameId") == main and event.get("resourceType") == "Document"
        if first and not self.net and event["request"]["url"] == self.href:
            self.net = net  # our request; a download the page starts itself is another one
        status = event.get("responseStatusCode")
        if not (first and self.net and net == self.net) or not isinstance(status, int):
            cdp.send("Fetch.continueResponse", {"requestId": rid})
            return
        headers = [h for h in event.get("responseHeaders") or () if isinstance(h, dict)]
        if 300 <= status < 400:
            self._redirect(cdp, rid, event, headers)
            return
        old = next(
            (str(h["value"]) for h in headers if h["name"].lower() == "content-disposition"), ""
        )
        kind = next(
            (str(h["value"]).lower() for h in headers if h["name"].lower() == "content-type"), ""
        )
        reason = ""
        if status >= 400:
            reason = f"the server answered HTTP {status}; nothing was stored"
        elif not old.lower().lstrip().startswith("attachment") and kind.lstrip().startswith(
            _HTML_TYPES
        ):
            reason = _PAGE_NOT_FILE
        if reason:
            self.error = reason
            cdp.send("Fetch.fulfillRequest", {"requestId": rid, "responseCode": 204})
            return
        self.url = str(event["request"]["url"])
        self.pdf = kind.lstrip().startswith("application/pdf")
        self.named = _NAMED.search(old) is not None
        rest = old[old.find(";") :] if ";" in old else ""
        kept = [h for h in headers if h["name"].lower() != "content-disposition"]
        kept.append({"name": "Content-Disposition", "value": "attachment" + rest})
        cdp.send(
            "Fetch.continueResponse",
            {"requestId": rid, "responseCode": status, "responseHeaders": kept},
        )


class _Progress:
    """The transfer state of the first download of a page, from CDP `Page.downloadProgress`."""

    def __init__(self, nav: _LinkNav | None = None) -> None:
        self._nav = nav  # for a link only the download of our own navigation counts
        self.guid = ""
        self.received = 0
        self.state = "inProgress"

    def begin(self, event: Mapping[str, Any]) -> None:
        if self.guid:
            return
        if self._nav is None or (self._nav.url and event.get("url") == self._nav.url):
            self.guid = str(event.get("guid", ""))

    def update(self, event: Mapping[str, Any]) -> None:
        if str(event.get("guid", "")) != self.guid:
            return
        received = event.get("receivedBytes")
        self.received = received if isinstance(received, int) else self.received
        self.state = str(event.get("state", self.state))


def _row(text: Any) -> dict[str, Any]:
    row = json.loads(text) if isinstance(text, str) else None
    if not isinstance(row, dict):
        raise page_changed()
    return row


def _rows(text: Any) -> list[dict[str, Any]]:
    rows = json.loads(text) if isinstance(text, str) else None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise page_changed()
    return rows


def is_check(row: Mapping[str, Any]) -> bool:
    """A native checkbox or radio button."""
    return row.get("tag") == "input" and row.get("type") in ("checkbox", "radio")


def _unchanged(expected: ElementInfo, row: Mapping[str, Any], may_enable: bool) -> bool:
    """Same node facts as the policy saw. A submit control may have become enabled meanwhile."""
    if not (row.get("connected") is True and row.get("visible") is True):
        return False
    now = info_from_raw(row)
    if now == expected:
        return True
    return may_enable and expected.disabled and replace(now, disabled=True) == expected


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

    def release(self) -> None:
        live, self._live = self._live, None
        for handle in live.handles if live else ():
            with contextlib.suppress(Exception):
                handle.dispose()

    def elements(self, page: Any, limit: int) -> Snapshot:
        self.release()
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
        root = page.evaluate_handle(CALL_PAGE, limit + 1)
        try:
            raws = _rows(root.get_property("json").json_value())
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
            if op.kind == "download_url":
                if op.page_url and page.url != op.page_url:
                    raise page_changed()
                return self._download(page, op, check)
            live = self._require(page, op)
            targets = (*op.targets, *((op.submit,) if op.submit else ()))
            handles = [live.handle(t.ref) for t in targets]
            rows = self._reread(targets, handles)
            if op.kind == "check":
                return Effect()
            if op.kind == "download":
                self._arm(op, targets, handles)
                return self._download(page, op, check, handles[0])
            if op.kind == "click":
                self._arm(op, targets, handles)
                return self._press(page, check, lambda: self._click(handles[0]))
            return self._fill(page, check, op, targets, handles, rows)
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

    @staticmethod
    def _describe(handles: Sequence[Any]) -> list[dict[str, Any]]:
        """Read each node on its own: no array of nodes passes through page-visible code."""
        return [_row(handle.evaluate(CALL_NODE)) for handle in handles]

    def _reread(self, targets: Sequence[Target], handles: Sequence[Any]) -> list[dict[str, Any]]:
        try:
            rows = self._describe(handles)
        except Exception:
            raise page_changed() from None
        for target, row in zip(targets, rows, strict=True):
            if not _unchanged(target.expected, row, False):
                raise page_changed()
        return rows

    def _arm(self, op: Operation, targets: Sequence[Target], handles: Sequence[Any]) -> None:
        """Move the pointer onto the control (its hover handlers run now), then check it again."""
        handles[-1].hover(timeout=BROWSER_CLICK_TIMEOUT_S * 1000)
        self._recheck(op, targets, handles, {})

    def _recheck(
        self,
        op: Operation,
        targets: Sequence[Target],
        handles: Sequence[Any],
        picked: Mapping[int, int],
    ) -> None:
        """Right before the final click or Enter: same nodes, same form facts, same values.

        The only allowed difference is the submit control going from disabled to enabled.
        """
        filled = op.kind in ("fill", "type")
        rows = self._describe(handles)
        for i, (target, handle, row) in enumerate(zip(targets, handles, rows, strict=True)):
            is_submit = op.submit is not None and target is op.submit
            ok = _unchanged(target.expected, row, is_submit)
            if ok and filled and not is_submit:
                ok = self._value_ok(handle, row, target, picked.get(i))
            if not ok:
                raise ToolError("transient", CHANGED_FILLED, False) if filled else page_changed()

    @staticmethod
    def _value_ok(handle: Any, row: Mapping[str, Any], target: Target, picked: int | None) -> bool:
        if is_check(row):
            return row.get("checked") is (target.value == "on")
        if row.get("tag") == "select":
            return picked is None or row.get("selected") == picked
        editable = row.get("editable") is True
        read = handle.inner_text() if editable else handle.input_value()
        return _same_text(target.value, read, editable)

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
        targets: Sequence[Target],
        handles: Sequence[Any],
        rows: Sequence[dict[str, Any]],
    ) -> Effect:
        picked: dict[int, int] = {}
        for i, (target, handle, row) in enumerate(zip(op.targets, handles, rows, strict=False)):
            if row.get("tag") == "select":
                picked[i] = self._choose(handle, row, target)
            elif is_check(row):
                self._check(handle, target)
            else:
                self._type(handle, row, target)
        count = len(op.targets)
        detail = f"{count} field{'s' if count != 1 else ''} set; values read back"
        if op.submit is None and not op.press_enter:
            return Effect(dialogs=self.guard.drain(), detail=detail)
        # An input handler may have swapped form.action or relabelled the button while we typed.
        self._recheck(op, targets, handles, picked)
        if op.submit is not None:
            handles[-1].hover(timeout=BROWSER_CLICK_TIMEOUT_S * 1000)
            self._recheck(op, targets, handles, picked)
            return self._press(page, check, lambda: self._click(handles[-1]))
        return self._press(
            page,
            check,
            lambda: handles[0].press("Enter", timeout=BROWSER_CLICK_TIMEOUT_S * 1000),
        )

    @staticmethod
    def _type(handle: Any, row: Mapping[str, Any], target: Target) -> None:
        editable = row.get("editable") is True
        handle.fill(target.value, timeout=BROWSER_CLICK_TIMEOUT_S * 1000)
        raw = handle.inner_text() if editable else handle.input_value()
        if not _same_text(target.value, raw, editable):
            raise ToolError("transient", "the typed text could not be verified in the field", False)

    def _check(self, handle: Any, target: Target) -> None:
        """Bring a checkbox or radio to the approved state; a state that is right is not toggled."""
        want = target.value == "on"
        if self._describe([handle])[0].get("checked") is not want:
            handle.set_checked(want, timeout=BROWSER_CLICK_TIMEOUT_S * 1000)
        if self._describe([handle])[0].get("checked") is not want:
            raise ToolError("transient", "the checked state could not be verified", False)

    def _choose(self, handle: Any, row: Mapping[str, Any], target: Target) -> int:
        options = [o for o in row.get("options") or () if isinstance(o, list) and len(o) > 2]
        index = pick_option(options, target.value)
        if index is None:
            raise ToolError("invalid_args", "no such option in the list", retryable=False)
        handle.select_option(index=index, timeout=BROWSER_CLICK_TIMEOUT_S * 1000)
        if self._describe([handle])[0].get("selected") != index:
            raise ToolError("transient", "the option could not be verified", retryable=False)
        return index

    def _scroll(self, page: Any, direction: str) -> Effect:
        y, height, total = page.evaluate(_SCROLL, [direction])
        spot = "top" if y <= 0 else "bottom" if y + height >= total - 1 else "middle"
        return Effect(detail=f"scrolled {direction}; now at the {spot} of the page")

    def _download(self, page: Any, op: Operation, check: UrlCheck, handle: Any = None) -> Effect:
        """Start the download, watch the transfer in short slices, cancel past the limits.

        A link, or an address given by URL, is not clicked: its verified href is navigated to, and
        the main-frame response is turned into an attachment (viewers in installed browsers
        would not download it).
        """
        assert op.save is not None
        if handle is None:
            href = op.url
        else:
            expected = op.targets[0].expected
            link = expected.tag in ("a", "area") and expected.href.lower().startswith(_HTTP)
            href = expected.href if link else ""
        nav = _LinkNav(check) if href else None
        deadline = time.monotonic() + BROWSER_DOWNLOAD_TIMEOUT_S
        progress = _Progress(nav)
        cdp = page.context.new_cdp_session(page)
        try:
            cdp.on("Page.downloadWillBegin", progress.begin)
            cdp.on("Page.downloadProgress", progress.update)
            cdp.send("Page.enable")
            match = (lambda d: d.url == nav.url) if nav else None
            with self.guard.expect_download(match) as slot:
                start = page.url
                if nav:
                    self._open_link(page, cdp, nav, href)
                else:
                    self._click(handle)
                self._await_start(page, slot, deadline, None if nav else start)
                if not slot:
                    raise ToolError(
                        "not_found", "the element did not start a download", retryable=False
                    )
                download = slot[0]
                # The slot stays open until the end, so every other download is counted.
                try:
                    self._watch(page, download, progress, deadline)
                    if not nav:
                        page.wait_for_timeout(_LATE_MS)  # a second download may be a moment behind
                    if self.guard.extra and not nav:
                        raise ToolError(
                            "transient",
                            "more than one download started; nothing was stored",
                            retryable=False,
                        )
                    name = str(download.suggested_filename)
                    if nav is not None and nav.pdf and not nav.named:
                        name = pdf_name(name)
                    stored = op.save(Path(download.path()), name)
                except ToolError:
                    raise
                except Exception:
                    raise ToolError("transient", "the download failed", retryable=False) from None
                finally:
                    with contextlib.suppress(Exception):
                        download.delete()
        finally:
            with contextlib.suppress(Exception):
                cdp.detach()
        return Effect(stored=stored, dialogs=self.guard.drain())

    @staticmethod
    def _open_link(page: Any, cdp: Any, nav: _LinkNav, href: str) -> None:
        """Navigate to the href with the document response made an attachment, then undo it."""
        href = nav.check(href)
        nav.href = href.split("#", 1)[0]
        before = page.url
        main = cdp.send("Page.getFrameTree")["frameTree"]["frame"]["id"]
        cdp.on("Fetch.requestPaused", lambda event: nav.paused(cdp, event, main))
        patterns = [{"urlPattern": "*", "resourceType": "Document", "requestStage": "Response"}]
        cdp.send("Fetch.enable", {"patterns": patterns})
        try:
            page.goto(href, timeout=_LINK_TIMEOUT_MS, wait_until="commit")
        except Exception as exc:
            if "Download is starting" in str(exc):
                return
            with contextlib.suppress(Exception):
                page.wait_for_timeout(300)
            if page.url != before:  # a refused redirect shows the browser's error page: go back
                with contextlib.suppress(Exception):
                    page.goto(before, timeout=_LINK_TIMEOUT_MS, wait_until="domcontentloaded")
            raise ToolError("transient", nav.error or _LINK_FAILED, retryable=False) from None
        finally:
            with contextlib.suppress(Exception):
                cdp.send("Fetch.disable")
        raise ToolError("not_found", nav.error or _NO_DOWNLOAD, retryable=False)

    @staticmethod
    def _await_start(page: Any, slot: list[Any], deadline: float, start: str | None) -> None:
        began = time.monotonic()
        while not slot and time.monotonic() < deadline:
            page.wait_for_timeout(_SLICE_MS)
            if time.monotonic() - began > BROWSER_SETTLE_S and (start is None or page.url != start):
                break

    @staticmethod
    def _watch(page: Any, download: Any, progress: _Progress, deadline: float) -> None:
        while progress.state != "completed":
            reason = ""
            if progress.state == "canceled":
                reason = "the download was cancelled"
            elif progress.received > MAX_DOWNLOAD_BYTES:
                reason = "the download is larger than the allowed size"
            elif time.monotonic() >= deadline:
                reason = "the download took too long"
            if reason:
                with contextlib.suppress(Exception):
                    download.cancel()
                raise ToolError("transient", reason, retryable=False)
            page.wait_for_timeout(_SLICE_MS)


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

    def __init__(
        self,
        url: str,
        html: str,
        values: Mapping[tuple[str, int], str],
        checks: Mapping[tuple[str, int], bool] | None = None,
    ) -> None:
        builder = _Builder()
        builder.feed(html)
        builder.close()
        self.url, self.nodes, self._values = url, builder.nodes, values
        self._checks = checks if checks is not None else {}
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

    def is_check(self, n: _MNode) -> bool:
        return n.tag == "input" and self.control_type(n) in ("checkbox", "radio")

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
            "ownaction": "",
            "ownmethod": a.get("formmethod", "") if tag in ("button", "input") else "",
            "owntarget": a.get("formtarget", "") if tag in ("button", "input") else "",
            "inline": any(key.lower().startswith("on") for key in a),
            "visible": not n.hidden,
            "connected": True,
            "editable": editable,
            "checked": self._checks.get((self.url, n.index), "checked" in a),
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
        if tag in ("button", "input") and "formaction" in a:
            row["ownaction"] = urljoin(self.url, a["formaction"].strip() or self.url)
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
    checks: dict[tuple[str, int], bool] = field(default_factory=dict)  # checkbox and radio state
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
        return MockDocument(page.url, html, self.values, self.checks)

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
        if op.kind == "download_url":
            return self._download_url(page, op)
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
        if op.kind == "check":
            return Effect()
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
            if doc.is_check(node):
                self._set_checked(doc, node, target.value == "on")
            elif node.tag == "select":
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

    def _set_checked(self, doc: MockDocument, node: _MNode, want: bool) -> None:
        """Set a checkbox or radio; checking a radio unchecks the others of its group."""
        if want and doc.control_type(node) == "radio" and node.attrs.get("name"):
            for other in doc.nodes:
                if (
                    other is not node
                    and doc.is_check(other)
                    and doc.control_type(other) == "radio"
                    and other.attrs.get("name") == node.attrs["name"]
                    and doc.form_of(other) is doc.form_of(node)
                ):
                    self.checks[(doc.url, other.index)] = False
        self.checks[(doc.url, node.index)] = want

    def _click(self, doc: MockDocument, node: _MNode, check: UrlCheck, dialogs: Any) -> Effect:
        if doc.is_check(node):
            now = bool(doc.describe(node)["checked"])
            self._set_checked(doc, node, True if doc.control_type(node) == "radio" else not now)
            return Effect(page=self._page(), dialogs=dialogs)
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
                if doc.is_check(n):
                    if not row["checked"]:
                        continue
                    value = n.attrs.get("value", "on")
                elif n.tag == "select" and row["options"]:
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

    def _download_url(self, page: Page, op: Operation) -> Effect:
        assert op.save is not None
        if op.page_url and page.url != op.page_url:
            raise page_changed()
        if op.url not in self.downloads:
            raise ToolError("not_found", "the link did not start a download", retryable=False)
        name, data = self.downloads[op.url]
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp) / "download.tmp"
            temp.write_bytes(data)
            return Effect(stored=op.save(temp, name))

    def start_page_download(self) -> None:
        """A page starts a download by itself: it is cancelled and nothing is stored."""
        self.cancelled_downloads += 1
