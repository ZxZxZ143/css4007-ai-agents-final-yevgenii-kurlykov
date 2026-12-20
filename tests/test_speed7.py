from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace

from deskpilot.adapters.desktop_runtime import DesktopRuntime
from deskpilot.desktop.types import AppWindow, Rect


def test_settle_reuses_last_observation_and_backs_off():
    win = AppWindow(1, 2, "app.exe", "app", "class", "one", Rect(0, 0, 100, 100))
    states = [win, replace(win, title="two"), replace(win, title="two")]
    reads = []
    sleeps = []
    clock = [0.0]

    class Windows:
        def window(self, hwnd):
            reads.append(hwnd)
            return states[min(len(reads) - 1, len(states) - 1)]

        def windows(self):
            return [states[min(len(reads) - 1, len(states) - 1)]]

    runtime = DesktopRuntime()
    runtime._windows = Windows()
    runtime._clock = lambda: clock[0]

    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds

    runtime._sleep = sleep
    runtime.guard = lambda: nullcontext()
    cur, everyone = runtime.settle(1)
    assert cur == states[-1]
    assert everyone == [cur]
    assert len(reads) == 3
    assert sleeps == [0.1, 0.2]


def test_settle_exits_at_deadline_for_continuously_moving_window():
    win = AppWindow(1, 2, "app.exe", "app", "class", "one", Rect(0, 0, 100, 100))
    clock = [0.0]
    count = [0]

    def window(_hwnd):
        count[0] += 1
        return replace(win, title=str(count[0]))

    runtime = DesktopRuntime()
    runtime._windows = SimpleNamespace(window=window, windows=lambda: [win])
    runtime._clock = lambda: clock[0]
    runtime._sleep = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    runtime.guard = lambda: nullcontext()
    cur, _ = runtime.settle(1)
    assert cur is not None and cur.title == str(count[0])
    assert count[0] > 2
    assert clock[0] <= 2
