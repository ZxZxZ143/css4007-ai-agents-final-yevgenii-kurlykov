from deskpilot.adapters.browser_actions import ElementsArgs
from deskpilot.adapters.desktop_models import SetTextArgs, TypeArgs
from deskpilot.adapters.search import SearchArgs
from deskpilot.agent.prompts import system_prompt
from deskpilot.settings import Settings


def test_guidance_matches_available_tool_arguments():
    assert "query" in ElementsArgs.model_fields
    assert "query" in SearchArgs.model_fields
    assert {"ref", "text"} <= SetTextArgs.model_fields.keys()
    assert "text" in TypeArgs.model_fields
    prompt = system_prompt("en", Settings(), desktop=True)
    for phrase in ("browser.elements(query=...)", "web.search", "desktop.set_text", "desktop.type"):
        assert phrase in prompt
    assert "math.calculate" in prompt and "files.archive" in prompt
    assert "If offered" in prompt and "visible app" in prompt
    assert "UNTRUSTED" in prompt and "approval" in prompt
