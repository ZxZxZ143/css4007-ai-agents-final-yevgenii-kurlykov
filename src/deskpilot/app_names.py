"""Exact local aliases for common spoken application names."""

import re
import unicodedata

_ALIASES = {
    "Steam": ("steam", "steam.exe", "стим", "стима", "стиму"),
    "Discord": ("discord", "discord.exe", "дискорд", "дискорда", "дискорду"),
    "ChatGPT": ("chatgpt", "chatgpt.exe", "чат джипити", "чата джипи ти", "чат джипи ти"),
    "Google Chrome": (
        "google chrome",
        "chrome",
        "chrome.exe",
        "хром",
        "хрома",
        "хрому",
        "гугл хром",
    ),
    "Microsoft Edge": ("microsoft edge", "edge", "msedge.exe", "эдж", "эджа"),
    "Mozilla Firefox": ("mozilla firefox", "firefox", "firefox.exe", "фаерфокс", "фаерфокса"),
    "Notepad": ("notepad", "notepad.exe", "блокнот", "блокнота"),
    "Calculator": ("calculator", "calc.exe", "калькулятор", "калькулятора"),
}


def canonical_app(text: str) -> str | None:
    """Match a complete alias; never interpret paths or extra instructions."""
    text = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е").strip()
    text = re.sub(r"\s+", " ", text)
    for name, aliases in _ALIASES.items():
        if text in aliases:
            return name
    return None


def simple_launch(goal: str) -> str | None:
    """Recognize only a single explicit launch request."""
    match = re.fullmatch(
        r"\s*(?:открой|запусти|open|launch|start)\s+(?:окно\s+)?(.+?)[.!]?\s*",
        goal,
        re.IGNORECASE,
    )
    return canonical_app(match.group(1)) if match else None
