"""One test for "this element holds a secret", shared by policy, pictures, listings and tools.

It is the union of what the policy and the screen layer knew: a password flag or role, the
policy words (PIN, OTP, CVV, token, passw..., secret...) and the screen words (passcode, a bare
"code" in Russian) in the name or automation id. No Pillow is needed, so every layer can use it.

`is_secret` applies to roles that can hold a value (edit, combobox, document ...). A button that
is merely called "Password" is not a secret field, but the policy still treats its label as risky
through `secret_label`. A secret element is painted over in pictures, its value is blank in
listings, read-backs and results, and nothing is ever typed into it.

Ordinary labels stay ordinary: "Postal code" has no secret word; "Код города" has the word
"код" next to an ordinary qualifier and is not secret. Painting more is fine, refusing more is not.
"""

from __future__ import annotations

import re
from typing import Final

from deskpilot.adapters.browser_policy import label_matcher
from deskpilot.desktop.types import UiElement

VALUE_ROLES: Final = frozenset(
    {"edit", "document", "combobox", "textbox", "searchbox", "spinner", "custom", "dataitem"}
)
_POLICY_WORDS = label_matcher(
    exact=("pin", "otp", "totp", "mfa", "cvv", "cvc", "пин"),
    prefixes=("passw", "passc", "парол", "secret", "секрет", "token", "токен", "apikey"),
    with_browser_words=False,
)
_SCREEN_WORDS: Final = frozenset({"pin", "cvv", "cvc", "passcode", "код", "кода", "коде"})
_BARE_CODE: Final = frozenset({"код", "кода", "коде"})
_ORDINARY_CODE: Final = (  # "Код города", "Код страны": a code of a place or an item, not a secret
    "город", "страны", "стран", "регион", "област", "район", "почтов", "индекс", "телефон",
    "товар", "валют", "язык", "подраздел", "организац",
)  # fmt: skip
_WORD_SPLIT: Final = re.compile(r"(?<=[a-zа-я0-9])(?=[A-ZА-Я])|[^\w]+|_+")


def _screen_words(text: str) -> bool:
    words = [w.casefold() for w in _WORD_SPLIT.split(text) if w]
    for low in words:
        if low in _BARE_CODE:
            if not any(part in other for other in words for part in _ORDINARY_CODE):
                return True
        elif (
            low in _SCREEN_WORDS or low.startswith("парол") or "password" in low or "passwd" in low
        ):
            return True
    return False


def policy_label(el: UiElement) -> bool:
    """The policy words (PIN, token, password ...) in the name or id, whatever the role."""
    return any(_POLICY_WORDS(text) for text in (el.name, el.automation_id) if text)


def secret_label(el: UiElement) -> bool:
    """Policy or screen words in the name or automation id."""
    return policy_label(el) or any(
        _screen_words(text) for text in (el.name, el.automation_id) if text
    )


def is_secret(el: UiElement) -> bool:
    """A password field, or a value-holding element whose name or id says it is a secret."""
    if el.password or "password" in el.role.lower():
        return True
    return el.role.lower() in VALUE_ROLES and secret_label(el)
