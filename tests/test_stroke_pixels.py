import pytest
from PIL import Image

from deskpilot.desktop.stroke_pixels import compare_stroke
from deskpilot.desktop.types import Rect


def test_compare_only_line_and_unknown():
    rect = Rect(10, 20, 20, 30)
    a = Image.new("RGB", (10, 10), "white")
    b = a.copy()
    b.putpixel((8, 0), (0, 0, 0))
    assert compare_stroke(a, b, rect, (10, 20), (19, 29)) == "unchanged"
    b.putpixel((5, 5), (0, 0, 0))
    assert compare_stroke(a, b, rect, (10, 20), (19, 29)) == "unknown"
    for x in range(4, 7):
        for y in range(4, 7):
            b.putpixel((x, y), (0, 0, 0))
    assert compare_stroke(a, b, rect, (10, 20), (19, 29)) == "changed"
    assert compare_stroke(a, None, rect, (10, 20), (19, 29)) == "unknown"


@pytest.mark.parametrize("changed", [True, False])
def test_drag_reports_local_pixel_change(tmp_path, monkeypatch, changed):
    from PIL import Image
    from test_desktop_tools import Rig
    from test_paint_drag import setup

    rig = Rig(tmp_path)
    win, args = setup(rig, monkeypatch)
    images = [Image.new("RGB", (win.rect.width, win.rect.height), "white") for _ in range(2)]
    shot = rig.store.get(args["shot_id"])
    x, y = shot.to_screen(args["x1"], args["y1"])
    if changed:
        for dx in range(3):
            for dy in range(3):
                images[1].putpixel((x - win.rect.left + dx, y - win.rect.top + dy), (0, 0, 0))
    monkeypatch.setattr(rig.screen, "capture_local", lambda *a: images.pop(0), raising=False)
    result = rig.call("desktop.drag", **args)
    assert result.outcome.ok
    assert result.outcome.data["stroke_progress"] == ("changed" if changed else "unchanged")
    assert not result.outcome.data["verified"]


def test_takeover_during_baseline_stops_drag(tmp_path, monkeypatch):
    from test_desktop_tools import Rig
    from test_paint_drag import setup

    rig = Rig(tmp_path)
    win, args = setup(rig, monkeypatch)

    def capture(*_args):
        rig.input.simulate_takeover()
        return Image.new("RGB", (win.rect.width, win.rect.height), "white")

    monkeypatch.setattr(rig.screen, "capture_local", capture, raising=False)
    result = rig.call("desktop.drag", **args)
    assert not result.outcome.ok
    assert ("down",) not in rig.input.events


def test_insufficient_picture_budget_does_not_spend_on_partial_pair(tmp_path, monkeypatch):
    from test_desktop_tools import Rig
    from test_paint_drag import setup

    from deskpilot.limits import DESKTOP_MAX_PICTURES

    rig = Rig(tmp_path)
    win, args = setup(rig, monkeypatch)
    rig.runtime._used["pictures"] = DESKTOP_MAX_PICTURES - 2
    calls = []
    monkeypatch.setattr(rig.screen, "capture_local", lambda *a: calls.append(a), raising=False)
    result = rig.call("desktop.drag", **args)
    assert result.outcome.ok
    assert result.outcome.data["stroke_progress"] == "unknown"
    assert not calls
    assert rig.runtime._used["pictures"] == DESKTOP_MAX_PICTURES - 2


def test_sparse_and_weak_noise_are_unknown():
    rect = Rect(0, 0, 30, 30)
    original = Image.new("RGB", (30, 30), "white")
    noise = original.copy()
    for x in range(2, 26, 3):
        noise.putpixel((x, x), (0, 0, 0))
    assert compare_stroke(original, noise, rect, (0, 0), (29, 29)) == "unknown"
    weak = original.copy()
    for x in range(10, 13):
        for y in range(10, 13):
            weak.putpixel((x, y), (254, 255, 255))
    assert compare_stroke(original, weak, rect, (0, 0), (29, 29)) == "unknown"
    assert compare_stroke(original, original.copy(), rect, (0, 0), (29, 29)) == "unchanged"


def test_takeover_during_final_capture_does_not_repeat_drag(tmp_path, monkeypatch):
    from test_desktop_tools import Rig, ScriptedUser
    from test_paint_drag import setup

    rig = Rig(tmp_path, user=ScriptedUser("Continue"))
    win, args = setup(rig, monkeypatch)
    calls = 0

    def capture(*_args):
        nonlocal calls
        calls += 1
        if calls == 2:
            rig.input.simulate_takeover()
        return Image.new("RGB", (win.rect.width, win.rect.height), "white")

    monkeypatch.setattr(rig.screen, "capture_local", capture, raising=False)
    result = rig.call("desktop.drag", **args)
    assert calls == 2
    assert not result.outcome.ok
    assert "not repeated" in result.error
    assert rig.input.events.count(("down",)) == 1
    assert rig.input.events.count(("up",)) == 1
