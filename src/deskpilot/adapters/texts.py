"""Helpers for approval texts: untrusted values are cleaned, quoted and never silently cut."""

from __future__ import annotations

import re
import unicodedata
from typing import Final

from deskpilot.adapters.base import Lang, ToolError, tr
from deskpilot.limits import APPROVAL_SUMMARY_MAX

SUMMARY_LIMIT: Final = APPROVAL_SUMMARY_MAX  # ActionRequest.summary keeps up to this many
_BLANK: Final = ("Cc", "Cf", "Zl", "Zp", "Zs")


def one_line(text: str, limit: int, *, exact: bool = False) -> str:
    """One line of untrusted text: control, bidi and space-like characters become spaces.

    With `exact` nothing is merged or hidden: those characters show as `\\uXXXX` and every space
    in a run, at the start or at the end shows as U+2423, so two names that differ only in
    invisible characters or spacing never look alike. Only the end is cut, with an ellipsis.
    """
    if exact:
        flat = "".join(
            f"\\u{ord(c):04x}" if unicodedata.category(c) in _BLANK and c != " " else c
            for c in text
        )
        clean = re.sub(r"^ +| {2,}| +$", lambda m: "\u2423" * len(m.group(0)), flat)
    else:
        flat = "".join(" " if unicodedata.category(c) in _BLANK else c for c in text)
        clean = " ".join(flat.split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "\u2026"


def quote(text: str, limit: int = SUMMARY_LIMIT) -> str:
    """Untrusted text between guillemets: exact characters, no inner guillemets, bounded."""
    plain = one_line(text, limit, exact=True).replace("\u00ab", "'").replace("\u00bb", "'")
    return f"\u00ab{plain}\u00bb"


def fit(text: str) -> str:
    """The text as is, or a refusal: a stored approval text must never hide a value."""
    if len(text) > SUMMARY_LIMIT:
        raise ToolError("invalid_args", "too long to show in the approval; use shorter input")
    return text


def preview(text: str, lang: Lang, limit: int = 120) -> str:
    """Quoted start of a long text, with its length, for an approval."""
    more = "\u2026" if len(text) > limit else ""
    shown = quote(text[:limit] + more, limit + 1)
    return shown + tr(lang, f" ({len(text)} chars)", f" (символов: {len(text)})")
