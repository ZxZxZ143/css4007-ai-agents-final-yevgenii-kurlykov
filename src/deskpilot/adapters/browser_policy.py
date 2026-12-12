"""Pure, code-enforced policy for browser actions: no I/O, no Playwright, no tools.

Page content is attacker-influenced. These classifiers decide the `RiskClass` of a click, a
typed text, a select, a link and a navigation. The rule everywhere is *default approval*:
anything not positively recognised as harmless is DANGEROUS, and secrets or credentials are
FORBIDDEN. Nothing here is configurable.

Documented rules
- Wording: text is folded (NFKD, combining marks, zero-width and control characters removed,
  casefold, Cyrillic/Greek/Latin homoglyphs mapped in both directions), punctuation and spaces
  are dropped and risky stems are searched as substrings ("Log  Out", "l-o-g-o-u-t", "Отп­равить").
- Links: an ordinary http(s) link is READ. Link text counts only when it is short (at most four
  words, runs of single letters count as one word, at most 200 characters): "Log out" or
  "Delete account" are risky, the article title "How to delete a branch" is not. In the href,
  path segments, query keys and values and fragment segments count only when they hold at most
  three words: /account/delete, ?action=unsubscribe and /logout are risky, the slug
  /blog/how-to-delete-a-branch is not. The nouns post, order and share are ambiguous in URLs
  (/post/12, /orders) and count only in link text and in values of action-like query keys.
  Known gap: a risky slug of four or more words reads as an article. Non-http(s) schemes are
  FORBIDDEN, userinfo is FORBIDDEN.
- URLs: scheme and host are lowercased, IDN hosts become punycode, one trailing host dot and
  default ports go, unreserved percent escapes are decoded and the rest upper-cased, non-ASCII
  becomes UTF-8 percent escapes, dot segments are removed, "%2F" stays distinct from "/",
  query and fragment are kept verbatim (an empty "?" or "#" is kept). Odd IPv4 spellings,
  percent-encoded hosts, backslashes, whitespace and control characters are rejected rather than
  guessed, so two different destinations never compare equal.
- Egress: see `WebTaint`, `classify_url` and `classify_type`.
- A caller must set `in_form` from the element's real form owner (`el.form`), which includes the
  `form=` attribute.
"""

from __future__ import annotations

import ipaddress
import re
import string
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, fields
from enum import StrEnum
from itertools import islice
from typing import Final
from urllib.parse import unquote, urljoin, urlsplit

from deskpilot.adapters.search import local_identity, privacy_violation
from deskpilot.policy.types import RiskClass

_CAP: Final = 5000  # longest field value inspected; longer values are never treated as harmless
_MAX_URL: Final = 2048
_MAX_TYPED: Final = 20_000
_SEARCH_TEXT_MAX: Final = 200
_LINK_TEXT_MAX: Final = 200
_LINK_TEXT_WORDS: Final = 4
_SEGMENT_WORDS: Final = 3
_MAX_OBSERVED: Final = 10_000


class Reason(StrEnum):
    # READ
    SUMMARY = "summary"
    TAB = "tab"
    TOGGLE = "toggle"
    SEARCH_FIELD = "search_field"
    SAFE_SELECT = "safe_select"
    PLAIN_LINK = "plain_link"
    LISTED_URL = "listed_url"
    NO_DATA_READ = "no_data_read"
    BARE_ORIGIN = "bare_origin"
    # DANGEROUS
    DEFAULT_APPROVAL = "default_approval"
    RISKY_WORDING = "risky_wording"
    SUBMIT_CONTROL = "submit_control"
    POST_FORM = "post_form"
    NAVIGATES = "navigates"
    NOT_SEARCH_FIELD = "not_search_field"
    TEXT_NOT_PLAIN = "text_not_plain"
    CROSS_SITE_FORM = "cross_site_form"
    PRIVATE_DATA_READ = "private_data_read"
    CROSS_SITE_DATA = "cross_site_data"
    UNLISTED_URL = "unlisted_url"
    LOCAL_IDENTITY = "local_identity"
    MALFORMED = "malformed"
    INTERNAL_ERROR = "internal_error"
    # FORBIDDEN
    SECRET_FIELD = "secret_field"
    SECRET_TEXT = "secret_text"
    CARD_NUMBER = "card_number"
    FILE_OR_HIDDEN = "file_or_hidden"
    USERINFO = "userinfo"
    NON_HTTP_SCHEME = "non_http_scheme"
    TOO_LONG = "too_long"


@dataclass(frozen=True, slots=True)
class Verdict:
    risk: RiskClass
    reason: Reason


@dataclass(frozen=True, slots=True)
class ElementInfo:
    """Facts about one DOM element; every string is page-controlled and untrusted."""

    tag: str = ""
    role: str = ""
    type: str = ""
    name_attr: str = ""
    id_attr: str = ""
    autocomplete: str = ""
    label: str = ""
    text: str = ""
    placeholder: str = ""
    href: str = ""
    target: str = ""
    form_method: str = ""
    form_action: str = ""
    form_role: str = ""
    in_form: bool = False
    aria_expanded: str | None = None
    aria_haspopup: str | None = None
    aria_pressed: str | None = None
    contenteditable: str | None = None
    disabled: bool = False
    page_url: str = ""


def _v(risk: RiskClass, reason: Reason) -> Verdict:
    return Verdict(risk, reason)


_DEFAULT: Final = _v(RiskClass.DANGEROUS, Reason.DEFAULT_APPROVAL)


class _Reject(Exception):
    def __init__(self, risk: RiskClass, reason: Reason) -> None:
        super().__init__(reason.value)
        self.verdict = Verdict(risk, reason)


def _bad(reason: Reason = Reason.MALFORMED) -> _Reject:
    return _Reject(RiskClass.DANGEROUS, reason)


def _guard(fn: Callable[[], Verdict]) -> Verdict:
    """Run a classifier; any failure on hostile input is DANGEROUS or the rejection's verdict."""
    try:
        return fn()
    except _Reject as rej:
        return rej.verdict
    except Exception:
        return _v(RiskClass.DANGEROUS, Reason.INTERNAL_ERROR)


# ---- text folding --------------------------------------------------------------------------

_LOOKALIKES: Final = (
    ("а=a", "е=e", "о=o", "р=p", "с=c", "х=x", "у=y", "к=k", "т=t", "н=h", "в=b", "м=m", "п=n")
    + ("і=i", "ј=j", "ѕ=s", "ԁ=d", "һ=h", "ԛ=q", "ԝ=w", "ӏ=l", "ı=i", "ѵ=v", "ɡ=g")
    + ("ο=o", "α=a", "ν=v", "ρ=p", "ι=i", "τ=t", "κ=k", "υ=u", "ε=e")
)  # fmt: skip
_TO_LATIN: Final = {ord(pair[0]): pair[2] for pair in _LOOKALIKES}
_TO_CYRILLIC: Final = {ord(k): v for k, v in zip("aeopcyxkmthbn", "аеорсухкмтнвп", strict=True)}
_CAMEL: Final = re.compile(r"(?<=[a-z])(?=[A-Z])")
_DROPPED: Final = frozenset({"Mn", "Cf", "Cs", "Co", "Cn", "Cc"})
_TABLES: Final = (_TO_LATIN, _TO_CYRILLIC)


def _fold(text: str, table: Mapping[int, str]) -> str:
    """Normalised words separated by single spaces; callers cap the length first."""
    decomposed = _CAMEL.sub(" ", unicodedata.normalize("NFKD", text))
    out: list[str] = []
    for ch in decomposed:
        if ch.isspace() or unicodedata.category(ch).startswith("Z"):
            out.append(" ")
        elif unicodedata.category(ch) in _DROPPED:
            continue
        else:
            out.extend(c.translate(table) if c.isalnum() else " " for c in ch.casefold())
    return " ".join("".join(out).split())


def _merge_runs(items: list[str]) -> list[str]:
    """Join runs of two or more one-character items ("l o g o u t" is one word)."""
    merged: list[str] = []
    run: list[str] = []
    for item in [*items, ""]:
        if len(item) == 1:
            run.append(item)
            continue
        if run:
            merged.extend(["".join(run)] if len(run) > 1 else run)
            run = []
        if item:
            merged.append(item)
    return merged


class _Lexicon:
    """Substring matcher over compacted text, in both homoglyph directions."""

    def __init__(self, words: Iterable[str]) -> None:
        self._rx = tuple(
            re.compile(
                "|".join(
                    re.escape(w)
                    for w in sorted(
                        {_fold(x, t).replace(" ", "") for x in words}, key=len, reverse=True
                    )
                )
            )
            for t in _TABLES
        )

    def search(self, text: str) -> bool:
        return any(
            rx.search(_fold(text, t).replace(" ", ""))
            for rx, t in zip(self._rx, _TABLES, strict=True)
        )


class _Words:
    """Exact-word matcher for short ambiguous terms (pin, otp)."""

    def __init__(self, words: Iterable[str]) -> None:
        self._sets = tuple(frozenset(_fold(w, t) for w in words) for t in _TABLES)

    def search(self, text: str) -> bool:
        return any(
            not s.isdisjoint(_fold(text, t).split())
            for s, t in zip(self._sets, _TABLES, strict=True)
        )


_WEAK_EN: Final = ("post", "order", "share", "comment", "reply", "vote")
_WEAK_RU: Final = ("коммент", "ответит", "голосов", "поделит", "подели")
_STRONG: Final = (
    "send", "submit", "publish", "buy", "purchase", "pay", "checkout", "delete", "remove",
    "subscri", "logout", "signout", "logoff", "signoff", "confirm", "accept", "approve", "allow",
    "grant", "transfer", "invite", "authorize", "authorise", "withdraw", "donate", "erase",
    "deactiv", "cart", "basket", "reserve",
    "отправ", "высл", "опублик", "публик", "куп", "оплат", "платеж", "платит", "заказ", "оформ",
    "удал", "убрат", "отпис", "подпис", "выйт", "выход", "подтверд", "принят", "приним",
    "соглас", "разреш", "одобр", "перевод", "перевест", "пригла", "корзин", "бронир",
)  # fmt: skip
_RISKY: Final = _Lexicon((*_STRONG, *_WEAK_EN, *_WEAK_RU))
_RISKY_STRONG: Final = _Lexicon(_STRONG)

_SECRET_COMPACT: Final = _Lexicon(
    (
        "password", "passwd", "passcode", "passphrase", "pwd", "pincode", "cardnumber", "cardnum",
        "cardno", "creditcard", "debitcard", "ccnumber", "ccnum", "ccexp", "cardexp", "expirydate",
        "expirationdate", "expdate", "mmyy", "cvv", "cvc", "cvn", "securitycode", "onetimecode",
        "onetimepassword", "verificationcode", "confirmationcode", "smscode", "authcode",
        "twofactor", "2fa", "passport", "secret", "apikey", "privatekey", "accesstoken",
        "парол", "пинкод", "номеркарт", "номерплатежн", "срокдействия", "кодбезопасн",
        "одноразов", "кодизсмс", "смскод", "кодподтвержд", "паспорт", "секрет", "токен",
        "держателькарт", "владелецкарт", "снилс",
    )
)  # fmt: skip
_SECRET_WORDS: Final = _Words(("pin", "otp", "totp", "mfa", "ssn", "iban", "cid", "пин", "инн"))
_SEARCH_NAMES: Final = frozenset({"q", "query", "search", "s", "text", "k"})
_QUERY_SKIP: Final = frozenset({*_SEARCH_NAMES, "keyword", "keywords", "term", "page", "lang"})
_ACTION_KEYS: Final = frozenset(
    {"action", "act", "do", "cmd", "command", "op", "operation", "task"}
)


def _checked(value: str | None) -> str:
    """The value as text. None is empty; a non-string or an overlong value is never harmless."""
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > _CAP:
        raise _bad(Reason.RISKY_WORDING if isinstance(value, str) else Reason.MALFORMED)
    return value


def _checked_forbidden(value: str) -> str:
    if not isinstance(value, str):
        raise _bad()
    if len(value) > _CAP:
        raise _Reject(RiskClass.FORBIDDEN, Reason.TOO_LONG)
    return value


def _risky_words(*values: str | None) -> bool:
    return any(_RISKY.search(_checked(v)) for v in values if v)


def _secret_label(*values: str | None) -> bool:
    texts = [_checked_forbidden(v) for v in values if v]
    return any(_SECRET_COMPACT.search(t) or _SECRET_WORDS.search(t) for t in texts)


# ---- URLs ----------------------------------------------------------------------------------

_UNRESERVED: Final = frozenset(string.ascii_letters + string.digits + "-._~")
_HEXDIGITS: Final = frozenset(string.hexdigits)
_SCHEME: Final = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*:")
_HOST_CHARS: Final = re.compile(r"[a-z0-9._-]+")
_DEFAULT_PORTS: Final = {"http": 80, "https": 443}


@dataclass(frozen=True, slots=True)
class _Url:
    scheme: str
    host: str  # punycode host or "[ipv6]"
    port: int | None  # None for the scheme default
    path: str
    query: str | None
    fragment: str | None

    @property
    def hostport(self) -> str:
        return self.host if self.port is None else f"{self.host}:{self.port}"

    @property
    def text(self) -> str:
        query = "" if self.query is None else f"?{self.query}"
        fragment = "" if self.fragment is None else f"#{self.fragment}"
        return f"{self.scheme}://{self.hostport}{self.path}{query}{fragment}"

    @property
    def bare_origin(self) -> bool:
        return self.path == "/" and self.query is None and self.fragment is None


def _pct(part: str) -> str:
    """Normalise percent escapes and non-ASCII characters of a path, query or fragment."""
    out: list[str] = []
    i = 0
    while i < len(part):
        ch = part[i]
        if ch == "%":
            digits = part[i + 1 : i + 3]
            if len(digits) != 2 or not _HEXDIGITS.issuperset(digits):
                raise _bad()
            decoded = chr(int(digits, 16))
            out.append(decoded if decoded in _UNRESERVED else f"%{digits.upper()}")
            i += 3
            continue
        if ord(ch) < 128 and ch not in '"<>^`{|}':
            out.append(ch)
        else:
            try:
                out.extend(f"%{b:02X}" for b in ch.encode("utf-8"))
            except UnicodeEncodeError:
                raise _bad() from None
        i += 1
    return "".join(out)


def _dot_segments(path: str) -> str:
    out: list[str] = []
    segments = path.split("/")
    for i, seg in enumerate(segments):
        last = i == len(segments) - 1
        if seg == ".":
            if last:
                out.append("")
        elif seg == "..":
            if len(out) > 1:
                out.pop()
            if last:
                out.append("")
        else:
            out.append(seg)
    return "/".join(out)


def _host(raw: str) -> str:
    host = raw[:-1] if raw.endswith(".") else raw
    if not host or "%" in host:
        raise _bad()
    if ":" in host:
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            raise _bad() from None
        if address.version != 6:
            raise _bad()
        return f"[{address.compressed}]"
    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        raise _bad() from None
    if not _HOST_CHARS.fullmatch(ascii_host) or len(ascii_host) > 253:
        raise _bad()
    last = ascii_host.rsplit(".", 1)[-1]
    if last.isdigit() or last.startswith("0x"):
        try:
            return str(ipaddress.IPv4Address(ascii_host))
        except ValueError:
            raise _bad() from None
    return ascii_host


def _parse(url: object) -> _Url:
    """Strict parse of an absolute http(s) URL, or `_Reject` (FORBIDDEN or DANGEROUS)."""
    if not isinstance(url, str) or not url or len(url) > _MAX_URL:
        raise _bad()
    if any(
        ord(c) <= 0x20 or c == "\\" or unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp")
        for c in url
    ):
        raise _bad()
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        if scheme not in _DEFAULT_PORTS:
            if _SCHEME.match(url):
                raise _Reject(RiskClass.FORBIDDEN, Reason.NON_HTTP_SCHEME)
            raise _bad()
        if not url[len(parts.scheme) :].startswith("://") or not parts.netloc:
            raise _bad()
        if "@" in parts.netloc:
            raise _Reject(RiskClass.FORBIDDEN, Reason.USERINFO)
        port = parts.port
        hostname = parts.hostname or ""
    except ValueError:
        raise _bad() from None
    if port == 0:
        raise _bad()
    path = _dot_segments(_pct(parts.path) or "/")
    has_fragment = "#" in url
    has_query = "?" in url.split("#", 1)[0]
    return _Url(
        scheme,
        _host(hostname),
        None if port == _DEFAULT_PORTS[scheme] else port,
        path,
        _pct(parts.query) if has_query else None,
        _pct(parts.fragment) if has_fragment else None,
    )


def normalize_url(url: str) -> str | None:
    """The strictly normalised URL, or None when it is malformed, userinfo or not http(s)."""
    try:
        return _parse(url).text
    except Exception:
        return None


# ---- egress state --------------------------------------------------------------------------


class WebTaint:
    """What this run has seen, for the egress rule. Mutable, one per run, bounded."""

    def __init__(self) -> None:
        self._urls: set[str] = set()
        self._hosts: set[str] = set()
        self._page_hosts: set[str] = set()
        self._pages_read = False
        self._private = False

    def note_urls(self, urls: Iterable[str]) -> None:
        """Record URLs the agent was shown (the goal, search results, link lists)."""
        for raw in islice(urls, _MAX_OBSERVED):
            if len(self._urls) >= _MAX_OBSERVED:
                return
            try:
                parsed = _parse(raw)
            except Exception:
                continue
            self._urls.add(parsed.text)
            self._hosts.add(parsed.hostport)

    def note_page(self, host: str) -> None:
        """Record that a page was read (a URL or host). An unparsable host never matches."""
        self._pages_read = True
        try:
            self._page_hosts.add(_parse(host if "://" in host else f"https://{host}").hostport)
        except Exception:  # unparsable or non-string: remember an unmatchable marker
            self._page_hosts.add("?")

    def note_private(self) -> None:
        """Record that local private data (files, clipboard, windows) was read."""
        self._private = True

    @property
    def private(self) -> bool:
        return self._private

    @property
    def pages_read(self) -> bool:
        return self._pages_read

    def only_read_on(self, hostport: str) -> bool:
        return self._page_hosts <= {hostport}

    def url_observed(self, normalised: str) -> bool:
        return normalised in self._urls

    def host_observed(self, hostport: str) -> bool:
        return hostport in self._hosts


def classify_url(url: str, taint: WebTaint | None) -> Verdict:
    """Navigation: READ only for observed URLs, a clean run, or an observed bare origin."""
    return _guard(lambda: _url(url, taint))


def _url(url: str, taint: WebTaint | None) -> Verdict:
    parsed = _parse(url)
    if taint is None:
        return _v(RiskClass.DANGEROUS, Reason.UNLISTED_URL)
    if taint.url_observed(parsed.text):
        return _v(RiskClass.READ, Reason.LISTED_URL)
    if not taint.private and not taint.pages_read:
        return _v(RiskClass.READ, Reason.NO_DATA_READ)
    if parsed.scheme == "https" and parsed.bare_origin and taint.host_observed(parsed.hostport):
        return _v(RiskClass.READ, Reason.BARE_ORIGIN)
    return _v(RiskClass.DANGEROUS, Reason.UNLISTED_URL)


# ---- links ---------------------------------------------------------------------------------


def classify_link(
    text: str | None, href: str | None, page_url: str, taint: WebTaint | None = None
) -> Verdict:
    """A link: READ unless risky wording or a bad scheme. With `taint`, the egress rule applies."""
    return _guard(lambda: _link(text, href, page_url, taint))


_EDGE: Final = "".join(map(chr, range(0x21)))


def _clean_href(raw: str) -> str:
    """Like a browser: drop tabs, newlines and invisible characters, trim the edges."""
    kept = "".join(c for c in raw if c not in "\t\r\n" and unicodedata.category(c) != "Cf")
    return kept.strip(_EDGE)


def _link(text: str | None, href: str | None, page_url: str, taint: WebTaint | None) -> Verdict:
    label = _checked(text)
    raw = _checked(href)
    cleaned = _clean_href(raw)
    if not cleaned or len(cleaned) > _MAX_URL or "\\" in cleaned:
        raise _bad()
    if _SCHEME.match(cleaned) and not cleaned.lower().startswith(("http:", "https:")):
        raise _Reject(RiskClass.FORBIDDEN, Reason.NON_HTTP_SCHEME)
    base = _parse(page_url)
    target = _parse(urljoin(base.text, cleaned))
    if _short_text_risky(label) or _href_risky(target):
        return _v(RiskClass.DANGEROUS, Reason.RISKY_WORDING)
    if taint is not None:
        egress = _url(target.text, taint)
        if egress.risk is not RiskClass.READ:
            return egress
    return _v(RiskClass.READ, Reason.PLAIN_LINK)


def _words(text: str) -> list[str]:
    return _merge_runs(_fold(text, _TO_LATIN).split())


def _short_text_risky(text: str) -> bool:
    if len(text) > _LINK_TEXT_MAX or len(_words(text)) > _LINK_TEXT_WORDS:
        return False
    return _RISKY.search(text)


def _segment_risky(segment: str, lexicon: _Lexicon) -> bool:
    decoded = unquote(unquote(segment))
    return len(_words(decoded)) <= _SEGMENT_WORDS and lexicon.search(decoded)


def _href_risky(url: _Url) -> bool:
    segments = _merge_runs([unquote(s) for s in url.path.split("/") if s])
    if any(_segment_risky(s, _RISKY_STRONG) for s in segments):
        return True
    if url.fragment and any(
        _segment_risky(s, _RISKY_STRONG) for s in _merge_runs(unquote(url.fragment).split("/"))
    ):
        return True
    for pair in re.split(r"[&;]", url.query or ""):
        key, _, value = pair.partition("=")
        key_name = unquote(key).strip().lower()
        if key_name in _QUERY_SKIP:
            continue
        lexicon = _RISKY if key_name in _ACTION_KEYS else _RISKY_STRONG
        if _segment_risky(key, _RISKY_STRONG) or _segment_risky(value, lexicon):
            return True
    return False


# ---- elements ------------------------------------------------------------------------------


def _validate(el: ElementInfo) -> None:
    if not isinstance(el, ElementInfo):
        raise _bad()
    for f in fields(el):
        value = getattr(el, f.name)
        if value is not None and not isinstance(value, str | bool):
            raise _bad()


def _s(value: str | None) -> str:
    return (value or "").strip().lower()


def _first_role(value: str | None) -> str:
    parts = _s(value).split()
    return parts[0] if parts else ""


def _form_method_ok(el: ElementInfo) -> bool:
    return _s(el.form_method) in ("", "get")


def _same_site(el: ElementInfo, action: str) -> bool:
    """True when the action URL (resolved against the page) stays on the page's host."""
    if not action.strip():
        return True
    base = _parse(el.page_url)
    cleaned = _clean_href(action)
    if "\\" in cleaned:
        return False
    try:
        return _parse(urljoin(base.text, cleaned)).hostport == base.hostport
    except _Reject:
        return False


def classify_click(el: ElementInfo) -> Verdict:
    """READ only for summary, tab and menu/disclosure toggles; everything else is DANGEROUS."""
    return _guard(lambda: _click(el))


_NOT_TOGGLE_TYPES: Final = frozenset(
    {"checkbox", "radio", "submit", "image", "file", "password", "reset"}
)
_NOT_TOGGLE_ROLES: Final = frozenset(
    {"checkbox", "radio", "switch", "menuitemcheckbox", "menuitemradio", "option"}
)
_NOT_TOGGLE_TAGS: Final = frozenset({"input", "textarea", "select", "option", "form"})


def _is_submit(el: ElementInfo) -> bool:
    kind, tag = _s(el.type), _s(el.tag)
    if kind in ("submit", "image"):
        return True
    return el.in_form and tag in ("button", "input") and kind not in ("button", "reset")


def _is_toggle(el: ElementInfo) -> bool:
    popup = _s(el.aria_haspopup)
    flagged = (popup not in ("", "false")) or _s(el.aria_expanded) in ("true", "false")
    return (
        flagged
        and _s(el.aria_pressed) == ""
        and _s(el.tag) not in _NOT_TOGGLE_TAGS
        and _s(el.type) not in _NOT_TOGGLE_TYPES
        and _first_role(el.role) not in _NOT_TOGGLE_ROLES
    )


def _click(el: ElementInfo) -> Verdict:
    _validate(el)
    if _s(el.tag) == "summary":
        reason = Reason.SUMMARY
    elif _first_role(el.role) == "tab":
        reason = Reason.TAB
    elif _is_toggle(el):
        reason = Reason.TOGGLE
    else:
        return _DEFAULT
    if _is_submit(el):
        return _v(RiskClass.DANGEROUS, Reason.SUBMIT_CONTROL)
    if not _form_method_ok(el):
        return _v(RiskClass.DANGEROUS, Reason.POST_FORM)
    href = (el.href or "").strip()
    if href and not href.startswith("#"):
        return _v(RiskClass.DANGEROUS, Reason.NAVIGATES)
    if _risky_words(el.label, el.text, el.name_attr, el.id_attr, el.placeholder, href):
        return _v(RiskClass.DANGEROUS, Reason.RISKY_WORDING)
    return _v(RiskClass.READ, reason)


def classify_select(el: ElementInfo) -> Verdict:
    """READ only for a select in a plain GET form that stays on the site, without risky wording."""
    return _guard(lambda: _select(el))


def _select(el: ElementInfo) -> Verdict:
    _validate(el)
    if _s(el.tag) != "select" or el.disabled or not el.in_form:
        return _DEFAULT
    if not _form_method_ok(el):
        return _v(RiskClass.DANGEROUS, Reason.POST_FORM)
    if not _same_site(el, el.form_action):
        return _v(RiskClass.DANGEROUS, Reason.CROSS_SITE_FORM)
    if _risky_words(el.label, el.text, el.name_attr, el.id_attr, el.placeholder):
        return _v(RiskClass.DANGEROUS, Reason.RISKY_WORDING)
    return _v(RiskClass.READ, Reason.SAFE_SELECT)


# ---- typing --------------------------------------------------------------------------------

_CARD_RUN: Final = re.compile(r"\d(?:[ .\-]?\d){12,18}")
_FORBIDDEN_TYPES: Final = frozenset({"password", "file", "hidden"})


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def _has_card_number(text: str) -> bool:
    for run in _CARD_RUN.finditer(text):
        digits = "".join(c for c in run.group() if c.isdigit())
        if 13 <= len(digits) <= 19 and _luhn(digits):
            return True
    return False


def _clean_text(text: str) -> str:
    plain = unicodedata.normalize("NFKC", text)
    return "".join(c for c in plain if unicodedata.category(c) not in ("Cf", "Cs"))


def _forbidden_field(el: ElementInfo) -> bool:
    if _s(el.type) in _FORBIDDEN_TYPES:
        raise _Reject(RiskClass.FORBIDDEN, Reason.FILE_OR_HIDDEN)
    for token in _s(el.autocomplete).split():
        if "password" in token or token.startswith("cc-") or token == "one-time-code":
            return True
    return _secret_label(el.name_attr, el.id_attr, el.label, el.placeholder)


def _forbidden_text(text: str) -> Reason | None:
    if len(text) > _MAX_TYPED:
        raise _Reject(RiskClass.FORBIDDEN, Reason.TOO_LONG)
    cleaned = _clean_text(text)
    if privacy_violation(text) or privacy_violation(cleaned):
        return Reason.SECRET_TEXT
    if _has_card_number(cleaned):
        return Reason.CARD_NUMBER
    return None


def _is_search_field(el: ElementInfo) -> bool:
    tag, kind, role = _s(el.tag), _s(el.type), _first_role(el.role)
    if not (tag == "input" and kind in ("search", "text", "")) and role != "searchbox":
        return False
    if not _form_method_ok(el):
        return False
    if kind == "search" or role == "searchbox" or _first_role(el.form_role) == "search":
        return True
    return el.in_form and (_s(el.name_attr) in _SEARCH_NAMES or _s(el.id_attr) in _SEARCH_NAMES)


def classify_type(el: ElementInfo, text: str, submit: bool, taint: WebTaint | None) -> Verdict:
    """Typing: FORBIDDEN for secrets, READ only for a site search that obeys the egress rule."""
    return _guard(lambda: _type(el, text, submit, taint))


def _type(el: ElementInfo, text: str, _submit: bool, taint: WebTaint | None) -> Verdict:
    _validate(el)
    if not isinstance(text, str):
        raise _bad()
    if _forbidden_field(el):
        return _v(RiskClass.FORBIDDEN, Reason.SECRET_FIELD)
    if (reason := _forbidden_text(text)) is not None:
        return _v(RiskClass.FORBIDDEN, reason)
    if el.disabled or not _is_search_field(el):
        return _v(RiskClass.DANGEROUS, Reason.NOT_SEARCH_FIELD)
    if len(text) > _SEARCH_TEXT_MAX or any(
        c.isspace() and c != " " or unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp")
        for c in text
    ):
        return _v(RiskClass.DANGEROUS, Reason.TEXT_NOT_PLAIN)
    if not _same_site(el, el.form_action):
        return _v(RiskClass.DANGEROUS, Reason.CROSS_SITE_FORM)
    name, home = local_identity()
    if text and privacy_violation(text, user_name=name, home=home):
        return _v(RiskClass.DANGEROUS, Reason.LOCAL_IDENTITY)
    if taint is None or taint.private:
        return _v(RiskClass.DANGEROUS, Reason.PRIVATE_DATA_READ)
    if not taint.only_read_on(_parse(el.page_url).hostport):
        return _v(RiskClass.DANGEROUS, Reason.CROSS_SITE_DATA)
    return _v(RiskClass.READ, Reason.SEARCH_FIELD)
