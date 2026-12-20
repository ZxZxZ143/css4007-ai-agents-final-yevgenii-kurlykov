"""Interactive browser tools: elements, click, type, select, fill_form, scroll, download.

Page content is attacker-influenced, so nothing here trusts it. The risk of an action comes from
`browser_policy` (default approval) and is computed from the element snapshot the model saw; the
approval text is built from the same snapshot by code. Before acting, the layer re-reads the very
same DOM nodes and refuses to act if anything the policy looked at has changed; for a form it reads
again after filling and after hovering, right before the click or Enter, and a mismatch sends
nothing (`browser_dom.LiveDriver`). A READ link is followed as a navigation to the checked href,
not clicked, so the page's click handlers do not run. Refs are unique per snapshot ("s3e12") and
die with any navigation.

`note_outcome` is the egress hook: after each observed tool outcome it tells the run's `WebTaint`
which pages, links and private data the model has seen, before the next action is built.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from deskpilot.adapters.base import (
    Lang,
    ToolContext,
    ToolError,
    ToolOutcome,
    ToolSpec,
    VerifyResult,
    tr,
)
from deskpilot.adapters.browser import (
    LISTING_CHARS,
    TOOL_LINKS,
    BrowserTools,
    compact,
    host_of,
    link_line,
    listing_note,
    literal,
    matches,
    page_label,
)
from deskpilot.adapters.browser_dom import (
    CHANGED,
    CHANGED_FILLED,
    STALE,
    Effect,
    Element,
    Operation,
    Snapshot,
    Target,
    dialog_notes,
    pick_option,
)
from deskpilot.adapters.browser_policy import (
    Verdict,
    WebTaint,
    classify_click,
    classify_link,
    classify_select,
    classify_type,
    classify_url,
    is_same_document,
)
from deskpilot.adapters.downloads import download_dir, store
from deskpilot.adapters.registry import ToolRegistry
from deskpilot.limits import (
    BROWSER_EXCERPT_CHARS,
    BROWSER_FORM_MAX_FIELDS,
    BROWSER_HREF_CHARS,
    BROWSER_LABEL_CHARS,
    BROWSER_MAX_ACTIONS,
    BROWSER_TYPE_MAX_CHARS,
)
from deskpilot.policy.types import RiskClass

TOOL_ELEMENTS: Final = "browser.elements"
TOOL_CLICK: Final = "browser.click"
TOOL_TYPE: Final = "browser.type"
TOOL_SELECT: Final = "browser.select"
TOOL_FILL_FORM: Final = "browser.fill_form"
TOOL_SCROLL: Final = "browser.scroll"
TOOL_DOWNLOAD: Final = "browser.download"

_REF: Final = re.compile(r"s([0-9]+)e([0-9]+)")
_ORDER: Final = {
    RiskClass.READ: 0,
    RiskClass.MODIFY: 1,
    RiskClass.DANGEROUS: 2,
    RiskClass.FORBIDDEN: 3,
}
_NOT_TEXT_KINDS: Final = frozenset(
    {"link", "button", "select", "checkbox", "radio", "tab", "summary", "menuitem"}
)
_SUMMARY_MAX: Final = 500
_KIND_RU: Final = {
    "link": "ссылку",
    "button": "кнопку",
    "checkbox": "флажок",
    "radio": "переключатель",
    "select": "список",
    "tab": "вкладку",
    "menuitem": "пункт меню",
    "summary": "раскрывающийся блок",
}
_KIND_RU_NOM: Final = {"checkbox": "флажок", "radio": "переключатель"}
_LABEL_IN_SUMMARY: Final = 60


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RefArgs(_Args):
    ref: str = Field(pattern=r"^s[0-9]+e[0-9]+$", max_length=24)


class TypeArgs(RefArgs):
    text: str = Field(max_length=BROWSER_TYPE_MAX_CHARS)
    submit: bool = False


class SelectArgs(RefArgs):
    option: str = Field(min_length=1, max_length=200)


class FormField(RefArgs):
    value: str = Field(max_length=BROWSER_TYPE_MAX_CHARS)


class FillFormArgs(_Args):
    fields: Sequence[FormField] = Field(min_length=1, max_length=BROWSER_FORM_MAX_FIELDS)
    submit_ref: str | None = Field(default=None, pattern=r"^s[0-9]+e[0-9]+$", max_length=24)


class ScrollArgs(_Args):
    direction: Literal["up", "down", "top", "bottom"]


class ElementsArgs(_Args):
    query: str = Field(default="", max_length=100)
    offset: int = Field(default=0, ge=0, lt=1000)


class DownloadArgs(_Args):
    """A link or button by ref, an address by url, or neither: the document open in the tab."""

    ref: str | None = Field(default=None, pattern=r"^s[0-9]+e[0-9]+$", max_length=24)
    url: str | None = Field(default=None, min_length=1, max_length=500)

    @model_validator(mode="after")
    def _one_target(self) -> DownloadArgs:
        if self.ref is not None and self.url is not None:
            raise ValueError("give a ref or a url, not both")
        return self


class ElementItem(BaseModel):
    ref: str
    kind: str
    label: str = ""
    value: str = ""
    state: str = ""
    href: str = ""


class ElementsResult(BaseModel):
    url: str
    elements: list[ElementItem]
    truncated: bool = False
    total: int = 0
    offset: int = 0
    note: str = ""  # trusted text made by code: how much is shown and how to see more


class ActionResult(BaseModel):
    url: str
    title: str = ""
    text: str = ""
    new_tab: bool = False
    navigated: bool = False
    notes: list[str] = []
    detail: str = ""
    truncated: bool = False


class ScrollResult(BaseModel):
    detail: str


class DownloadResult(BaseModel):
    name: str
    path: str
    size: int
    renamed: bool = False
    sha256: str | None = None


def element_line(
    ref: str, kind: str, label: str, value: str, state: str, href: str, **_: Any
) -> str:
    """The compact line of an element as the model reads it; page text cannot forge a line."""
    parts = [ref, compact(kind, 20)]
    if label:
        parts.append(f'"{compact(label, 60)}"')
    if value:
        parts.append(f'value="{compact(value, 40)}"')
    if href:
        parts.append(compact(href, 100))
    if state:
        parts.append(f"[{compact(state, 40)}]")
    return " ".join(parts)


def _page_line(url: str) -> str:
    return f"page {compact(url, 150)}"


def compact_listing(tool: str, data: Mapping[str, Any]) -> tuple[str, str] | None:
    """(trusted note, untrusted body) of a browser.elements or browser.links result, or None."""
    try:
        if tool == TOOL_ELEMENTS:
            lines = [element_line(**e) for e in data["elements"]]
        elif tool == TOOL_LINKS:
            lines = [link_line(x["index"], x["text"], x["href"]) for x in data["links"]]
        else:
            return None
        return str(data["note"]), "\n".join([_page_line(str(data["url"])), *lines])
    except (KeyError, TypeError):
        return None


def _folder_label(folder: Path, limit: int = 150) -> str:
    """The folder for an approval: a long path is cut at the head, so the end stays readable."""
    text = page_label(str(folder), 10_000).replace("\u00ab", "'").replace("\u00bb", "'")
    return text if len(text) <= limit else "\u2026" + text[-(limit - 1) :]


def _worst(verdicts: list[Verdict]) -> Verdict:
    return max(verdicts, key=lambda v: _ORDER[v.risk])


class InteractiveTools:
    """The interactive tools of one run, bound to the browser tools' state and layer."""

    def __init__(self, tools: BrowserTools) -> None:
        self._b = tools
        self._actions = 0

    # -- refs and risk -----------------------------------------------------------------------

    def _lookup(self, ref: str) -> Element:
        snap: Snapshot | None = self._b.snapshot
        match = _REF.fullmatch(ref)
        if snap is None or match is None or int(match[1]) != snap.number:
            raise ToolError("not_found", STALE)
        if int(match[2]) >= len(snap.elements):
            raise ToolError("not_found", STALE)
        return snap.elements[int(match[2])]

    def _link_verdict(self, el: Element) -> Verdict:
        info = el.info
        texts = [t for t in dict.fromkeys((info.text, el.label)) if t] or [None]
        return _worst([classify_link(t, info.href, info.page_url, self._b.taint) for t in texts])

    def _click_verdict(self, el: Element) -> Verdict:
        if el.kind == "link" and not self._same_document(el):
            return self._link_verdict(el)
        return classify_click(el.info)

    @staticmethod
    def _same_document(el: Element) -> bool:
        """An empty, "#" or same-page href is a control, not a link (approval by default)."""
        return not el.info.href or is_same_document(el.info.href, el.info.page_url)

    def _text_element(self, ref: str) -> Element:
        el = self._lookup(ref)
        if el.kind in _NOT_TEXT_KINDS:
            raise ToolError("invalid_args", "that element does not accept text")
        return el

    def _select_element(self, ref: str, option: str) -> Element:
        el = self._lookup(ref)
        if el.kind != "select":
            raise ToolError("invalid_args", "that element is not a drop-down list")
        if pick_option([[v, label, False] for v, label in el.options], option) is None:
            raise ToolError("invalid_args", "no such option in the list")
        return el

    def click_risk(self, args: RefArgs) -> RiskClass:
        return self._click_verdict(self._lookup(args.ref)).risk

    def type_risk(self, args: TypeArgs) -> RiskClass:
        el = self._text_element(args.ref)
        return classify_type(el.info, args.text, args.submit, self._b.taint).risk

    def select_risk(self, args: SelectArgs) -> RiskClass:
        return classify_select(self._select_element(args.ref, args.option).info).risk

    @staticmethod
    def _check_verdict(el: Element, value: str) -> Verdict:
        """A native checkbox or radio in a form: its value is on/off, the verdict a click's."""
        allowed = ("on", "off") if el.kind == "checkbox" else ("on",)
        if value not in allowed:
            raise ToolError(
                "invalid_args", f"a {el.kind} takes only {' or '.join(repr(v) for v in allowed)}"
            )
        if el.info.disabled:
            raise ToolError("invalid_args", f"that {el.kind} is disabled")
        return classify_click(el.info)

    @staticmethod
    def _radio_group(el: Element) -> tuple[str, bool, str] | None:
        info = el.info
        return (info.name_attr, info.in_form, info.form_action) if info.name_attr else None

    def _fill_verdicts(self, args: FillFormArgs) -> list[Verdict]:
        refs = [f.ref for f in args.fields] + ([args.submit_ref] if args.submit_ref else [])
        if len(set(refs)) != len(refs):
            raise ToolError("invalid_args", "each element may appear only once")
        verdicts = []
        groups: set[tuple[str, bool, str]] = set()
        for field in args.fields:
            el = self._lookup(field.ref)
            if el.kind in ("checkbox", "radio") and el.info.tag == "input":
                group = self._radio_group(el) if el.kind == "radio" else None
                if group is not None and group in groups:
                    raise ToolError("invalid_args", "two radio buttons of one group in one form")
                groups.update({group} if group else ())
                verdicts.append(self._check_verdict(el, field.value))
            elif el.kind == "select":
                verdicts.append(classify_select(self._select_element(field.ref, field.value).info))
            else:
                self._text_element(field.ref)
                verdicts.append(classify_type(el.info, field.value, False, self._b.taint))
        if args.submit_ref:
            submit = self._lookup(args.submit_ref)
            if submit.kind != "button":
                raise ToolError("invalid_args", "submit_ref must be a button")
            verdicts.append(classify_click(submit.info))
        return verdicts

    def fill_risk(self, args: FillFormArgs) -> RiskClass:
        worst = _worst(self._fill_verdicts(args)).risk
        return worst if _ORDER[worst] > _ORDER[RiskClass.DANGEROUS] else RiskClass.DANGEROUS

    def _address(self, args: DownloadArgs) -> tuple[str, str]:
        """(the address to fetch, the page it must still be on); no url means the open document."""
        if args.url is not None:
            return args.url, ""
        current = self._b.current_url
        if not current:
            raise ToolError("not_found", "no page is open; call browser.navigate first")
        return current, current

    def _download_verdict(self, args: DownloadArgs) -> Verdict:
        if args.ref is not None:
            return self._click_verdict(self._lookup(args.ref))
        return classify_url(self._address(args)[0], self._b.taint)

    def download_risk(self, args: DownloadArgs) -> RiskClass:
        verdict = self._download_verdict(args)
        return RiskClass.FORBIDDEN if verdict.risk is RiskClass.FORBIDDEN else RiskClass.DANGEROUS

    # -- approval text -----------------------------------------------------------------------

    @staticmethod
    def _label(el: Element, lang: Lang) -> str:
        shown = page_label(el.label or el.info.text or el.info.placeholder, _LABEL_IN_SUMMARY)
        shown = shown.replace("\u00ab", "'").replace("\u00bb", "'")
        return tr(lang, "label on the page: ", "подпись на странице: ") + f"\u00ab{shown}\u00bb"

    @staticmethod
    def _full_label(el: Element) -> str:
        """The whole label of a control (consent wording must not be cut): too long is refused."""
        text = el.info.label or el.label or el.info.text or el.info.placeholder
        plain = page_label(text, 10_000).replace("\u00ab", "'").replace("\u00bb", "'")
        return f"\u00ab{plain}\u00bb"

    @staticmethod
    def _where(el: Element, lang: Lang) -> str:
        """Where the action sends the user, when that is another site or window than the page."""
        info = el.info
        page = host_of(info.page_url)
        parts = []
        if info.href and host_of(info.href) != page:
            parts.append(
                tr(
                    lang,
                    f"Link goes to {host_of(info.href)}.",
                    f"Ссылка ведёт на {host_of(info.href)}.",
                )
            )
        if info.in_form or info.formaction:
            actions = (info.formaction, info.default_button_formaction, info.form_action)
            hosts = list(dict.fromkeys(host_of(a) for a in actions if a))
            method = (
                info.formmethod or info.default_button_formmethod or info.form_method or "get"
            ).upper()
            for host in hosts:
                if host != page:
                    parts.append(
                        tr(
                            lang,
                            f"Form goes to {host} ({method}).",
                            f"Форма отправляется на {host} ({method}).",
                        )
                    )
        if info.formtarget.strip().lower() not in ("", "_self"):
            parts.append(
                tr(
                    lang,
                    "The result opens in another window or frame.",
                    "Результат откроется в другом окне или фрейме.",
                )
            )
        return " ".join(parts)

    @staticmethod
    def _fit(text: str) -> str:
        if len(text) > _SUMMARY_MAX:
            raise ToolError("invalid_args", "too long to show in the approval; use shorter input")
        return text

    def click_summary(self, args: RefArgs, lang: Lang = "en") -> str:
        el = self._lookup(args.ref)
        host = host_of(el.info.page_url)
        what = tr(lang, el.kind, _KIND_RU.get(el.kind, f"элемент «{el.kind}»"))
        head = tr(lang, f"Click {what} on {host}", f"Нажать {what} на {host}")
        if self._click_verdict(el).risk is not RiskClass.DANGEROUS:
            return head
        return self._fit(f"{head}. {self._label(el, lang)}. {self._where(el, lang)}".strip())

    def type_summary(self, args: TypeArgs, lang: Lang = "en") -> str:
        el = self._text_element(args.ref)
        host = host_of(el.info.page_url)
        head = tr(lang, f"Type into {el.kind} on {host}", f"Ввести текст в поле на {host}")
        if self.type_risk(args) is not RiskClass.DANGEROUS:
            return head
        enter = tr(lang, " Then press Enter.", " Затем нажать Enter.") if args.submit else ""
        text = (
            f"{head}. {self._label(el, lang)}. "
            + tr(lang, "Exact text: ", "Точный текст: ")
            + f"{literal(args.text)}.{enter} {self._where(el, lang)}"
        )
        return self._fit(text.strip())

    def select_summary(self, args: SelectArgs, lang: Lang = "en") -> str:
        el = self._select_element(args.ref, args.option)
        host = host_of(el.info.page_url)
        if classify_select(el.info).risk is not RiskClass.DANGEROUS:
            return tr(lang, f"Select an option on {host}", f"Выбрать пункт списка на {host}")
        head = tr(
            lang,
            f"Select {literal(args.option)} in a list on {host}",
            f"Выбрать {literal(args.option)} в списке на {host}",
        )
        return self._fit(f"{head}. {self._label(el, lang)}. {self._where(el, lang)}".strip())

    def fill_summary(self, args: FillFormArgs, lang: Lang = "en") -> str:
        risk = _worst(self._fill_verdicts(args)).risk
        first = self._lookup(args.fields[0].ref)
        host = host_of(first.info.page_url)
        if risk is RiskClass.FORBIDDEN:
            return tr(lang, f"Fill a form on {host}", f"Заполнить форму на {host}")
        parts = []
        for field in args.fields:
            el = self._lookup(field.ref)
            if el.kind in ("checkbox", "radio") and el.info.tag == "input":
                kind = tr(lang, el.kind, _KIND_RU_NOM.get(el.kind, el.kind))
                parts.append(f"{kind} {self._full_label(el)} = {field.value}")
            else:
                parts.append(f"{self._label(el, lang)} = {literal(field.value)}")
        tail = ""
        if args.submit_ref:
            submit = self._lookup(args.submit_ref)
            then = tr(lang, "Then click: ", "Затем нажать: ")
            tail = f" {then}{self._label(submit, lang)}. {self._where(submit, lang)}"
        elif first.info.in_form:
            tail = f" {self._where(first, lang)}"
        head = tr(lang, f"Fill a form on {host}: ", f"Заполнить форму на {host}: ")
        return self._fit(f"{head}{'; '.join(parts)}.{tail}".strip())

    def _saved_into(self, lang: Lang) -> str:
        folder = _folder_label(download_dir(self._b.settings))
        return tr(
            lang,
            f"It is saved into the folder \u00ab{folder}\u00bb.",
            f"Файл сохраняется в папку \u00ab{folder}\u00bb.",
        )

    def download_summary(self, args: DownloadArgs, lang: Lang = "en") -> str:
        if args.ref is None:
            return self._download_url_summary(args, lang)
        el = self._lookup(args.ref)
        host = host_of(el.info.page_url)
        if self.download_risk(args) is RiskClass.FORBIDDEN:
            return tr(lang, f"Download from {host}", f"Скачать с {host}")
        head = tr(lang, f"Download a file from {host}", f"Скачать файл с {host}")
        where = self._where(el, lang)
        text = f"{head}. {self._label(el, lang)}. {where} {self._saved_into(lang)}"
        return self._fit(text.replace("  ", " "))

    def _download_url_summary(self, args: DownloadArgs, lang: Lang) -> str:
        url, _ = self._address(args)
        host = host_of(url)
        verdict = self._download_verdict(args)
        if verdict.risk is RiskClass.FORBIDDEN:
            return tr(lang, f"Download from {host}", f"Скачать с {host}")
        if args.url is None:
            what = tr(lang, "the document open in the current tab", "документ из текущей вкладки")
        else:
            what = tr(lang, "a file", "файл")
        exact = f": {literal(url)}" if verdict.risk is RiskClass.DANGEROUS else ""
        head = tr(lang, f"Download {what} from {host}", f"Скачать {what} с {host}")
        return self._fit(f"{head}{exact}. {self._saved_into(lang)}")

    # -- tools -------------------------------------------------------------------------------

    def _interactive(self, ctx: ToolContext) -> Any:
        layer = self._b.layer(ctx)
        if not (hasattr(layer, "elements") and hasattr(layer, "act")):
            raise ToolError("unsupported", "this browser layer cannot work with page elements")
        return layer

    def elements(self, args: ElementsArgs, ctx: ToolContext) -> ElementsResult:
        """One page of the listing: the elements matching the query that fit, from the offset.

        Refs are those of the whole snapshot, so they stay valid for any query or offset.
        """
        layer = self._interactive(ctx)
        snap: Snapshot = layer.elements(self._b.url_check(ctx))
        self._b.snapshot = snap
        self._b.current_url = snap.url
        matched = [e for e in snap.elements if matches(args.query, e.label, e.href, e.kind)]
        items: list[ElementItem] = []
        used = len(_page_line(snap.url)) + 1
        for el in matched[args.offset :]:
            item = self._item(el)
            used += len(element_line(**item.model_dump())) + 1
            if used > LISTING_CHARS:
                break
            items.append(item)
        note = listing_note(
            "elements", len(items), len(matched), len(snap.elements), args.offset, args.query
        )
        if snap.more:
            note += " The page has more elements than one listing can hold; use query or scroll."
        return ElementsResult(
            url=snap.url,
            elements=items,
            truncated=args.offset + len(items) < len(matched) or snap.more,
            total=len(snap.elements),
            offset=args.offset,
            note=note,
        )

    @staticmethod
    def _item(el: Element) -> ElementItem:
        secret = classify_type(el.info, "", False, None).risk is RiskClass.FORBIDDEN
        href = el.href if len(el.href) <= BROWSER_HREF_CHARS else ""  # a cut URL is never listed
        return ElementItem(
            ref=el.ref,
            kind=el.kind,
            label=page_label(el.label, BROWSER_LABEL_CHARS),
            value="" if secret else page_label(el.value, BROWSER_LABEL_CHARS),
            state=el.state,
            href=href,
        )

    def _snapshot(self) -> Snapshot:
        snap: Snapshot | None = self._b.snapshot
        if snap is None:
            raise ToolError("not_found", STALE)
        return snap

    def _perform(self, ctx: ToolContext, op: Operation, requested: str = "") -> Effect:
        if self._actions >= BROWSER_MAX_ACTIONS:
            raise ToolError("permission", "interactive action limit for this run reached")
        self._actions += 1
        layer = self._interactive(ctx)
        try:
            effect: Effect = layer.act(op, self._b.url_check(ctx))
        except ToolError as exc:
            if exc.message in (CHANGED, CHANGED_FILLED, STALE):
                self._b.snapshot = None
            if exc.retryable:  # the action may already have run: never repeat it blindly
                raise ToolError(exc.kind, exc.message, retryable=False) from None
            raise
        page = effect.page
        if page is not None and (effect.navigated or effect.new_tab):
            self._b.arrived(requested or page.url, page)
        return effect

    def _result(self, effect: Effect, url: str, detail: str = "") -> ActionResult:
        page = effect.page
        notes = list(dialog_notes(effect.dialogs))
        if page is None:
            return ActionResult(url=url, notes=notes, detail=effect.detail or detail)
        excerpt = page.text[:BROWSER_EXCERPT_CHARS]
        return ActionResult(
            url=page.url,
            title=page.title,
            text=excerpt,
            new_tab=effect.new_tab,
            navigated=effect.navigated,
            notes=notes,
            detail=effect.detail or detail,
            truncated=len(page.text) > len(excerpt),
        )

    def click(self, args: RefArgs, ctx: ToolContext) -> ActionResult:
        el = self._lookup(args.ref)
        snap = self._snapshot()
        target = (Target(el.ref, el.info),)
        if self._plain_link(el):
            return self._visit(ctx, el, snap, target)
        effect = self._perform(ctx, Operation("click", snap.number, target))
        return self._result(effect, snap.url)

    def _plain_link(self, el: Element) -> bool:
        return (
            el.kind == "link"
            and not self._same_document(el)
            and self._click_verdict(el).risk is RiskClass.READ
        )

    def _visit(
        self, ctx: ToolContext, el: Element, snap: Snapshot, target: tuple[Target, ...]
    ) -> ActionResult:
        """A READ link is a navigation to the verified href, never a click: no page handler runs."""
        self._perform(ctx, Operation("check", snap.number, target))
        layer, check = self._interactive(ctx), self._b.url_check(ctx)
        self._b.count_navigation()
        blank = el.info.target.strip().lower() == "_blank"
        try:
            page = layer.new_tab(el.href, check)[1] if blank else layer.goto(el.href, check)
        except ToolError as exc:
            if not (blank and exc.kind == "unsupported"):
                raise
            blank, page = False, layer.goto(el.href, check)  # no tabs in this layer: same tab
        self._b.arrived(el.href, page)
        return self._result(Effect(page, blank, True), snap.url)

    def type(self, args: TypeArgs, ctx: ToolContext) -> ActionResult:
        el = self._text_element(args.ref)
        snap = self._snapshot()
        op = Operation(
            "type", snap.number, (Target(el.ref, el.info, args.text),), press_enter=args.submit
        )
        effect = self._perform(ctx, op)
        return self._result(effect, snap.url, f"typed {len(args.text)} characters; value verified")

    def select(self, args: SelectArgs, ctx: ToolContext) -> ActionResult:
        el = self._select_element(args.ref, args.option)
        snap = self._snapshot()
        op = Operation("select", snap.number, (Target(el.ref, el.info, args.option),))
        effect = self._perform(ctx, op)
        return self._result(effect, snap.url, "option selected; value verified")

    def fill_form(self, args: FillFormArgs, ctx: ToolContext) -> ActionResult:
        self._fill_verdicts(args)
        snap = self._snapshot()
        targets = tuple(Target(f.ref, self._lookup(f.ref).info, f.value) for f in args.fields)
        submit = None
        if args.submit_ref:
            submit = Target(args.submit_ref, self._lookup(args.submit_ref).info)
        op = Operation("fill", snap.number, targets, submit=submit)
        effect = self._perform(ctx, op)
        return self._result(effect, snap.url)

    def scroll(self, args: ScrollArgs, ctx: ToolContext) -> ScrollResult:
        effect = self._perform(ctx, Operation("scroll", direction=args.direction))
        return ScrollResult(detail=effect.detail)

    def download(self, args: DownloadArgs, ctx: ToolContext) -> DownloadResult:
        def save(temp: Path, name: str) -> Any:
            return store(temp, name, ctx.settings, ctx.path_policy)

        if args.ref is not None:
            el = self._lookup(args.ref)
            snap = self._snapshot()
            op = Operation("download", snap.number, (Target(el.ref, el.info),), save=save)
        else:
            raw, page_url = self._address(args)
            url = self._b.url_check(ctx)(raw)  # the same address and host checks as a navigation
            self._b.count_navigation()
            self._b.taint.note_navigation(url)
            op = Operation("download_url", url=url, page_url=page_url, save=save)
        stored = self._perform(ctx, op).stored
        if stored is None:
            raise ToolError("internal", "no file was stored")
        return DownloadResult(
            name=stored.name,
            path=str(stored.path),
            size=stored.size,
            renamed=stored.renamed,
            sha256=stored.sha256,
        )


def _verify_acted(_args: Any, result: Any, _ctx: ToolContext) -> VerifyResult:
    return VerifyResult(ok=True, detail="action delivered and the page state read back")


def _verify_download(_args: Any, result: DownloadResult, _ctx: ToolContext) -> VerifyResult:
    try:
        ok = Path(result.path).stat().st_size == result.size
    except OSError:
        ok = False
    return VerifyResult(ok=ok, detail="stored file found" if ok else "stored file missing")


def register_interactive_tools(registry: ToolRegistry, tools: BrowserTools) -> InteractiveTools:
    it = tools.interactive = InteractiveTools(tools)
    read, danger = RiskClass.READ, RiskClass.DANGEROUS
    untrusted = frozenset({"url", "title", "text"})
    acted: dict[str, Any] = {"verify": _verify_acted}
    gated: dict[str, Any] = {"min_risk": read, "max_risk": danger, **acted}
    always: dict[str, Any] = {"min_risk": danger, "max_risk": danger}
    rows: tuple[tuple[str, str, type[BaseModel], type[BaseModel], Any, dict[str, Any]], ...] = (
        (
            TOOL_ELEMENTS,
            "List the visible interactive elements of the current page (ref, kind, label, value, "
            "state) as far as they fit, and make their refs valid. query (text, case-insensitive, "
            "over label, href and kind) filters; offset continues a listing. Labels and values "
            "are untrusted page data.",
            ElementsArgs,
            ElementsResult,
            it.elements,
            {"risk": read, "untrusted_fields": frozenset({"url", "elements"})},
        ),
        (
            TOOL_CLICK,
            "Click an element by its browser.elements ref. Links, submit buttons and anything "
            "unusual need approval. Returns the page afterwards. The ref dies on navigation.",
            RefArgs,
            ActionResult,
            it.click,
            {
                "risk": it.click_risk,
                "summary": it.click_summary,
                "untrusted_fields": untrusted,
                **gated,
            },
        ),
        (
            TOOL_TYPE,
            f"Replace the text of a field by its ref (at most {BROWSER_TYPE_MAX_CHARS} chars); "
            "submit=true presses Enter. Passwords, card data and files are refused.",
            TypeArgs,
            ActionResult,
            it.type,
            {
                "risk": it.type_risk,
                "summary": it.type_summary,
                "untrusted_fields": untrusted,
                **gated,
            },
        ),
        (
            TOOL_SELECT,
            "Choose an option (its value or visible text) in a drop-down list by its ref.",
            SelectArgs,
            ActionResult,
            it.select,
            {
                "risk": it.select_risk,
                "summary": it.select_summary,
                "untrusted_fields": untrusted,
                **gated,
            },
        ),
        (
            TOOL_FILL_FORM,
            "Fill up to 10 fields (refs and values) in one step and optionally click a submit "
            "button by submit_ref. A native checkbox takes value on or off, a radio button on "
            "(one radio per group). Always needs approval; all fields are shown in it.",
            FillFormArgs,
            ActionResult,
            it.fill_form,
            {
                "risk": it.fill_risk,
                "summary": it.fill_summary,
                "untrusted_fields": untrusted,
                **acted,
                **always,
            },
        ),
        (
            TOOL_SCROLL,
            "Scroll the current page up, down, to the top or to the bottom.",
            ScrollArgs,
            ScrollResult,
            it.scroll,
            {"risk": read},
        ),
        (
            TOOL_DOWNLOAD,
            "Download a file into the Downloads folder: the link or button with this ref, or the "
            "http(s) url, or with no argument the document (a PDF) open in the current tab. "
            "Always needs approval; web pages, executable and script types are refused.",
            DownloadArgs,
            DownloadResult,
            it.download,
            {
                "risk": it.download_risk,
                "summary": it.download_summary,
                "untrusted_fields": frozenset({"name"}),
                "verify": _verify_download,
                **always,
            },
        ),
    )
    for name, description, args_model, result_model, run, extra in rows:
        registry.register(
            ToolSpec(
                name=name,
                description=description,
                args_model=args_model,
                result_model=result_model,
                execute=run,
                mock=run,
                **extra,
            )
        )
    return it


# ---- egress: what the model has seen ------------------------------------------------------

_PAGE_TOOLS: Final = frozenset(
    {
        "browser.navigate",
        "browser.read_text",
        "browser.links",
        "browser.follow",
        "browser.back",
        "browser.tabs",
        "browser.new_tab",
        "browser.select_tab",
        "browser.close_tab",
        TOOL_ELEMENTS,
        TOOL_CLICK,
        TOOL_TYPE,
        TOOL_SELECT,
        TOOL_FILL_FORM,
    }
)
# Tools that show nothing from the machine. Every other tool counts as private data.
_PUBLIC_TOOLS: Final = frozenset(
    {
        "app.open",
        "app.focus",
        "app.close",
        "device.volume",
        "device.brightness",
        "device.media",
        "device.lock",
        "device.sleep",
        "device.shutdown",
        "device.cancel_shutdown",
        "device.power_plan",
        "device.radio_on",
        "device.radio_off",
    }
)
_GOAL_URL: Final = re.compile(
    r"(?i)(?<![\w@./-])(?:https?://[^\s<>\"'`]+|(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}"
    r"(?::\d{1,5})?(?:/[^\s<>\"'`]*)?)"
)
_TRAILING: Final = ".,;:!?)]}»’'\""


def goal_urls(goal: str) -> list[str]:
    """URLs the user wrote in the goal; bare domains ("github.com/x") become https URLs."""
    urls = []
    for match in _GOAL_URL.finditer(goal):
        url = match.group().rstrip(_TRAILING)
        urls.append(url if url.lower().startswith(("http://", "https://")) else f"https://{url}")
    return urls


def _strings(items: Any, key: str) -> list[str]:
    if not isinstance(items, list):
        return []
    return [i[key] for i in items if isinstance(i, dict) and isinstance(i.get(key), str)]


def note_outcome(taint: WebTaint, tool: str, outcome: ToolOutcome) -> None:
    """Tell the egress state what this outcome showed the model. Called before the next action.

    web.search results are trusted URLs. Pages whose title, text, links or elements were shown
    (also the tab list) are noted as read. Any other tool, listed or not, counts as private data
    unless it is known to show nothing from the machine; untrusted content always counts.
    """
    try:
        data = outcome.data if outcome.ok else {}
        if tool == "web.search":
            taint.note_trusted_urls(_strings(data.get("results"), "url"))
        elif tool.startswith("browser."):
            if tool not in _PAGE_TOOLS:
                return
            urls = [data["url"]] if isinstance(data.get("url"), str) else []
            for url in [*urls, *_strings(data.get("tabs"), "url")]:
                taint.note_page(url)
            if urls and tool == "browser.links":
                taint.note_page_links(urls[0], _strings(data.get("links"), "href"))
            if urls and tool == TOOL_ELEMENTS:
                taint.note_page_links(urls[0], _strings(data.get("elements"), "href"))
        elif tool not in _PUBLIC_TOOLS or outcome.untrusted:
            taint.note_private()
    except Exception:  # never let a malformed outcome weaken the egress rule
        taint.note_private()
