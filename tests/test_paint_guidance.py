from test_desktop_tools import Rig

from deskpilot.agent.observe import render_observation
from deskpilot.agent.prompts import DESKTOP_GUIDANCE


def test_russian_eraser_actions_and_state_reach_model(tmp_path):
    rig = Rig(tmp_path, language="ru")
    wid, win = rig.open_app("Paint")
    rig.uia.add(win, "button", "Ластик", actions={"focus", "toggle"}, checked=False)
    rig.runtime.session.allow_clicks(win)
    result = rig.call("desktop.elements", window=wid)
    observation = render_observation(result.outcome, "obs_1")
    assert "Ластик" in observation
    assert "not-checked" in observation
    assert "[toggle]" in observation
    assert "separate capture consent" in observation
    assert "why_not_elements" in observation
    assert "upgrade=true" in observation


def test_paint_guidance_reaches_system_prompt_and_describes_consent():
    assert "Ластик" in DESKTOP_GUIDANCE and "Карандаш" in DESKTOP_GUIDANCE
    assert "not already checked" in DESKTOP_GUIDANCE
    assert "separate capture consent" in DESKTOP_GUIDANCE
    assert "desktop.set_text" in DESKTOP_GUIDANCE and "desktop.type" in DESKTOP_GUIDANCE
