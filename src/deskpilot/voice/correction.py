"""Narrow corrections for complete spoken goals; never used for answers."""

import re


def correct_goal(text: str) -> tuple[str, bool]:
    """Return corrected goal and whether the user must submit it explicitly."""
    normalized = " ".join(text.casefold().replace("ё", "е").split())
    if re.fullmatch(r"сверни активный айфон[.!?]*", normalized):
        return "сверни активное окно", True
    if re.fullmatch(r"раскрой окно чата джипити[.!?]*", normalized):
        return "разверни окно ChatGPT", True
    match = re.fullmatch(r"(сверни|разверни|закрой|покажи) окно чат джипити([.!?]*)", normalized)
    if match:
        return f"{match.group(1)} окно ChatGPT{match.group(2)}", True
    match = re.fullmatch(r"(сверни|разверни) активное окошко([.!?]*)", normalized)
    if match:
        return f"{match.group(1)} активное окно{match.group(2)}", False
    return text, False
