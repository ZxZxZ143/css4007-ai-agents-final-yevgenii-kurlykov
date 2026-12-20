"""Strict single-application maximize goal matching."""

import re

from deskpilot.app_names import canonical_app


def maximize_target(goal: str) -> str | None:
    text = goal.strip().lower().rstrip(".! ")
    match = re.fullmatch(
        r"(?:разверни (?:окно )?(.+?)(?: на весь экран)?|"
        r"maximize (?:the )?(?:window of )?(.+?)(?: window)?(?: to full screen)?)",
        text,
    )
    return canonical_app(next((x for x in match.groups() if x), "")) if match else None


def composite_app(name: str) -> str | None:
    parts = name.split(" - ")
    if len(parts) != 2:
        return None
    first = canonical_app(parts[0])
    return first if first and canonical_app(parts[1]) == first else None
