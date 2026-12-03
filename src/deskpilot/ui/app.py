"""Desktop island window (pywebview) wired to the agent session through the UI protocol.

The page holds no policy logic: it shows events and sends commands. `pywebview` is imported
only inside `run_ui`, so this module (and `deskpilot ui --help`) works without the `ui` extra.
"""

from __future__ import annotations

import importlib.util
import json
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from pydantic import ValidationError

from deskpilot import __version__
from deskpilot.ui import protocol, win32
from deskpilot.ui.protocol import UiEvent

WINDOW_TITLE = "DeskPilot Island"
WINDOW_CSS_W, WINDOW_CSS_H = 500, 660  # fits the largest state (chat panel 468 x 600)
TOP_MARGIN_CSS = 8
DEFAULT_HOTKEY = "ctrl+shift+space"
UI_DIR = Path(__file__).resolve().parents[3] / "ui" / "app"
_STATES = frozenset({"idle", "thinking", "error", "chat"})
_QUEUE_MAX = 500


class SessionLike(Protocol):
    """The part of `deskpilot.ui.session.AgentSession` this window relies on."""

    @property
    def busy(self) -> bool: ...

    def start(self) -> None: ...

    def handle(self, command: protocol.UiCommand) -> None: ...

    def close(self, timeout_s: float = 5.0) -> None: ...


SessionFactory = Callable[[Callable[[UiEvent], None]], SessionLike]


class Shell(Protocol):
    """Window side effects the bridge needs (real: WindowShell, tests: a fake)."""

    def evaluate_js(self, script: str) -> object: ...

    def apply_box(self, box: win32.IslandBox, state: str) -> None: ...

    def activate(self) -> None: ...


def webview_available() -> bool:
    return importlib.util.find_spec("webview") is not None


def event_script(event: UiEvent) -> str:
    """The only code ever evaluated in the page: one call whose argument is JSON data."""
    return f"window.deskpilot.onEvent(JSON.parse({json.dumps(protocol.event_json(event))}))"


class EventPump:
    """Session events -> page. Thread-safe; events queue (bounded) until the page is ready."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: deque[str] = deque(maxlen=_QUEUE_MAX)
        self._evaluate: Callable[[str], object] | None = None

    def push(self, event: UiEvent) -> None:
        with self._lock:
            self._queue.append(event_script(event))
            self._flush()

    def attach(self, evaluate: Callable[[str], object]) -> None:
        with self._lock:
            self._evaluate = evaluate
            self._flush()

    def detach(self) -> None:
        """Only for a closed window: events then wait in the bounded queue."""
        with self._lock:
            self._evaluate = None

    def _flush(self) -> None:
        """Run queued scripts in order. A failed one stays at the head and is retried later."""
        while self._evaluate is not None and self._queue:
            try:
                self._evaluate(self._queue[0])
            except Exception:
                return
            self._queue.popleft()


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


class Bridge:
    """The `js_api` object. Only the public methods below are visible to the page."""

    def __init__(self, session: SessionLike, pump: EventPump, shell: Shell) -> None:
        self._session = session
        self._pump = pump
        self._shell = shell

    def send(self, command: object) -> str:
        """Validate a UI command and pass it to the session. Returns '' or an error text."""
        try:
            parsed = protocol.parse_command(command)
        except ValidationError:
            return "invalid command"
        try:
            self._session.handle(parsed)
        except Exception:
            return "command failed"
        return ""

    def report_box(self, x: Any, y: Any, w: Any, h: Any, radius: Any, state: Any) -> str:
        """The island's current box (CSS px); the window is clipped to it."""
        nums = [_number(v) for v in (x, y, w, h, radius)]
        if any(n is None for n in nums) or state not in _STATES:
            return "invalid box"
        x_, y_, w_, h_, r_ = (n for n in nums if n is not None)
        try:
            self._shell.apply_box(win32.IslandBox(x_, y_, w_, h_, r_), state)
        except Exception:
            return "box not applied"
        return ""

    def page_ready(self) -> str:
        self._pump.attach(self._shell.evaluate_js)
        return ""

    def activate(self) -> str:
        """The user opened the chat (click): take the keyboard focus."""
        try:
            self._shell.activate()
        except Exception:
            return "not activated"
        return ""


class WindowShell:
    """pywebview window + Win32 tweaks. Created before the window is shown."""

    def __init__(self) -> None:
        self._window: Any = None
        self.hwnd: int | None = None
        self.last_region: tuple[win32.Rect, int] | None = None
        self._chat = False

    def bind(self, window: Any) -> None:
        self._window = window

    def evaluate_js(self, script: str) -> object:
        return self._window.evaluate_js(script)

    def setup(self) -> None:
        """Find the HWND, drop the taskbar button, size and place the window top-centre."""
        for _ in range(50):
            self.hwnd = win32.find_window(WINDOW_TITLE)
            if self.hwnd:
                break
            time.sleep(0.1)
        if not self.hwnd:
            raise RuntimeError("island window not found")
        scale = win32.dpi_scale(self.hwnd)
        width, height = round(WINDOW_CSS_W * scale), round(WINDOW_CSS_H * scale)
        x, y = win32.top_centre(win32.work_area(), width, round(TOP_MARGIN_CSS * scale))
        win32.make_tool_window(self.hwnd)
        win32.disable_backdrop(self.hwnd)
        win32.set_no_activate(self.hwnd, True)
        win32.place_window(self.hwnd, x, y, width, height, topmost=True)

    def apply_box(self, box: win32.IslandBox, state: str) -> None:
        if self.hwnd is None:
            return
        size = win32.window_rect(self.hwnd)
        region = win32.region_rect(
            box, win32.dpi_scale(self.hwnd), size.width, size.height, pad_css=0
        )
        if region is None:
            return
        if win32.set_round_region(self.hwnd, *region):
            self.last_region = region
        chat = state == "chat"
        if chat != self._chat:  # only the open chat takes the keyboard focus on click
            self._chat = chat
            win32.set_no_activate(self.hwnd, not chat)

    def activate(self) -> None:
        if self.hwnd is not None:
            win32.set_no_activate(self.hwnd, False)
            win32.bring_to_front(self.hwnd)

    def show_chat(self) -> None:
        """Global hotkey: show, raise, open the chat and focus the input."""
        self.activate()
        self.evaluate_js("window.deskpilot.openChat(true)")

    def describe(self) -> str:
        """Smoke-test probe: style flags, applied region and where clicks outside it land."""
        if self.hwnd is None:
            return "no window"
        rect = win32.window_rect(self.hwnd)
        box = win32.region_box(self.hwnd)
        style = win32.get_ex_style(self.hwnd)
        out_hwnd, out_class, out_root = win32.window_at(rect.left + 2, rect.top + rect.height // 2)
        mid_x = rect.left + (box.left + box.right) // 2
        in_hwnd, in_class, in_root = win32.window_at(mid_x, rect.top + (box.top + box.bottom) // 2)
        return (
            f"hwnd={self.hwnd} ex_style=0x{style:08X} {win32.style_names(style)}\n"
            f"  window={rect} region_box={box} applied={self.last_region}\n"
            f"  point outside region ({rect.left + 2},{rect.top + rect.height // 2}) -> "
            f"class={out_class!r} ours={out_root == self.hwnd}\n"
            f"  point inside island -> class={in_class!r} ours={in_root == self.hwnd}"
        )


class ScriptedSession:
    """Smoke-test stand-in for AgentSession: plays a fixed event sequence, never acts."""

    def __init__(self, sink: Callable[[UiEvent], None]) -> None:
        self._sink = sink
        self._answered = threading.Event()
        self._approval_id = "smoke-1"

    @property
    def busy(self) -> bool:
        return False

    def start(self) -> None:
        self._sink(protocol.Ready(version=__version__, mode="mock", language="ru"))

    def handle(self, command: protocol.UiCommand) -> None:
        if isinstance(command, protocol.Approve | protocol.Deny):
            self._answered.set()

    def close(self, timeout_s: float = 5.0) -> None:
        self._answered.set()

    def play(self, pause: Callable[[float], None]) -> None:
        sink = self._sink
        sink(protocol.RunStarted(run_id="r1", goal="Покажи файлы в песочнице"))
        pause(1.0)
        for step, status in enumerate(("thinking", "started", "ok")):
            sink(protocol.Progress(run_id="r1", step=step, tool="files.list", status=status))
            pause(0.6)
        sink(
            protocol.ApprovalAsk(
                approval_id=self._approval_id,
                run_id="r1",
                tool="files.delete",
                summary="Удалить old.txt в песочнице",
                expires_at="2099-01-01T00:00:00+00:00",
            )
        )
        self._answered.wait(2.0)  # auto-deny: nobody clicks in a smoke run
        sink(protocol.ApprovalDone(approval_id=self._approval_id, approved=False, reason="timeout"))
        pause(0.5)
        sink(protocol.Progress(run_id="r1", step=3, tool="files.delete", status="denied"))
        pause(0.5)
        sink(
            protocol.RunOutcome(
                run_id="r1",
                outcome="partial",
                stop_reason="approval_denied",
                report="Удаление отклонено, файлы не тронуты.",
                steps=4,
            )
        )


def _smoke(shell: WindowShell, session: ScriptedSession, seconds: float, window: Any) -> None:
    started = time.monotonic()
    threading.Thread(target=session.play, args=(time.sleep,), daemon=True).start()
    for label, at in (("thinking pill", 2.2), ("approval card", 4.4), ("outcome", 7.0)):
        time.sleep(max(0.0, started + at - time.monotonic()))
        print(f"[smoke t={at}s] {label}\n  {shell.describe()}", flush=True)
    time.sleep(max(0.0, started + seconds - time.monotonic()))
    window.destroy()


def run_ui(
    session_factory: SessionFactory,
    *,
    smoke: float | None = None,
    hotkey_spec: str = DEFAULT_HOTKEY,
) -> int:
    """Open the island and block until it closes. `smoke` seconds: scripted session, then exit."""
    import webview  # lazy: the `ui` extra is optional

    pump = EventPump()
    session: SessionLike = ScriptedSession(pump.push) if smoke else session_factory(pump.push)
    shell = WindowShell()
    window = webview.create_window(
        WINDOW_TITLE,
        url=str(UI_DIR / "index.html"),
        width=WINDOW_CSS_W,
        height=WINDOW_CSS_H,
        frameless=True,
        transparent=True,
        on_top=True,
        resizable=False,
        easy_drag=False,
        background_color="#000000",
        js_api=Bridge(session, pump, shell),
    )
    shell.bind(window)
    window.events.closed += pump.detach
    hotkey = win32.HotkeyListener(hotkey_spec, shell.show_chat)

    def boot() -> None:
        try:
            window.events.shown.wait(30)
            shell.setup()
            if not hotkey.start():
                print(
                    f"Горячая клавиша {hotkey_spec} недоступна (занята другим приложением): "
                    "окно открывается кликом. Другая комбинация: deskpilot ui --hotkey ctrl+alt+d",
                    flush=True,
                )
            session.start()
            if isinstance(session, ScriptedSession):
                _smoke(shell, session, smoke or 0.0, window)
        except Exception:
            print("Не удалось подготовить окно DeskPilot; закрываю его.", flush=True)
            window.destroy()

    try:
        webview.start(boot)
    finally:
        hotkey.stop()
        pump.detach()
        session.close()
    return 0
