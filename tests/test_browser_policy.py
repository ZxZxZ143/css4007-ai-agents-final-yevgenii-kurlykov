"""Browser action policy: table-driven, offline, adversarial."""

from __future__ import annotations

import pytest

from deskpilot.adapters import browser_policy as bp
from deskpilot.adapters.browser_policy import (
    ElementInfo,
    WebTaint,
    classify_click,
    classify_link,
    classify_select,
    classify_type,
    classify_url,
    normalize_url,
)
from deskpilot.policy.types import RiskClass

READ, DANGEROUS, FORBIDDEN = RiskClass.READ, RiskClass.DANGEROUS, RiskClass.FORBIDDEN
PAGE = "https://shop.example.com/catalog"


def el(**kw: object) -> ElementInfo:
    kw.setdefault("page_url", PAGE)
    return ElementInfo(**kw)  # type: ignore[arg-type]


def search_box(**kw: object) -> ElementInfo:
    base: dict[str, object] = {"tag": "input", "type": "search", "name_attr": "q"}
    return el(**{**base, **kw})


# ---- clicks --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "info",
    [
        el(tag="summary", text="More details"),
        el(tag="summary", text="Подробнее"),
        el(tag="div", role="tab", text="Reviews"),
        el(tag="div", role="Tab presentation", text="Отзывы"),
        el(tag="button", aria_expanded="false", text="Menu"),
        el(tag="button", aria_haspopup="true", text="Language"),
        el(tag="a", href="#", aria_haspopup="menu", text="Account menu"),
        el(tag="button", aria_expanded="true", in_form=True, form_method="get", type="button"),
        el(tag="button", aria_expanded="false", form_method="GET", in_form=False),
    ],
)
def test_click_read(info: ElementInfo) -> None:
    assert classify_click(info).risk is READ


@pytest.mark.parametrize(
    "info",
    [
        el(),
        el(tag="button", text="Click me"),
        el(tag="button", type="submit", text="Search"),
        el(tag="input", type="submit"),
        el(tag="input", type="image"),
        el(tag="input", type="checkbox", aria_expanded="false"),
        el(tag="input", type="radio"),
        el(tag="button", role="switch", aria_expanded="true"),
        el(tag="button", role="checkbox", aria_expanded="false"),
        el(tag="button", aria_pressed="false", aria_expanded="false"),
        el(tag="button", aria_expanded="false", in_form=True),  # default type is submit
        el(tag="button", aria_expanded="false", in_form=True, type="submit"),
        el(tag="button", aria_expanded="false", in_form=True, form_method="post", type="button"),
        el(tag="button", aria_expanded="false", form_method="dialog"),
        el(tag="summary", in_form=True, form_method="POST"),
        el(tag="summary", type="submit"),
        el(tag="a", href="https://evil.example/x", aria_haspopup="true"),
        el(tag="a", href="javascript:void(0)", aria_haspopup="true"),
        el(tag="a", href="/account", role="tab"),
        el(tag="button", aria_haspopup="false", text="Plain"),
        el(tag="button", aria_expanded="maybe"),
        el(tag="a", href="https://example.com", text="Read more"),
    ],
)
def test_click_default_approval(info: ElementInfo) -> None:
    assert classify_click(info).risk is DANGEROUS


RISKY_LABELS = [
    "Send", "Submit", "Post", "Publish", "Buy now", "Pay", "Order", "Checkout", "Delete",
    "Remove", "Unsubscribe", "Log out", "Sign out", "Confirm", "Accept", "Approve", "Allow",
    "Grant access", "Transfer", "Invite", "Share",
    "Отправить", "Отправь", "Отправка", "Опубликовать", "Купить", "Оплатить", "Заказать",
    "Оформить заказ", "Удалить", "Удаление", "Отписаться", "Выйти", "Выход", "Подтвердить",
    "Принять", "Согласен", "Разрешить", "Одобрить", "Перевести", "Перевод", "Пригласить",
    "Поделиться",
    "S e n d", "l o g  o u t", "LOG-OUT", "s.i.g.n   o.u.t", "dE\tLeTe",
    "S\u0435nd",  # Cyrillic e
    "\u0405ubmit",  # Cyrillic S
    "D\u0435l\u0435t\u0435",  # Cyrillic e
    "P\u0430y",  # Cyrillic a
    "\u041erder",  # Cyrillic O
    "Отпр\u0061вить",  # Latin a in a Russian word
    "Уд\u0061лить",  # Latin a
    "П\u006fдтвердить",  # Latin o
    "Se\u200bnd",  # zero-width space
    "Del\u00adete",  # soft hyphen
    "De\u2060lete",  # word joiner
    "\uff24\uff45\uff4c\uff45\uff54\uff45",  # full-width
    "Se\u0301nd",  # combining mark
    "Se\x00nd",  # NUL
    "\uff33\uff25\uff2e\uff24",
]  # fmt: skip


@pytest.mark.parametrize("label", RISKY_LABELS)
@pytest.mark.parametrize("field", ["label", "text", "name_attr", "id_attr"])
def test_click_exemptions_lose_to_risky_wording(label: str, field: str) -> None:
    toggle = el(tag="button", aria_expanded="false", **{field: label})
    assert classify_click(toggle).risk is DANGEROUS
    assert classify_click(el(tag="summary", **{field: label})).risk is DANGEROUS
    assert classify_click(el(tag="div", role="tab", **{field: label})).risk is DANGEROUS


def test_click_toggle_with_risky_fragment_href() -> None:
    info = el(tag="a", href="#logout", aria_haspopup="true", text="Menu")
    assert classify_click(info).risk is DANGEROUS


def test_click_overlong_fields_are_never_harmless() -> None:
    assert classify_click(el(tag="summary", text="a" * 6000)).risk is DANGEROUS


# ---- links ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "href"),
    [
        ("How to delete a branch", "https://shop.example.com/blog/how-to-delete-a-branch"),
        ("How to delete a branch", "/docs/git/branches"),
        ("Как удалить ветку в git", "/blog/kak-udalit-vetku"),
        ("Why people unsubscribe from newsletters", "/articles/2024/why-people-unsubscribe-often"),
        ("Pricing", "https://other.example.org/pricing?plan=pro&ref=home"),
        ("Docs", "/docs/pip/install#windows"),
        ("Next", "#section-2"),
        ("", "/en/wiki/Main_Page"),
        ("Article 12", "/post/12"),
        ("Article", "/orders-explained-in-five-minutes"),
        ("Search results", "/search?q=delete+account"),
        ("Python", "http://python.org/"),
        ("Привет", "/ru/статья/как-оплатить-налоги-онлайн"),
    ],
)
def test_link_read(text: str, href: str) -> None:
    assert classify_link(text, href, PAGE).risk is READ


@pytest.mark.parametrize(
    ("text", "href"),
    [
        ("Account", "/account/delete"),
        ("Account", "/account/delete/12345"),
        ("Settings", "/settings?action=unsubscribe"),
        ("Home", "/logout"),
        ("Home", "/LogOut.php"),
        ("Home", "/user/signout"),
        ("Home", "/sign-out"),
        ("Home", "/log%6Fut"),
        ("Home", "/%252e/logout"),
        ("Home", "/l/o/g/o/u/t"),
        ("Home", "/a/b/../logout"),
        ("Home", "/checkout"),
        ("Home", "/cart/pay"),
        ("Home", "/выход"),
        ("Home", "/profile?do=delete"),
        ("Home", "/profile?do=post"),
        ("Home", "/x?logout=1"),
        ("Home", "/x?next=/logout"),
        ("Home", "/x?a=1&confirm=yes"),
        ("Home", "/app#/logout"),
        ("Home", "/подтвердить-заказ"),
        ("Log out", "/x"),
        ("Delete account", "/x"),
        ("Unsubscribe", "/x"),
        ("Удалить аккаунт", "/x"),
        ("Выйти из аккаунта", "/x"),
        ("l o g o u t", "/x"),
        ("D e l e t e   a c c o u n t", "/x"),
        ("D\u0435lete", "/x"),
        ("Share", "/x"),
        ("Buy", "/x"),
    ],
)
def test_link_risky_wording(text: str, href: str) -> None:
    assert classify_link(text, href, PAGE).risk is DANGEROUS


@pytest.mark.parametrize(
    "href",
    [
        "javascript:alert(1)",
        "JaVaScRiPt:alert(1)",
        "java\tscript:alert(1)",
        "java\nscript:alert(1)",
        " javascript:alert(1)",
        "\u200bjavascript:alert(1)",
        "data:text/html,<script>1</script>",
        "file:///C:/Windows/win.ini",
        "mailto:a@b.c",
        "tel:+123",
        "ftp://example.com/x",
        "vbscript:x",
        "blob:https://example.com/uuid",
        "about:blank",
        "https://user:pw@example.com/",
        "https://example.com@evil.example/",
        "//user@evil.example/",
    ],
)
def test_link_forbidden(href: str) -> None:
    assert classify_link("click", href, PAGE).risk is FORBIDDEN


@pytest.mark.parametrize(
    "href",
    ["", None, "   ", "http://", "https://exa mple.com/", "https://a.com\\@evil.com", "\\\\x"],
)
def test_link_malformed(href: str | None) -> None:
    assert classify_link("t", href, PAGE).risk is DANGEROUS


def test_link_bad_page_url_and_text() -> None:
    assert classify_link("t", "/x", "").risk is DANGEROUS
    assert classify_link("t", "/x", "not a url").risk is DANGEROUS
    assert classify_link(None, "/x", PAGE).risk is READ
    assert classify_link(42, "/x", PAGE).risk is DANGEROUS  # type: ignore[arg-type]


def test_link_with_taint_applies_egress_rule() -> None:
    taint = WebTaint()
    taint.note_private()
    assert classify_link("Docs", "/docs", PAGE, taint).risk is DANGEROUS
    taint.note_urls(["https://shop.example.com/docs"])
    assert classify_link("Docs", "/docs", PAGE, taint).risk is READ
    assert classify_link("Docs", "/docs", PAGE, WebTaint()).risk is READ


# ---- URL normalisation ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "norm"),
    [
        ("HTTPS://Example.COM", "https://example.com/"),
        ("https://example.com:443/", "https://example.com/"),
        ("http://example.com:80/a", "http://example.com/a"),
        ("http://example.com:443/", "http://example.com:443/"),
        ("https://example.com./", "https://example.com/"),
        ("https://b\u00fccher.de/", "https://xn--bcher-kva.de/"),
        ("https://B\u00dcCHER.de/\u00fc", "https://xn--bcher-kva.de/%C3%BC"),
        ("https://example.com/%7Euser/%41", "https://example.com/~user/A"),
        ("https://example.com/a%2fb", "https://example.com/a%2Fb"),
        ("https://example.com/a/./b/../c", "https://example.com/a/c"),
        ("https://example.com/a/%2e%2e/b", "https://example.com/b"),
        ("https://example.com/a/..", "https://example.com/"),
        ("https://example.com/../../x", "https://example.com/x"),
        ("https://example.com/a/.", "https://example.com/a/"),
        ("https://example.com//a", "https://example.com//a"),
        ("https://example.com/?q=%7e&x=a+b", "https://example.com/?q=~&x=a+b"),
        ("https://example.com/?", "https://example.com/?"),
        ("https://example.com/#", "https://example.com/#"),
        ("https://example.com/p?a=b#frag", "https://example.com/p?a=b#frag"),
        ("https://[::1]:8080/", "https://[::1]:8080/"),
        ("https://[0:0:0:0:0:0:0:1]/", "https://[::1]/"),
        ("https://127.0.0.1/", "https://127.0.0.1/"),
    ],
)
def test_normalize_url(raw: str, norm: str) -> None:
    assert normalize_url(raw) == norm


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "example.com",
        "//example.com/",
        "https:example.com",
        "https:/example.com",
        "https://",
        "https://example.com:99999/",
        "https://example.com:0/",
        "https://example.com:abc/",
        "https://exa%6Dple.com/",
        "https://example.com/%zz",
        "https://example.com/%",
        "https://example.com/a b",
        "https://example.com/a\tb",
        "https://example.com/a\\b",
        "https://example.com/\x00",
        "https://example.com/\u200b",
        "https://example.com/\ud800",
        "https://a..com/",
        "https://.example.com/",
        "https://127.1/",
        "https://2130706433/",
        "https://0x7f.0.0.1/",
        "https://010.1.1.1/",
        "https://[::1%25eth0]/",
        "https://[fe80::1%eth0]/",
        "https://[::1/",
        "https://exa_mple$.com/",
        "https://" + "a" * 64 + ".com/",
        "https://example.com/" + "a" * 3000,
        "javascript:alert(1)",
        "file:///etc/passwd",
        "https://user@example.com/",
        "https://:pw@example.com/",
        None,
        42,
    ],
)
def test_normalize_url_rejects(raw: object) -> None:
    assert normalize_url(raw) is None  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("https://example.com/a", "https://example.com/A"),
        ("https://example.com/a", "http://example.com/a"),
        ("https://example.com/a", "https://www.example.com/a"),
        ("https://example.com/a", "https://example.com:8443/a"),
        ("https://example.com/a?x=1", "https://example.com/a?x=2"),
        ("https://example.com/a?x=1", "https://example.com/a?X=1"),
        ("https://example.com/a?x=1&y=2", "https://example.com/a?y=2&x=1"),
        ("https://example.com/a", "https://example.com/a/"),
        ("https://example.com/a", "https://example.com/a#x"),
        ("https://example.com/a", "https://example.com/a?"),
        ("https://example.com/a%2Fb", "https://example.com/a/b"),
        ("https://example.com/a%20b", "https://example.com/a+b"),
        ("https://example.com/a+b", "https://example.com/a%2Bb"),
        ("https://example.com/", "https://example.com//"),
        ("https://example.com/", "https://example.org/"),
        ("https://\u0430pple.com/", "https://apple.com/"),  # Cyrillic a
        ("https://example.com/", "https://example.com.evil.example/"),
        ("https://[::1]/", "https://[::2]/"),
    ],
)
def test_distinct_destinations_never_compare_equal(a: str, b: str) -> None:
    assert normalize_url(a) != normalize_url(b)


# ---- classify_url and the egress rule ------------------------------------------------------

GOAL = "https://docs.example.org/guide"


def tainted(*, private: bool = False, page: str | None = "docs.example.org") -> WebTaint:
    taint = WebTaint()
    taint.note_urls([GOAL, "https://results.example.net/a?x=1"])
    if private:
        taint.note_private()
    if page:
        taint.note_page(page)
    return taint


def test_url_observed_is_read_even_when_tainted() -> None:
    taint = tainted(private=True)
    assert classify_url("HTTPS://DOCS.example.org:443/guide", taint).risk is READ
    assert classify_url("https://results.example.net/a?x=1", taint).risk is READ


def test_url_clean_run_is_read() -> None:
    assert classify_url("https://anything.example.com/x?y=1#z", WebTaint()).risk is READ
    only_urls = WebTaint()
    only_urls.note_urls([GOAL])
    assert classify_url("https://anything.example.com/x", only_urls).risk is READ


def test_url_after_page_or_private_read_needs_approval() -> None:
    after_page = WebTaint()
    after_page.note_page("docs.example.org")
    private = WebTaint()
    private.note_private()
    for taint in (after_page, private):
        assert classify_url("https://anything.example.com/", taint).risk is DANGEROUS


@pytest.mark.parametrize(
    "url",
    [
        "https://docs.example.org/guide?q=secret",  # query exfiltration
        "https://docs.example.org/guide/secret",  # path exfiltration
        "https://docs.example.org/guide#secret",  # fragment exfiltration
        "https://docs.example.org/guide?",
        "https://docs.example.org/other",
        "https://docs.example.org/#secret",
        "https://docs.example.org/?q=1",
        "https://docs.example.org//",
        "https://secret-data.docs.example.org/",  # data in a subdomain label
        "https://c2VjcmV0.docs.example.org/",
        "https://secret.example.org/",
        "https://docs.example.org.evil.example/",
        "https://docs.example.org:8443/",  # another origin
        "http://docs.example.org/",  # downgrade is not the observed https origin
        "https://evil.example/",
        "https://results.example.net/a",
        "https://results.example.net/a?x=2",
    ],
)
def test_url_exfiltration_after_private_read(url: str) -> None:
    assert classify_url(url, tainted(private=True)).risk is DANGEROUS


def test_url_bare_origin_of_observed_host_is_read() -> None:
    taint = tainted(private=True)
    assert classify_url("https://docs.example.org", taint).risk is READ
    assert classify_url("https://docs.example.org/", taint).risk is READ
    assert classify_url("https://DOCS.example.org:443/", taint).risk is READ
    assert classify_url("https://results.example.net/", taint).risk is READ


def test_url_bare_origin_needs_https_and_observed_host() -> None:
    taint = WebTaint()
    taint.note_urls(["http://plain.example.org/x", "https://tls.example.org/x"])
    taint.note_private()
    assert classify_url("http://plain.example.org/", taint).risk is DANGEROUS
    assert classify_url("https://tls.example.org/", taint).risk is READ
    assert classify_url("https://tls.example.org:444/", taint).risk is DANGEROUS


def test_url_forbidden_and_malformed() -> None:
    clean = WebTaint()
    assert classify_url("https://user:pw@example.com/", clean).risk is FORBIDDEN
    assert classify_url("https://example.com@evil.example/", clean).risk is FORBIDDEN
    assert classify_url("javascript:alert(1)", clean).risk is FORBIDDEN
    assert classify_url("file:///C:/x", clean).risk is FORBIDDEN
    for bad in ("", "x", "https://", "https://a b/", "https://[::1/", None, 7):
        assert classify_url(bad, clean).risk is DANGEROUS  # type: ignore[arg-type]
    assert classify_url("https://example.com/", None).risk is DANGEROUS


def test_note_urls_ignores_garbage_and_is_bounded() -> None:
    taint = WebTaint()
    taint.note_urls(["", "javascript:x", "https://u:p@a.com/", "bad url", "https://ok.example/"])
    taint.note_private()
    assert classify_url("https://ok.example/", taint).risk is READ
    assert classify_url("https://a.com/", taint).risk is DANGEROUS
    big = WebTaint()
    big.note_urls(f"https://h{i}.example/" for i in range(bp._MAX_OBSERVED + 50))
    big.note_private()
    assert classify_url(f"https://h{bp._MAX_OBSERVED + 10}.example/", big).risk is DANGEROUS


def test_note_page_with_unparsable_host_blocks_search() -> None:
    taint = WebTaint()
    taint.note_page("not a host")
    assert classify_type(search_box(), "cats", False, taint).risk is DANGEROUS


# ---- typing --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "info",
    [
        el(tag="input", type="password"),
        el(tag="input", type="PASSWORD "),
        el(tag="input", type="text", autocomplete="current-password"),
        el(tag="input", type="text", autocomplete="new-password"),
        el(tag="input", type="text", autocomplete="cc-number"),
        el(tag="input", type="text", autocomplete="off cc-csc"),
        el(tag="input", type="text", autocomplete="one-time-code"),
        el(tag="input", name_attr="user_password"),
        el(tag="input", name_attr="pwd"),
        el(tag="input", id_attr="loginPassword"),
        el(tag="input", label="Enter your PIN"),
        el(tag="input", id_attr="userPin"),
        el(tag="input", placeholder="PIN code"),
        el(tag="input", name_attr="cvv"),
        el(tag="input", name_attr="cvc2"),
        el(tag="input", label="CVV/CVC"),
        el(tag="input", placeholder="Card number"),
        el(tag="input", name_attr="cardNumber"),
        el(tag="input", name_attr="credit-card"),
        el(tag="input", label="One-time code"),
        el(tag="input", label="Verification code"),
        el(tag="input", name_attr="otp"),
        el(tag="input", label="Passport number"),
        el(tag="input", label="API key"),
        el(tag="input", label="Пароль"),
        el(tag="input", placeholder="Введите пароль"),
        el(tag="input", name_attr="пароль"),
        el(tag="input", label="ПИН-код"),
        el(tag="input", label="Пин"),
        el(tag="input", label="CVV код"),
        el(tag="input", label="Номер карты"),
        el(tag="input", label="Код из СМС"),
        el(tag="input", label="Одноразовый код"),
        el(tag="input", label="Код подтверждения"),
        el(tag="input", label="Серия и номер паспорта"),
        el(tag="input", label="P\u0430ssword"),  # Cyrillic a
        el(tag="input", label="Пар\u006fль"),  # Latin o
        el(tag="input", label="Pass\u200bword"),
        el(tag="input", label="P a s s w o r d"),
        el(tag="input", label="\uff30\uff29\uff2e"),
        el(tag="input", type="file"),
        el(tag="input", type="hidden"),
        el(tag="input", type="search", name_attr="q", label="Password"),
        el(tag="input", label="x" * 6000),
    ],
)
def test_type_forbidden_fields(info: ElementInfo) -> None:
    assert classify_type(info, "hello", False, WebTaint()).risk is FORBIDDEN


@pytest.mark.parametrize(
    "text",
    [
        "sk-abcdefghijklmnop",
        "tvly-abcdefghijklmnop",
        "ghp_abcdefghijklmnop",
        "-----BEGIN PRIVATE KEY-----",
        "0123456789abcdef0123456789abcdef",
        "C:\\Users\\me\\secret.txt",
        "%USERPROFILE%",
        "AbCdEf0123456789AbCdEf0123456789AbC",
        "sk-\u200babcdefghijklmnop",
        "4111111111111111",
        "4111 1111 1111 1111",
        "4111-1111-1111-1111",
        "карта 5500 0000 0000 0004 срок",
        "378282246310005",
        "4111" + "\uff11" * 12,
        "x" * 20_001,
    ],
)
def test_type_forbidden_text(text: str) -> None:
    assert classify_type(search_box(), text, False, WebTaint()).risk is FORBIDDEN


def test_type_non_card_numbers_are_fine() -> None:
    clean = WebTaint()
    for text in ("4111111111111112", "1234567890", "2024 12 12", "iphone 15 pro 256"):
        assert classify_type(search_box(), text, False, clean).risk is READ


@pytest.mark.parametrize(
    "info",
    [
        search_box(),
        search_box(type="", tag="input", name_attr="", form_role="search"),
        el(tag="div", role="searchbox", contenteditable="true"),
        el(tag="input", type="text", role="searchbox"),
        el(tag="input", type="text", name_attr="q", in_form=True, form_method="get"),
        el(tag="input", type="text", id_attr="Query", in_form=True),
        el(tag="input", type="text", name_attr="S", in_form=True, form_method="GET"),
        el(tag="input", type="text", name_attr="text", in_form=True),
        el(tag="input", type="text", name_attr="k", in_form=True),
        search_box(in_form=True, form_method="get", form_action="/search"),
        search_box(in_form=True, form_action="https://shop.example.com/find"),
    ],
)
def test_type_search_read(info: ElementInfo) -> None:
    assert classify_type(info, "usb cable", True, WebTaint()).risk is READ


@pytest.mark.parametrize(
    "info",
    [
        el(tag="input", type="text"),
        el(tag="input", type="text", name_attr="comment", in_form=True),
        el(tag="input", type="text", name_attr="q"),  # not inside a form
        el(tag="input", type="email", name_attr="q", in_form=True),
        el(tag="textarea", name_attr="q", in_form=True),
        el(tag="textarea", type="search"),
        el(tag="input", type="number", name_attr="q", in_form=True),
        el(tag="input", type="text", name_attr="query", in_form=True, form_method="post"),
        search_box(in_form=True, form_method="post"),
        search_box(form_method="POST"),
        el(tag="input", type="text", role="searchbox", form_method="post"),
        el(tag="input", type="text", form_role="search", form_method="post"),
        search_box(form_method="dialog"),
        search_box(disabled=True),
        search_box(in_form=True, form_action="https://evil.example/collect"),
        search_box(in_form=True, form_action="//evil.example/collect"),
        search_box(in_form=True, form_action="javascript:steal()"),
        search_box(in_form=True, form_action="https://shop.example.com.evil.example/"),
        search_box(page_url=""),
        search_box(page_url="not a url"),
        el(tag="div", contenteditable="true"),
        el(tag="input", type="tel", name_attr="s", in_form=True),
        el(tag="input", type="text", name_attr="q_extra", in_form=True),
    ],
)
def test_type_not_search_is_dangerous(info: ElementInfo) -> None:
    assert classify_type(info, "usb cable", False, WebTaint()).risk is DANGEROUS


@pytest.mark.parametrize(
    "text",
    [
        ("lorem " * 40)[:201],
        "line1\nline2",
        "a\rb",
        "a\tb",
        "a\u2028b",
        "a\x00b",
        "a\u200bb",
        "a\ud800b",
    ],
)
def test_type_search_text_shape(text: str) -> None:
    assert classify_type(search_box(), text, False, WebTaint()).risk is DANGEROUS


def test_type_search_text_limits() -> None:
    assert classify_type(search_box(), ("lorem " * 40)[:200], False, WebTaint()).risk is READ
    assert classify_type(search_box(), "", False, WebTaint()).risk is READ
    assert classify_type(search_box(), "привет мир", False, WebTaint()).risk is READ
    assert classify_type(search_box(), None, False, WebTaint()).risk is DANGEROUS  # type: ignore[arg-type]


def test_type_egress_rule() -> None:
    box = search_box()
    assert classify_type(box, "cats", False, None).risk is DANGEROUS
    assert classify_type(box, "cats", False, WebTaint()).risk is READ

    own_site = WebTaint()
    own_site.note_page("shop.example.com")
    own_site.note_page("https://shop.example.com/other/page?x=1")
    assert classify_type(box, "cats", False, own_site).risk is READ

    other_site = WebTaint()
    other_site.note_page("news.example.com")
    assert classify_type(box, "cats", False, other_site).risk is DANGEROUS

    sibling = WebTaint()
    sibling.note_page("shop.example.com")
    sibling.note_page("www.shop.example.com")
    assert classify_type(box, "cats", False, sibling).risk is DANGEROUS

    port = WebTaint()
    port.note_page("shop.example.com:8443")
    assert classify_type(box, "cats", False, port).risk is DANGEROUS

    private = WebTaint()
    private.note_private()
    assert classify_type(box, "cats", False, private).risk is DANGEROUS
    private.note_page("shop.example.com")
    assert classify_type(box, "cats", False, private).risk is DANGEROUS


def test_type_local_identity_is_never_free(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bp, "local_identity", lambda: ("alice", "C:/Users/alice"))
    assert classify_type(search_box(), "alice dotfiles", False, WebTaint()).risk is DANGEROUS
    assert classify_type(search_box(), "alicea", False, WebTaint()).risk is READ


def test_type_anything_else_is_dangerous() -> None:
    plain = el(tag="textarea", name_attr="message")
    assert classify_type(plain, "hello there", True, WebTaint()).risk is DANGEROUS
    assert classify_type(plain, "", False, WebTaint()).risk is DANGEROUS


# ---- select --------------------------------------------------------------------------------


def test_select() -> None:
    ok = el(tag="select", in_form=True, form_method="get", label="Sort by")
    assert classify_select(ok).risk is READ
    assert classify_select(el(tag="select", in_form=True, label="Сортировка")).risk is READ
    for bad in (
        el(tag="select", label="Sort by"),  # no form
        el(tag="select", in_form=True, form_method="post"),
        el(tag="select", in_form=True, disabled=True),
        el(tag="select", in_form=True, form_action="https://evil.example/"),
        el(tag="select", in_form=True, label="Delete which?"),
        el(tag="select", in_form=True, name_attr="Подтвердить"),
        el(tag="div", in_form=True),
        el(),
    ):
        assert classify_select(bad).risk is DANGEROUS


# ---- hostile input -------------------------------------------------------------------------

HOSTILE = [
    "",
    " ",
    "\x00" * 100,
    "a" * 1_000_000,
    "\ud800",
    "\udfff" * 10,
    "\U0001f600" * 5000,
    "%" * 10_000,
    "https://" + "a." * 5000 + "com/",
    "/" * 100_000,
    "https://example.com/" + "../" * 100_000,
    "([a-z]+)+$" * 100,
    "\u202e" * 5000,
    "<" * 100_000,
]


@pytest.mark.parametrize("junk", HOSTILE)
def test_no_function_raises_on_hostile_input(junk: str) -> None:
    taint = WebTaint()
    taint.note_urls([junk, GOAL])
    taint.note_page(junk)
    info = ElementInfo(
        tag=junk, role=junk, type=junk, name_attr=junk, id_attr=junk, autocomplete=junk,
        label=junk, text=junk, placeholder=junk, href=junk, target=junk, form_method=junk,
        form_action=junk, form_role=junk, in_form=True, aria_expanded=junk, aria_haspopup=junk,
        aria_pressed=junk, contenteditable=junk, disabled=False, page_url=junk,
    )  # fmt: skip
    verdicts = [
        classify_click(info),
        classify_select(info),
        classify_type(info, junk, True, taint),
        classify_type(search_box(), junk, True, taint),
        classify_link(junk, junk, junk, taint),
        classify_url(junk, taint),
        classify_url(junk, None),
    ]
    assert all(v.risk is not READ for v in verdicts)
    classify_link(junk, junk, PAGE)  # a plain relative path may legitimately be READ


def test_none_like_and_wrong_types_are_not_read() -> None:
    assert classify_click(None).risk is DANGEROUS  # type: ignore[arg-type]
    assert classify_select(None).risk is DANGEROUS  # type: ignore[arg-type]
    assert classify_type(None, "x", False, WebTaint()).risk is DANGEROUS  # type: ignore[arg-type]
    assert classify_click(ElementInfo(tag=5, role=None)).risk is DANGEROUS  # type: ignore[arg-type]
    assert classify_click(ElementInfo(tag="summary", text=5)).risk is DANGEROUS  # type: ignore[arg-type]
    assert classify_url(None, WebTaint()).risk is DANGEROUS  # type: ignore[arg-type]
    assert classify_link(None, None, None, None).risk is DANGEROUS  # type: ignore[arg-type]


def test_truncation_never_makes_a_verdict_more_permissive() -> None:
    risky_at_end = "a" * 5000 + " delete"
    assert classify_click(el(tag="summary", text=risky_at_end)).risk is DANGEROUS
    secret_at_end = "x" * 5000 + " password"
    secret = el(tag="input", label=secret_at_end)
    assert classify_type(secret, "q", False, WebTaint()).risk is FORBIDDEN
    card_at_end = "a" * 10_000 + " 4111111111111111"
    assert classify_type(search_box(), card_at_end, False, WebTaint()).risk is FORBIDDEN


def test_reason_codes_are_fixed_strings() -> None:
    verdict = classify_click(el(tag="summary", text="Delete"))
    assert verdict.reason is bp.Reason.RISKY_WORDING
    assert verdict.reason.value == "risky_wording"
