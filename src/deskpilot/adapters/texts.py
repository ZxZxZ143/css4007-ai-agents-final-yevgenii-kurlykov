"""Helpers for approval texts: untrusted values are cleaned, quoted and never silently cut."""

from __future__ import annotations

import unicodedata
from typing import Final

from deskpilot.adapters.base import Lang, ToolError, tr

SUMMARY_LIMIT: Final = 500  # ActionRequest.summary is stored up to this many characters
_BLANK: Final = ("Cc", "Cf", "Zl", "Zp", "Zs")


def one_line(text: str, limit: int) -> str:
    """One line of untrusted text: control, bidi and space-like characters become spaces."""
    flat = "".join(" " if unicodedata.category(c) in _BLANK else c for c in text)
    clean = " ".join(flat.split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "\u2026"


def quote(text: str, limit: int = SUMMARY_LIMIT) -> str:
    """Untrusted text between guillemets: one line, no inner guillemets, bounded."""
    plain = one_line(text, limit).replace("\u00ab", "'").replace("\u00bb", "'")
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
