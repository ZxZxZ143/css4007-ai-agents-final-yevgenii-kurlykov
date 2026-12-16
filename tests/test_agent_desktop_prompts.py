"""Desktop guidance in the system prompt: only with desktop tools, short."""

from __future__ import annotations

from pathlib import Path

from deskpilot.agent.prompts import DESKTOP_GUIDANCE, system_prompt
from deskpilot.settings import Settings


def test_guidance_only_when_desktop_tools_exist(tmp_path: Path) -> None:
    cfg = Settings(allowed_roots=(tmp_path,), language="en")
    with_it = system_prompt("en", cfg, desktop=True)
    assert DESKTOP_GUIDANCE in with_it
    assert DESKTOP_GUIDANCE not in system_prompt("en", cfg)
    assert DESKTOP_GUIDANCE not in system_prompt("ru", cfg, dialog=True)
    assert DESKTOP_GUIDANCE in system_prompt("ru", cfg, dialog=True, desktop=True)


def test_guidance_is_short_and_covers_the_ladder() -> None:
    assert len(DESKTOP_GUIDANCE) <= 1200
    for word in (
        "ready tool",
        "desktop.elements",
        "desktop.look",
        "ONE action",
        "mark numbers",
        "passwords",
        "data",
        "take over",
        "could not be checked",
        "websites",
    ):
        assert word in DESKTOP_GUIDANCE
