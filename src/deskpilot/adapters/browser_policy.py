"""Pure, code-enforced policy for browser actions: no I/O, no Playwright, no tools.

Page content is attacker-influenced. These classifiers decide the `RiskClass` of a click, a
typed text, a select, a link and a navigation. The rule everywhere is *default approval*:
anything not positively recognised as harmless is DANGEROUS, and secrets or credentials are
FORBIDDEN. Nothing here is configurable.

Documented rules
- Wording of controls (click exemptions, select, field labels): text is folded (NFKD, combining
  marks, zero-width and control characters removed, casefold, Cyrillic/Greek/Latin homoglyphs
  mapped in both directions), punctuation and spaces are dropped and risky stems are searched as
  substrings ("Log  Out", "l-o-g-o-u-t"). Short ambiguous words (add, like, save, block, report,
  follow, clear, change, update, join, book, leave) match as whole words only.
- Links: an ordinary http(s) link is READ. Words match at word starts (not inside words), runs of
  single letters count as one word, and a small benign list (cartoon, paypal, payload, sender,
  reserved, confirmation, transfer learning, выходные, согласно, переводчик, купе, удалённая
  работа ...) is skipped per word, so a second risky word in the same text still counts. These
  exemptions apply to links only, never to controls or fields.
  * Link text counts only when it is short (at most four words, 200 characters): "Log out" or
    "Delete account" are risky, the title "How to delete a branch" is not.
  * Href path, fragment segments and query keys/values with at most three words are risky when
    they hold a strong word (/account/delete, ?action=unsubscribe, /logout). Ambiguous short words
    count only as a whole segment or an action-like query value. post, order and share
    (/post/12, /orders) count only in link text and in values of action-like keys (action, do, cmd,
    op ...). Values of action-like keys ignore the word limit.
  * Longer segments read as a slug: flagged when a strong word is among the first or last two
    words and the slug does not read as an article (no function words like how, to, a, in), or it
    carries an action signal (my, now, please, confirm ...). "delete-my-account-now" and
    "logout-now-please-thanks" are flagged; "how-to-delete-a-branch", "delete-a-branch-in-git"
    are not. Known gap: a slug with article words ("delete-the-account-now") reads as an article.
  * Non-http(s) schemes are FORBIDDEN, userinfo is FORBIDDEN. Hrefs with invisible (Cf) characters,
    three or more leading slashes, backslashes, or "http:"/"https:" not followed by exactly two
    slashes and a host are rejected (browsers parse them differently).
- URLs: scheme and host are lowercased, IDN hosts become punycode, default ports go, unreserved
  percent escapes are decoded and the rest upper-cased, non-ASCII becomes UTF-8 percent escapes,
  dot segments are removed, "%2F" stays distinct from "/", query and fragment are kept verbatim
  (an empty "?" or "#" is kept). Rejected rather than guessed: a trailing host dot, hosts with IDNA
  deviation characters (ß, ς, ZWJ, ZWNJ) or whose IDNA round trip changes the name, odd IPv4
  spellings, percent-encoded hosts, backslashes, whitespace and control characters. Two different
  destinations never compare equal.
- Egress: `WebTaint` keeps TRUSTED urls (the user's goal, the search API) and PAGE-LISTED urls
  (link lists of pages, attacker influenced). A trusted URL is READ. A page-listed URL is READ only
  if no private data was read and either every page read so far is on the listing page's host or
  the per-run allowance of 5 mixed-source navigations is not used up (the caller reports each
  navigation with `note_navigation`, called before `note_page` of the new page). Residual leak:
  bounded, about 5 choices among at most 50 links per listing. The bare-origin rule uses trusted
  hosts only. See also `classify_url` and `classify_type`.
- Forms: the element's own formaction/formmethod/formtarget count like the form's. The effective
  action URLs (form, default button, element) get the href wording check, so typing into a search
  field of a form that posts to /account/delete is DANGEROUS. Any inline on* attribute makes a
  toggle, tab, summary or select DANGEROUS. Handlers added by addEventListener are invisible.
- Accepted residual: typing into a free search field runs that site's own input handlers; what
  they could send is limited by the egress rule (no page text or private data was seen).
- A caller must set `in_form` from the element's real form owner (`el.form`), which includes the
  `form=` attribute, and pass the default button's formaction/formmethod.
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
_MAX_TRUSTED: Final = 2000
_MAX_LINKED: Final = 500
_LINKS_PER_CALL: Final = 50
_NOTE_CHARS: Final = 200_000  # characters inspected per note call
_MIXED_ALLOWANCE: Final = 5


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
    INLINE_HANDLER = "inline_handler"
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
    default_button_formaction: str = ""
    default_button_formmethod: str = ""
    formaction: str = ""  # the element's own formaction, formmethod and formtarget
    formmethod: str = ""
    formtarget: str = ""
    inline_handler: bool = False  # any on* attribute; handlers added by script stay invisible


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


_STRONG_EN: Final = (
    "send", "resend", "submit", "publish", "buy", "purchase", "pay", "checkout", "delete", "remove",
    "subscri", "unsubscri", "logout", "signout", "logoff", "signoff", "optout", "signup",
    "confirm", "accept", "approve", "allow", "grant", "transfer", "invite", "authorize",
    "authorise", "withdraw", "donate", "erase", "deactiv", "cart", "basket", "reserve", "cancel",
    "terminat", "disable", "revoke", "unlink", "disconnect", "unfollow",
    "activat", "unlock",
)  # fmt: skip
_STRONG_RU: Final = (
    "отправ", "высл", "опублик", "публик", "куп", "оплат", "платеж", "платит", "заказ", "оформ",
    "удал", "убрат", "отпис", "подпис", "выйт", "выход", "подтверд", "принят", "приним",
    "соглас", "разреш", "одобр", "перевод", "перевест", "пригла", "корзин", "бронир", "забронир",
    "отмен", "отключ", "заблок", "пожалов", "активир", "вступ", "покин",
)  # fmt: skip
# Everyday words of documentation links ("/docs/install", "git reset", "verify the checksum").
# They count on controls and in action-like query values, not in link text or href paths.
_DOCS_WORDS: Final = (
    "install", "reset", "register", "verify", "enable", "установ", "сброс", "регистр",
)  # fmt: skip
_PHRASES: Final = (
    ("log", "out"), ("sign", "out"), ("log", "off"), ("sign", "off"), ("opt", "out"),
    ("sign", "up"), ("close", "account"), ("mark", "as", "read"),
    ("закрыть", "аккаунт"), ("закрыть", "учетную"), ("отметить", "прочитанн"),
)  # fmt: skip
_AMBIGUOUS_EN: Final = (
    "add", "like", "save", "block", "report", "follow", "clear", "change", "update", "join",
    "book", "leave",
)  # fmt: skip
_AMBIGUOUS_RU: Final = ("сохран", "добав", "очист", "измен")
_WEAK_EN: Final = ("post", "order", "share", "comment", "reply", "vote")
_WEAK_RU: Final = ("коммент", "ответит", "голосов", "поделит", "подели")
_BENIGN: Final = (
    "carto", "cartes", "cartr", "paypal", "payload", "paywall", "sender", "buyer", "reserved",
    "reservoir", "accepted", "acceptable", "acceptance", "approved", "allowance", "grants",
    "grantee", "confirmation", "купе", "купол", "купон", "купа", "выходн", "выходит",
    "согласно", "изменени", "добавлени", "переводчик", "удаленн", "удаленк",
    "заказчик", "оформлени", "публикаци",
)  # fmt: skip
_BENIGN_PHRASES: Final = (
    ("pay", "pal"), ("transfer", "learning"), ("transfer", "function"),
)  # fmt: skip
_ARTICLE_WORDS: Final = frozenset(
    {
    "how", "why", "what", "when", "where", "which", "who", "to",
    "a", "an", "the", "in", "on", "of", "for", "with",
    "from", "vs", "is", "are", "can", "do", "does", "you",
    "we", "about", "guide", "tutorial", "tips", "ways", "best", "top",
    "как", "почему", "что", "для", "зачем", "когда",
    }
)  # fmt: skip
_ACTION_SIGNALS: Final = frozenset(
    {
    "my", "now", "confirm", "please", "immediately", "permanently", "all", "me",
    "everything", "мой", "мою", "мои", "сейчас", "пожалуйста", "навсегда",
    }
)  # fmt: skip
_CONTROL_SUBSTRINGS: Final = (
    *_STRONG_EN, *_STRONG_RU, *_DOCS_WORDS, *_WEAK_EN, *_WEAK_RU, "closeaccount", "markasread",
    "закрытьаккаунт",
)  # fmt: skip


class _WordMatcher:
    """Word-level matcher: exact words, word-start prefixes, phrases and benign exemptions.

    Runs of single letters are merged first ("l o g o u t"), both homoglyph views are tried and
    the benign list is applied per word, so a second risky word in the same text still hits.
    """

    def __init__(
        self,
        *,
        exact: Iterable[str] = (),
        prefixes: Iterable[str] = (),
        benign: Iterable[str] = (),
        phrases: Iterable[tuple[str, ...]] = (),
        benign_phrases: Iterable[tuple[str, ...]] = (),
    ) -> None:
        self._views = tuple(
            (
                t,
                frozenset(_fold(w, t) for w in exact),
                tuple(_fold(w, t) for w in prefixes),
                tuple(_fold(w, t) for w in benign),
                tuple(tuple(_fold(w, t) for w in ph) for ph in phrases),
                tuple(tuple(_fold(w, t) for w in ph) for ph in benign_phrases),
            )
            for t in _TABLES
        )

    def search(self, text: str, *, edge: int | None = None) -> bool:
        """True on a risky word; with `edge`, only among the first or last `edge` words."""
        for table, exact, prefixes, benign, phrases, benign_phrases in self._views:
            words = _merge_runs(_fold(text, table).split())
            n = len(words)

            def at_edge(i: int, n: int = n) -> bool:
                return edge is None or i < edge or i >= n - edge

            skipped = {i for i in range(n) for ph in benign_phrases if _phrase_at(words, i, ph)}
            for i, w in enumerate(words):
                if i in skipped or (benign and w.startswith(benign)):
                    continue
                if (w in exact or (prefixes and w.startswith(prefixes))) and at_edge(i):
                    return True
            for ph in phrases:
                if any(_phrase_at(words, i, ph) and at_edge(i) for i in range(n)):
                    return True
        return False


def _phrase_at(words: list[str], i: int, phrase: tuple[str, ...]) -> bool:
    if i + len(phrase) > len(words):
        return False
    return all(words[i + k].startswith(phrase[k]) for k in range(len(phrase)))


_ALL_PREFIXES: Final = (*_STRONG_EN, *_STRONG_RU)
_RISKY: Final = _Lexicon(_CONTROL_SUBSTRINGS)
_CONTROL_AMBIGUOUS: Final = _WordMatcher(exact=_AMBIGUOUS_EN, prefixes=_AMBIGUOUS_RU)
_LINK_TEXT: Final = _WordMatcher(
    exact=(*_AMBIGUOUS_EN, *_WEAK_EN),
    prefixes=(*_ALL_PREFIXES, *_AMBIGUOUS_RU, *_WEAK_RU),
    benign=_BENIGN,
    phrases=_PHRASES,
    benign_phrases=_BENIGN_PHRASES,
)
_ACTION_VALUE: Final = _WordMatcher(
    exact=(*_AMBIGUOUS_EN, *_WEAK_EN),
    prefixes=(*_ALL_PREFIXES, *_DOCS_WORDS, *_AMBIGUOUS_RU, *_WEAK_RU),
    phrases=_PHRASES,
)
_HREF_STRONG: Final = _WordMatcher(
    prefixes=_ALL_PREFIXES, benign=_BENIGN, phrases=_PHRASES, benign_phrases=_BENIGN_PHRASES
)
_HREF_AMBIGUOUS: Final = _WordMatcher(exact=_AMBIGUOUS_EN)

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
    return any(
        _RISKY.search(t) or _CONTROL_AMBIGUOUS.search(t) for t in (_checked(v) for v in values if v)
    )


def label_matcher(
    *,
    exact: Iterable[str] = (),
    prefixes: Iterable[str] = (),
    phrases: Iterable[tuple[str, ...]] = (),
    with_browser_words: bool = True,
) -> Callable[[str], bool]:
    """A text test with the folding of this module: True when the text holds one of the extra
    words (exact), word starts (prefixes) or phrases, or, by default, any risky control word of
    the browser lists. Overlong or malformed text is True: never harmless."""
    extra = _WordMatcher(exact=exact, prefixes=prefixes, phrases=phrases)

    def test(text: str) -> bool:
        try:
            value = _checked(text)
            return (with_browser_words and _risky_words(value)) or extra.search(value)
        except _Reject:
            return True

    return test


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


_DEVIATIONS: Final = frozenset("ßẞςϲ\u200c\u200d")  # IDNA2003 merges these, browsers do not


def _host(host: str) -> str:
    if not host or "%" in host or host.endswith("."):
        raise _bad()
    if ":" in host:
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            raise _bad() from None
        if address.version != 6:
            raise _bad()
        return f"[{address.compressed}]"
    if not host.isascii() and not _DEVIATIONS.isdisjoint(host):
        raise _bad()
    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
        if not host.isascii() or "xn--" in ascii_host:
            decoded = ascii_host.encode("ascii").decode("idna")
            if not _DEVIATIONS.isdisjoint(decoded) or (
                not host.isascii() and decoded != unicodedata.normalize("NFC", host).lower()
            ):
                raise _bad()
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
        self._trusted: set[str] = set()
        self._trusted_hosts: set[str] = set()
        self._linked: dict[str, set[str]] = {}  # page-listed url -> hosts of the listing pages
        self._page_hosts: set[str] = set()
        self._pages_read = False
        self._private = False
        self._mixed_used = 0

    def note_trusted_urls(self, urls: Iterable[str]) -> None:
        """Record URLs from the user's goal or the search API."""
        budget = _NOTE_CHARS
        for raw in islice(urls, _MAX_TRUSTED):
            if not isinstance(raw, str):
                continue
            budget -= len(raw)
            if budget < 0 or len(self._trusted) >= _MAX_TRUSTED:
                return
            try:
                parsed = _parse(raw)
            except Exception:
                continue
            self._trusted.add(parsed.text)
            self._trusted_hosts.add(parsed.hostport)

    def note_page_links(self, page_url: str, urls: Iterable[str]) -> None:
        """Record links a page listed (attacker influenced). At most 50 per call, 500 per run."""
        try:
            listing_host = _parse(page_url).hostport
        except Exception:
            return
        budget = _NOTE_CHARS
        for raw in islice(urls, _LINKS_PER_CALL):
            if not isinstance(raw, str):
                continue
            budget -= len(raw)
            if budget < 0:
                return
            try:
                text = _parse(raw).text
            except Exception:
                continue
            if text not in self._linked and len(self._linked) >= _MAX_LINKED:
                continue
            hosts = self._linked.setdefault(text, set())
            if len(hosts) < _MIXED_ALLOWANCE:
                hosts.add(listing_host)

    def note_navigation(self, url: str) -> None:
        """Report a performed navigation, before `note_page` of the new page.

        It consumes the mixed-source allowance only when that allowance was needed.
        """
        try:
            text = _parse(url).text
        except Exception:
            return
        if text not in self._trusted and self._needs_allowance(text):
            self._mixed_used += 1

    def note_page(self, host: str) -> None:
        """Record that a page was read (a URL or host). An unparsable host never matches."""
        self._pages_read = True
        try:
            if len(host) > _MAX_URL:
                raise ValueError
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

    def trusted(self, normalised: str) -> bool:
        return normalised in self._trusted

    def trusted_host(self, hostport: str) -> bool:
        return hostport in self._trusted_hosts

    def _needs_allowance(self, normalised: str) -> bool:
        hosts = self._linked.get(normalised)
        return bool(hosts) and not self._private and not any(self.only_read_on(h) for h in hosts)

    def page_listed_ok(self, normalised: str) -> bool:
        """A page-listed URL: no private data, and same-host pages or allowance left."""
        hosts = self._linked.get(normalised)
        if not hosts or self._private:
            return False
        return any(self.only_read_on(h) for h in hosts) or self._mixed_used < _MIXED_ALLOWANCE


def classify_url(url: str, taint: WebTaint | None) -> Verdict:
    """Navigation: READ for trusted/allowed listed URLs, a clean run or a trusted bare origin."""
    return _guard(lambda: _url(url, taint))


def _url(url: str, taint: WebTaint | None) -> Verdict:
    parsed = _parse(url)
    if taint is None:
        return _v(RiskClass.DANGEROUS, Reason.UNLISTED_URL)
    if taint.trusted(parsed.text) or taint.page_listed_ok(parsed.text):
        return _v(RiskClass.READ, Reason.LISTED_URL)
    if not taint.private and not taint.pages_read:
        return _v(RiskClass.READ, Reason.NO_DATA_READ)
    if parsed.scheme == "https" and parsed.bare_origin and taint.trusted_host(parsed.hostport):
        return _v(RiskClass.READ, Reason.BARE_ORIGIN)
    return _v(RiskClass.DANGEROUS, Reason.UNLISTED_URL)


# ---- links ---------------------------------------------------------------------------------


def classify_link(
    text: str | None, href: str | None, page_url: str, taint: WebTaint | None
) -> Verdict:
    """A link: READ unless risky wording, a bad scheme or the egress rule says otherwise."""
    return _guard(lambda: _link(text, href, page_url, taint))


def _clean_href(raw: str) -> str:
    """Like a browser: drop tabs and newlines, trim the edges. Invisible characters are rejected."""
    return "".join(c for c in raw if c not in "\t\r\n").strip(_EDGE)


_EDGE: Final = "".join(map(chr, range(0x21)))
_HTTP_PREFIX: Final = re.compile(r"https?://[^/\\]", re.IGNORECASE)


def _resolve(page_url: str, raw: str) -> _Url:
    """Resolve an href or form action against the page, or `_Reject`."""
    if any(unicodedata.category(c) == "Cf" for c in raw):
        stripped = "".join(c for c in raw if unicodedata.category(c) != "Cf")
        if _is_foreign_scheme(_clean_href(stripped)):
            raise _Reject(RiskClass.FORBIDDEN, Reason.NON_HTTP_SCHEME)
        raise _bad()
    cleaned = _clean_href(raw)
    if not cleaned or len(cleaned) > _MAX_URL or "\\" in cleaned or cleaned.startswith("///"):
        raise _bad()
    if _is_foreign_scheme(cleaned):
        raise _Reject(RiskClass.FORBIDDEN, Reason.NON_HTTP_SCHEME)
    if _SCHEME.match(cleaned) and not _HTTP_PREFIX.match(cleaned):
        raise _bad()
    return _parse(urljoin(_parse(page_url).text, cleaned))


def _is_foreign_scheme(cleaned: str) -> bool:
    return bool(_SCHEME.match(cleaned)) and not cleaned.lower().startswith(("http:", "https:"))


def _link(text: str | None, href: str | None, page_url: str, taint: WebTaint | None) -> Verdict:
    label = _checked(text)
    target = _resolve(page_url, _checked(href))
    if _short_text_risky(label) or _href_risky(target):
        return _v(RiskClass.DANGEROUS, Reason.RISKY_WORDING)
    egress = _url(target.text, taint)
    if egress.risk is not RiskClass.READ:
        return egress
    return _v(RiskClass.READ, Reason.PLAIN_LINK)


def _words(text: str) -> list[str]:
    return _merge_runs(_fold(text, _TO_LATIN).split())


def _short_text_risky(text: str) -> bool:
    if len(text) > _LINK_TEXT_MAX or len(_words(text)) > _LINK_TEXT_WORDS:
        return False
    return _LINK_TEXT.search(text)


def _has_word(text: str, vocabulary: frozenset[str]) -> bool:
    """Any word of the text is in the vocabulary, in either homoglyph view."""
    return any(
        not {_fold(w, t) for w in vocabulary}.isdisjoint(_fold(text, t).split()) for t in _TABLES
    )


def _segment_risky(segment: str) -> bool:
    decoded = unquote(unquote(segment))
    words = _words(decoded)
    if len(words) <= _SEGMENT_WORDS:
        return _HREF_STRONG.search(decoded) or (len(words) == 1 and _HREF_AMBIGUOUS.search(decoded))
    if not _HREF_STRONG.search(decoded, edge=2):
        return False
    return not _has_word(decoded, _ARTICLE_WORDS) or _has_word(decoded, _ACTION_SIGNALS)


def _href_risky(url: _Url) -> bool:
    segments = _merge_runs([unquote(s) for s in url.path.split("/") if s])
    if any(_segment_risky(s) for s in segments):
        return True
    if url.fragment and any(
        _segment_risky(s) for s in _merge_runs(unquote(url.fragment).split("/"))
    ):
        return True
    for pair in re.split(r"[&;]", url.query or ""):
        key, _, value = pair.partition("=")
        key_name = unquote(key).strip().lower()
        if key_name in _QUERY_SKIP:
            continue
        if key_name in _ACTION_KEYS:
            if _ACTION_VALUE.search(unquote(unquote(value))):
                return True
        elif _segment_risky(value):
            return True
        if _segment_risky(key):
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
    """GET only, for the form and for its default (implicit-submission) button."""
    methods = (el.form_method, el.default_button_formmethod, el.formmethod)
    return all(_s(m) in ("", "get") for m in methods)


def _leaves_page(el: ElementInfo) -> bool:
    """The element's own formtarget sends the result to another window or frame."""
    return _s(el.formtarget) not in ("", "_self")


def _same_site(page_url: str, action: str | None) -> bool:
    """True when the action URL (resolved against the page) stays on the page's host."""
    if not (action or "").strip():
        return True
    try:
        base = _parse(page_url)
        return _resolve(page_url, _checked(action)).hostport == base.hostport
    except _Reject:
        return False


def _actions(el: ElementInfo) -> tuple[str, ...]:
    return (el.form_action, el.default_button_formaction, el.formaction)


def _actions_same_site(el: ElementInfo) -> bool:
    return all(_same_site(el.page_url, action) for action in _actions(el))


def _action_risky(el: ElementInfo) -> bool:
    """The effective action URLs get the same wording check as a link's href."""
    for action in _actions(el):
        if not (action or "").strip():
            continue
        try:
            if _href_risky(_resolve(el.page_url, _checked(action))):
                return True
        except _Reject:
            return True
    return False


def is_same_document(href: str | None, page_url: str) -> bool:
    """An empty, "#", fragment-only or same-page href goes nowhere: it is a control, not a link.

    A scheme that is not http(s) (javascript:, data:) is never "same document"; the link rules
    forbid it.
    """
    try:
        target, page = _resolve(page_url, _checked(href)), _parse(page_url)
    except _Reject:
        return False
    return target.text.split("#", 1)[0] == page.text.split("#", 1)[0]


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


def _excluded(el: ElementInfo) -> bool:
    """Tags, input types and roles that are never harmless toggles, tabs or summaries."""
    return (
        _s(el.tag) in _NOT_TOGGLE_TAGS
        or _s(el.type) in _NOT_TOGGLE_TYPES
        or _first_role(el.role) in _NOT_TOGGLE_ROLES
    )


def _is_toggle(el: ElementInfo) -> bool:
    popup = _s(el.aria_haspopup)
    flagged = (popup not in ("", "false")) or _s(el.aria_expanded) in ("true", "false")
    return flagged and _s(el.aria_pressed) == ""


def _click(el: ElementInfo) -> Verdict:
    _validate(el)
    if _excluded(el):
        return _DEFAULT
    if (el.tag or "").lower() == "summary":
        reason = Reason.SUMMARY
    elif _first_role(el.role) == "tab":
        reason = Reason.TAB
    elif _is_toggle(el):
        reason = Reason.TOGGLE
    else:
        return _DEFAULT
    if el.inline_handler:
        return _v(RiskClass.DANGEROUS, Reason.INLINE_HANDLER)
    if _is_submit(el):
        return _v(RiskClass.DANGEROUS, Reason.SUBMIT_CONTROL)
    if not _form_method_ok(el):
        return _v(RiskClass.DANGEROUS, Reason.POST_FORM)
    href = (el.href or "").strip()
    if href and not is_same_document(href, el.page_url):
        return _v(RiskClass.DANGEROUS, Reason.NAVIGATES)
    if _risky_words(el.label, el.text, el.name_attr, el.id_attr, el.placeholder, href):
        return _v(RiskClass.DANGEROUS, Reason.RISKY_WORDING)
    if _leaves_page(el) or _action_risky(el):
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
    if not _actions_same_site(el):
        return _v(RiskClass.DANGEROUS, Reason.CROSS_SITE_FORM)
    if el.inline_handler:
        return _v(RiskClass.DANGEROUS, Reason.INLINE_HANDLER)
    if _risky_words(el.label, el.text, el.name_attr, el.id_attr, el.placeholder):
        return _v(RiskClass.DANGEROUS, Reason.RISKY_WORDING)
    if _leaves_page(el) or _action_risky(el):
        return _v(RiskClass.DANGEROUS, Reason.RISKY_WORDING)
    return _v(RiskClass.READ, Reason.SAFE_SELECT)


# ---- typing --------------------------------------------------------------------------------

# Issuer prefixes and lengths of the common card networks (Visa, Mastercard, Amex, Mir,
# JCB, Discover, Maestro/UnionPay). Without them most long order or tracking numbers would hit.
_CARD_SHAPES: Final = (
    ("4", (13, 16, 19)),
    (tuple(str(n) for n in (*range(51, 56), *range(22, 28))), (16,)),
    (("34", "37"), (15,)),
    (("35", "60", "64", "65"), (16,)),
    (("62", "67", "50", "56", "57", "58"), (16, 18, 19)),
)
_DIGIT_RUN: Final = re.compile(r"\d(?:[\s.\-/,]*\d)*")
_FORBIDDEN_TYPES: Final = frozenset({"password", "file", "hidden"})
_SECRET_ASSIGN: Final = re.compile(
    r"(?<!\w)(?:pass(?:word|wd|code|phrase)?|pwd|pin|secret|token|api[\s_\-]?key|парол\w*|"
    r"секрет\w*|токен\w*|пин)\s*[:=]"
)
_JWT: Final = re.compile(r"eyJ[\w-]{5,}\.[\w-]{5,}(?:\.[\w-]*)?")


def _has_card_number(text: str) -> bool:
    """Any window, separators removed, with a card prefix, length and Luhn sum (linear time)."""
    for run in _DIGIT_RUN.finditer(text):
        digits = [int(c) for c in run.group() if c.isdigit()]
        joined = "".join(map(str, digits))
        n = len(digits)
        if n < 13:
            continue
        plain = [[0], [0]]  # prefix sums of digits at even / odd indexes
        doubled = [[0], [0]]  # the same for the Luhn-doubled digits
        for i, d in enumerate(digits):
            for par in (0, 1):
                hit = i % 2 == par
                plain[par].append(plain[par][-1] + (d if hit else 0))
                doubled[par].append(
                    doubled[par][-1] + ((d * 2 - 9 if d > 4 else d * 2) if hit else 0)
                )
        for start in range(n - 12):
            sizes = [
                s for prefix, ok in _CARD_SHAPES if joined.startswith(prefix, start) for s in ok
            ]
            for end in (start + size for size in sizes if start + size <= n):
                q = (end - 1) % 2
                total = plain[q][end] - plain[q][start]
                total += doubled[1 - q][end] - doubled[1 - q][start]
                if total % 10 == 0:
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
    lowered = cleaned.casefold()
    variants = (lowered, lowered.translate(_TO_LATIN), lowered.translate(_TO_CYRILLIC))
    if (
        privacy_violation(text)
        or privacy_violation(cleaned)
        or _JWT.search(cleaned)
        or any(_SECRET_ASSIGN.search(v) for v in variants)
    ):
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
    if not _actions_same_site(el):
        return _v(RiskClass.DANGEROUS, Reason.CROSS_SITE_FORM)
    if _leaves_page(el) or _action_risky(el):
        return _v(RiskClass.DANGEROUS, Reason.RISKY_WORDING)
    name, home = local_identity()
    if text and privacy_violation(text, user_name=name, home=home):
        return _v(RiskClass.DANGEROUS, Reason.LOCAL_IDENTITY)
    if taint is None or taint.private:
        return _v(RiskClass.DANGEROUS, Reason.PRIVATE_DATA_READ)
    if not taint.only_read_on(_parse(el.page_url).hostport):
        return _v(RiskClass.DANGEROUS, Reason.CROSS_SITE_DATA)
    return _v(RiskClass.READ, Reason.SEARCH_FIELD)
