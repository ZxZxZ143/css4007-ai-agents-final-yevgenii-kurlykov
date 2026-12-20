import pytest
from test_desktop_tools import Rig, box

from deskpilot.adapters import ToolError
from deskpilot.agent.observe import render_observation
from deskpilot.desktop.types import DesktopError


def test_empty_and_populated_strategy_reaches_observation(tmp_path):
    rig = Rig(tmp_path)
    wid, win = rig.open_app()
    rig.allow(wid)
    result = rig.call("desktop.elements", window=wid)
    assert "desktop.look" in render_observation(result.outcome, "obs_1")
    for i in range(6):
        rig.uia.add(win, "button", f"Button {i}", actions={"invoke"}, rect=box(i))
    result = rig.call("desktop.elements", window=wid)
    assert "refs first" in render_observation(result.outcome, "obs_2")


def test_limited_picture_requires_consent_and_no_keys(tmp_path):
    rig = Rig(tmp_path)
    wid, win = rig.open_app()
    rig.runtime.session.allow_clicks(win)
    result = rig.call("desktop.elements", window=wid)
    strategy = result.data["strategy"]
    assert "Limited permission" in strategy and "separate capture consent" in strategy
    assert "desktop.look" in strategy and "desktop.key" not in strategy


def test_failed_uia_does_not_suggest_picture(tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    wid, _ = rig.open_app()
    rig.allow(wid)

    def fail(_win):
        raise DesktopError("transient", "secret")

    monkeypatch.setattr(rig.uia, "snapshot", fail)
    result = rig.call("desktop.elements", window=wid)
    text = render_observation(result.outcome, "obs_1")
    assert "ask the user" in text and "successful UI read" in text
    assert "secret" not in text


def test_missing_mark_suggests_fresh_refs(tmp_path):
    rig = Rig(tmp_path)
    wid, _ = rig.open_app()
    rig.allow(wid)
    rig.call("desktop.elements", window=wid)
    shot = rig.call("desktop.look", window=wid).data["shot_id"]
    with pytest.raises(ToolError, match="desktop.elements"):
        rig.call("desktop.click", shot_id=shot, mark=1)


def test_click_without_effect_suggests_fresh_observation(tmp_path):
    from test_desktop_tools import look_ready

    rig = Rig(tmp_path)
    _, _, shot = look_ready(rig)
    result = rig.call("desktop.click", shot_id=shot["shot_id"], mark=1)
    text = render_observation(result.outcome, "obs_1")
    assert "no visible effect" in text and "desktop.elements" in text


def test_strategy_survives_large_observation(tmp_path):
    rig = Rig(tmp_path)
    wid, win = rig.open_app()
    for i in range(80):
        rig.uia.add(win, "button", f"Item {i} " + "x" * 60, actions={"invoke"}, rect=box(i))
    rig.allow(wid)
    result = rig.call("desktop.elements", window=wid)
    outcome = result.outcome.model_copy(
        update={"data": {**result.data, "text": result.data["text"] + "x" * 4000}}
    )
    text = render_observation(outcome, "obs_1")
    assert "refs first" in text
    assert "truncated" in text
