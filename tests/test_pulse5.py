from pathlib import Path
from unittest.mock import patch

from deskpilot.adapters.desktop_runtime import DesktopHooks, DesktopRuntime
from deskpilot.desktop.pointer import MockInput
from deskpilot.desktop.uia import MockUia
from deskpilot.desktop.windows import MockWindowSource


def test_recent_filtered_listing_and_invalidations():
    source = MockWindowSource()
    win = source.add("Example", exe="example.exe")
    source.activate(win)
    uia = MockUia(source)
    inp = MockInput()
    now = [10.0]
    rt = DesktopRuntime(
        hooks=DesktopHooks(windows=source, uia=uia, input=inp, clock=lambda: now[0])
    )
    win = source.window(win.hwnd)
    with patch.object(uia, "snapshot", wraps=uia.snapshot) as scan:
        _, reused = rt.listing_snapshot(win, filtered=False)
        assert not reused
        _, reused = rt.listing_snapshot(win, filtered=True)
        assert reused and scan.call_count == 1
        _, reused = rt.listing_snapshot(win, filtered=False)
        assert not reused and scan.call_count == 2
        now[0] += 6
        _, reused = rt.listing_snapshot(win, filtered=True)
        assert not reused and scan.call_count == 3
        rt.spend("actions")
        _, reused = rt.listing_snapshot(win, filtered=True)
        assert not reused and scan.call_count == 4
        inp.simulate_takeover()
        _, reused = rt.listing_snapshot(win, filtered=True)
        assert not reused and scan.call_count == 5


def test_rig_filtered_result_marks_prior_observation(tmp_path: Path):
    from test_desktop_tools import Rig

    rig = Rig(tmp_path)
    wid, win = rig.open_app("Example")
    rig.uia.add(win, "button", "Open", actions={"invoke"})
    rig.allow(wid)
    now = [10.0]
    rig.runtime._clock = lambda: now[0]
    with patch.object(rig.uia, "snapshot", wraps=rig.uia.snapshot) as scan:
        first = rig.call("desktop.elements", window=wid)
        assert first.outcome.ok
        count = scan.call_count
        now[0] += 3.0
        second = rig.call("desktop.elements", window=wid, query="Open")
        assert second.outcome.ok and "Prior observation" in second.data["text"]
        assert scan.call_count == count
        rig.call("desktop.elements", window=wid)
        assert scan.call_count == count + 1
