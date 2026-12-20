from dataclasses import replace

import pytest
from test_desktop_tools import Rig, box

from deskpilot.adapters import ToolError
from deskpilot.desktop.types import Rect
from deskpilot.policy.types import RiskClass


def setup(rig, monkeypatch):
    win = rig.src.add("Paint", exe="mspaint.exe")
    win = rig.src.update(win.hwnd, image=r"C:\Windows\System32\mspaint.exe")
    rig.uia.add(win, "button", "Pencil", actions={"invoke"}, rect=box(0))
    wid = rig.window("Paint")
    rig.allow(wid)
    rig.refs(wid)
    shot = rig.call("desktop.look", window=wid).data["shot_id"]
    monkeypatch.setattr(rig.uia, "paint_canvas", lambda w: (Rect(110, 180, 800, 600), (1, 2)))
    return win, {"shot_id": shot, "x1": 100, "y1": 120, "x2": 200, "y2": 200}


def test_drag_requires_one_shot_approval_and_consumes_picture(tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    _, args = setup(rig, monkeypatch)
    refused = rig.call("desktop.drag", approve=False, **args)
    assert refused.asked and refused.risk is RiskClass.DANGEROUS
    result = rig.call("desktop.drag", **args)
    assert result.asked and result.outcome.ok
    assert ("down",) in rig.input.events and ("up",) in rig.input.events
    with pytest.raises(ToolError):
        rig.call("desktop.drag", **args)


def test_drag_rejects_untrusted_exe_and_canvas_edge(tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    win, args = setup(rig, monkeypatch)
    rig.src.update(win.hwnd, image=r"C:\Temp\mspaint.exe")
    with pytest.raises(ToolError):
        rig.call("desktop.drag", **args)
    rig.src.update(win.hwnd, image=win.image)
    args["x1"] = 0
    with pytest.raises(ToolError):
        rig.call("desktop.drag", **args)


def test_drag_rejects_occlusion(tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    _, args = setup(rig, monkeypatch)
    rig.src.add("Cover", rect=Rect(100, 100, 900, 700))
    with pytest.raises(ToolError):
        rig.call("desktop.drag", **args)


def test_changed_canvas_after_approval_is_rejected(tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    _, args = setup(rig, monkeypatch)
    action = rig.deps.registry.build_action(rig.deps.run_id, "desktop.drag", args)
    decision = rig.deps.gate.evaluate(action)
    request = rig.deps.gate.request_approval(action, decision)
    rig.deps.approvals.resolve_text(request.approval_id, True)
    monkeypatch.setattr(rig.uia, "paint_canvas", lambda w: (Rect(110, 180, 800, 600), (9,)))
    permit = rig.deps.gate.authorize(action, approval_id=request.approval_id)
    out = rig.deps.registry.dispatch(action, permit, rig.deps.ctx)
    assert not out.ok
    assert ("down",) not in rig.input.events


def test_raw_occlusion_counts_untitled_and_same_process_windows():
    from deskpilot.desktop.windows import Win32WindowSource

    class Layer:
        def raw_occluders(self):
            return [(22, Rect(30, 30, 50, 50)), (10, Rect(0, 0, 100, 100))]

    source = Win32WindowSource(layer=Layer())
    assert not source.stroke_clear(10, Rect(35, 35, 40, 40))
    assert source.stroke_clear(10, Rect(60, 60, 70, 70))
    assert not source.stroke_clear(999, Rect(60, 60, 70, 70))


def test_takeover_during_stroke_releases_button(tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    _, args = setup(rig, monkeypatch)
    original = rig.input._batch
    calls = 0

    def batch(still_ok):
        nonlocal calls
        calls += 1
        if calls == 3:
            rig.input.simulate_takeover()
        return original(still_ok)

    monkeypatch.setattr(rig.input, "_batch", batch)
    result = rig.call("desktop.drag", **args)
    assert not result.outcome.ok
    assert ("down",) in rig.input.events and ("up",) in rig.input.events


def test_blocker_identity_is_bounded_and_external_is_not_moved(tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    _, args = setup(rig, monkeypatch)
    cover = rig.src.add("private title", rect=Rect(100, 100, 900, 700))
    with pytest.raises(ToolError) as error:
        rig.call("desktop.drag", **args)
    assert str(cover.hwnd) in str(error.value)
    assert "private title" not in str(error.value)
    assert not any(call[0] == "move_own" for call in rig.src.calls)


def test_own_blocker_moves_away_before_stroke(tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    _, args = setup(rig, monkeypatch)
    own = rig.src.add("DeskPilot", rect=Rect(200, 250, 300, 350), own=True)
    activate = rig.src.activate

    def activate_with_topmost(win):
        result = activate(win)
        island = next(w for w in rig.src._order if w.hwnd == own.hwnd)
        rig.src._order.remove(island)
        rig.src._order.insert(0, island)
        return result

    monkeypatch.setattr(rig.src, "activate", activate_with_topmost)
    move = rig.src.move_own_away

    def move_without_focus_change(*args, **kwargs):
        moved = move(*args, **kwargs)
        rig.src._order = [replace(w, foreground=w.hwnd != own.hwnd) for w in rig.src._order]
        return moved

    monkeypatch.setattr(rig.src, "move_own_away", move_without_focus_change)
    result = rig.call("desktop.drag", **args)
    assert result.outcome.ok
    assert ("down",) in rig.input.events and ("up",) in rig.input.events
    assert ("move_own", own.hwnd) in rig.src.calls


def test_cover_after_approval_has_safe_identity(tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    _, args = setup(rig, monkeypatch)
    source = rig.src
    original = source.stroke_blocker
    calls = 0

    def blocker(hwnd, area, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 3:
            source.add("secret title", exe="editor.exe", rect=Rect(100, 100, 900, 700))
        return original(hwnd, area, **kwargs)

    monkeypatch.setattr(source, "stroke_blocker", blocker)
    result = rig.call("desktop.drag", **args)
    assert not result.outcome.ok
    assert "editor.exe" in result.outcome.error.message
    assert "secret title" not in result.outcome.error.message
    assert ("down",) not in rig.input.events
