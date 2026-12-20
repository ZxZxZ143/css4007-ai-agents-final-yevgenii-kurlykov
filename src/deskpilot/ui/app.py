"""Desktop island window (pywebview) wired to the agent session through the UI protocol.

The page holds no policy logic: it shows events and sends commands. `pywebview` is imported
only inside `run_ui`, so this module (and `deskpilot ui --help`) works without the `ui` extra.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import ValidationError

from deskpilot import __version__
from deskpilot.ui import protocol, win32
from deskpilot.ui.protocol import UiEvent

if TYPE_CHECKING:
    from deskpilot.ui.settings_window import SettingsService
    from deskpilot.voice.controller import VoiceController, VoiceOptions
    from deskpilot.voice.tts import SpeechOutput

WINDOW_TITLE = "DeskPilot Island"
WINDOW_CSS_W, WINDOW_CSS_H = 500, 660  # fits the largest state (chat panel 468 x 600)
TOP_MARGIN_CSS = 8
DEFAULT_HOTKEY = "ctrl+shift+space"
DEFAULT_STOP_HOTKEY = "ctrl+shift+backspace"  # the emergency stop, works in any application
STOP_HOTKEY_ID = 0x4451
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

    def answer_voice(self, approval_id: str, transcript: str, confidence: float | None) -> None: ...


class VoiceLike(Protocol):
    """The part of `deskpilot.voice.controller.VoiceController` this window relies on."""

    def handle(self, command: protocol.VoiceCommand) -> None: ...

    def cancel(self) -> None: ...

    def announce(self) -> None: ...

    def close(self, timeout_s: float = 5.0) -> None: ...


class WakeControl(Protocol):
    def configure_wake(self, enabled: bool, phrase: str) -> None: ...

    def set_auto_submit(self, value: bool) -> None: ...


class WakeSwitchLike(Protocol):
    def set(self, enabled: bool) -> str: ...


class Muteable(Protocol):
    def mute(self) -> None: ...

    def unmute(self) -> None: ...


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

    def __init__(
        self,
        session: SessionLike,
        pump: EventPump,
        shell: Shell,
        open_settings: Callable[[], None] | None = None,
        voice: VoiceLike | None = None,
        wake: WakeSwitchLike | None = None,
    ) -> None:
        self._voice = voice
        self._wake = wake
        self._session = session
        self._pump = pump
        self._shell = shell
        self._open_settings = open_settings

    def send(self, command: object) -> str:
        """Validate a UI command and pass it to the session. Returns '' or an error text."""
        try:
            parsed = protocol.parse_command(command)
        except ValidationError:
            return "invalid command"
        if isinstance(parsed, protocol.OpenSettings):
            return self._settings_window()
        if isinstance(parsed, protocol.SaveSettings | protocol.RemoveGrant | protocol.ClearGrants):
            return "invalid command"  # only the settings window saves or edits permissions
        if isinstance(parsed, protocol.SetWake):
            return self._wake.set(parsed.enabled) if self._wake is not None else "voice unavailable"
        if isinstance(parsed, protocol.VoiceStart | protocol.VoiceStop | protocol.VoiceCancel):
            if self._voice is None:
                return "voice unavailable"
            self._voice.handle(parsed)
            return ""
        if isinstance(parsed, protocol.Stop) and self._voice is not None:
            self._voice.cancel()  # Stop always closes the microphone too
        try:
            self._session.handle(parsed)
        except Exception:
            return "command failed"
        return ""

    def _settings_window(self) -> str:
        if self._open_settings is None:
            return "settings unavailable"
        try:
            self._open_settings()
        except Exception:
            return "settings not opened"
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
        from deskpilot.adapters.window import start_foreground_tracker

        start_foreground_tracker(self.hwnd)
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

    def toggle(self) -> None:
        """Tray click: hide the island, or show it again when hidden."""
        if self.hwnd is None:
            return
        if win32.is_visible(self.hwnd):
            win32.hide_window(self.hwnd)
        else:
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


def make_windows_speech(on_error: Callable[[str], None]) -> SpeechOutput:
    if not win32.IS_WINDOWS:
        raise RuntimeError("speech output needs Windows")
    from deskpilot.voice.tts import WindowsSpeech

    return WindowsSpeech(on_error=on_error)


class SpeechGate:
    """The speech output the session sees: switchable at run time, and it mutes the wake loop.

    `on_change` belongs to the session (it emits `speaking`). The engine's own `on_change` is
    owned here: each True/False pair is passed on once, and the microphone that was muted is the
    one that is unmuted, whatever happens in between (stop, switching off, closing).
    """

    def __init__(
        self,
        factory: Callable[[], SpeechOutput],
        enabled: bool,
        report: Callable[[str], None],
    ) -> None:
        self.on_change: Callable[[bool], None] | None = None
        self._factory = factory
        self._enabled = enabled
        self._report = report
        self._lock = threading.RLock()
        self._engine: SpeechOutput | None = None
        self._failed = False
        self._closed = False
        self._active = False
        self._mic: Muteable | None = None
        self._muted: Muteable | None = None
        self._pending: deque[bool] = deque()
        self._draining = False

    @classmethod
    def windows(cls, enabled: bool, report: Callable[[str], None]) -> SpeechGate:
        return cls(lambda: make_windows_speech(report), enabled, report)

    @property
    def speaking(self) -> bool:
        engine = self._engine
        return engine is not None and engine.speaking

    def attach_mic(self, mic: Muteable) -> None:
        self._mic = mic

    def prepare(self) -> None:
        """Create the engine now (or say once that answers stay text-only)."""
        self._engine_if_enabled()

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._enabled = enabled
            self._failed = False
        if enabled:
            self.prepare()
        else:
            self.stop()

    def speak(self, text: str, language: str) -> bool:
        engine = self._engine_if_enabled()
        if engine is not None:
            return engine.speak(text, language) is not False
        return False

    def stop(self) -> None:
        engine = self._engine
        if engine is not None:
            engine.stop()
        self._changed(False)  # the engine may never report the end of a cut sentence

    def close(self) -> None:
        with self._lock:
            self._closed = True
            engine, self._engine = self._engine, None
        if engine is not None:
            engine.close()
        self._changed(False)

    def _engine_if_enabled(self) -> SpeechOutput | None:
        with self._lock:
            if self._engine is None and self._enabled and not self._failed and not self._closed:
                try:
                    engine = self._factory()
                except Exception:
                    self._failed = True
                    self._report("Озвучивание недоступно: ответы будут только текстом.")
                    return None
                engine.on_change = self._changed
                self._engine = engine
            return self._engine if self._enabled else None

    def _changed(self, active: bool) -> None:
        """Queue a transition; one thread at a time applies them, in order, with no lock held.

        Callers on other threads (the engine's, a stop from the hotkey) never wait for each other
        and a callback that re-enters only queues: mute and unmute can never be reordered.
        """
        with self._lock:
            self._pending.append(active)
            if self._draining:
                return
            self._draining = True
        while True:
            with self._lock:
                if not self._pending:
                    self._draining = False
                    return
                wanted = self._pending.popleft()
            self._apply(wanted)

    def _apply(self, active: bool) -> None:
        with self._lock:
            if active == self._active:
                return
            self._active = active
            mic = self._mic if active else self._muted
            self._muted = mic if active else None
        notify = self.on_change
        if active and mic is not None:
            with contextlib.suppress(Exception):
                mic.mute()
        if notify is not None:
            with contextlib.suppress(Exception):
                notify(active)
        if not active and mic is not None:
            with contextlib.suppress(Exception):
                mic.unmute()


class EmergencyStop:
    """One call stops everything: speech, a microphone capture, the run, a waiting approval or
    question. It never touches the page or the window and never blocks on the worker."""

    def __init__(
        self, session: SessionLike, voice: VoiceLike | None, speech: SpeechOutput | None
    ) -> None:
        self._steps: list[Callable[[], None]] = [lambda: session.handle(protocol.Stop())]
        if voice is not None:
            self._steps.insert(0, voice.cancel)
        if speech is not None:
            self._steps.insert(0, speech.stop)

    def __call__(self) -> None:
        for step in self._steps:
            with contextlib.suppress(Exception):
                step()


class LiveSettings:
    """Applies a saved wake phrase and speech switch to the running program, no restart."""

    def __init__(self, voice: WakeControl | None, speech: SpeechGate | None) -> None:
        self._voice = voice
        self._speech = speech

    def apply(self, values: protocol.SettingsValues) -> None:
        if self._speech is not None:
            self._speech.set_enabled(values.speech_enabled)
        if self._voice is not None:
            self._voice.set_auto_submit(values.voice_auto_submit)
            self._voice.configure_wake(values.wake_enabled, values.wake_phrase.strip())


class WakeSwitch:
    """The island's wake switch: refuse when voice is not usable, else save and apply at once.

    The microphone stays closed unless the user turns this on. Only `wake_enabled` is written;
    the controller reports the resulting state to the page.
    """

    def __init__(
        self,
        service: SettingsService,
        voice: WakeControl,
        emit: Callable[[UiEvent], None],
        note: Callable[[], str],
    ) -> None:
        self._service = service
        self._voice = voice
        self._emit = emit
        self._note = note

    def _now(self) -> bool:
        """Whether the controller really listens right now."""
        return bool(getattr(self._voice, "wake_enabled", False))

    def set(self, enabled: bool) -> str:
        phrase = ""
        if enabled and (reason := self._note()):
            self._emit(
                protocol.WakeState(state="unavailable", enabled=self._now(), message=reason[:200])
            )
            return ""
        try:
            saved = self._service.set_wake_enabled(enabled)
            phrase = saved.wake_phrase
        except Exception as exc:  # unreadable or unwritable file: nothing changed
            self._emit(
                protocol.WakeState(state="error", enabled=self._now(), message=str(exc)[:200])
            )
            return ""
        self._voice.configure_wake(enabled, phrase)
        return ""


class SessionHolder:
    """The session the window talks to. Saved settings take effect with the next goal.

    After `settings_saved` the next `SubmitGoal` that finds the session idle replaces it with a
    fresh one from the factory (which reads the settings file again). A run in progress keeps
    its session; the swap waits for the first goal after it ends. History lives in files, so
    the new session continues the same dialog.
    """

    def __init__(
        self,
        factory: SessionFactory,
        sink: Callable[[UiEvent], None],
        speech: SpeechOutput | None = None,
    ) -> None:
        self._factory = factory
        self._sink = sink
        self._speech = speech
        self._lock = threading.Lock()
        self._stale = False
        self._hands_free: Any = None  # the voice controller, given to every session made here
        self._current = self._make()

    @property
    def busy(self) -> bool:
        return self._current.busy

    def start(self) -> None:
        self._current.start()

    @property
    def awaiting_answer(self) -> bool:
        return bool(getattr(self._current, "awaiting_answer", False))

    def answer_question(self, text: str) -> bool:
        """A spoken answer to the current question only (never an approval)."""
        with self._lock:
            session = self._current
        answer = getattr(session, "answer_question", None)
        return bool(answer(text)) if answer is not None else False

    def _make(self) -> SessionLike:
        session = self._factory(self._sink)
        if self._speech is not None and hasattr(session, "set_speech"):
            session.set_speech(self._speech)
        if self._hands_free is not None and hasattr(session, "set_hands_free"):
            session.set_hands_free(self._hands_free)
        return session

    def set_hands_free(self, listener: Any) -> None:
        """The voice controller that listens by itself for voice-only requests."""
        self._hands_free = listener
        setter = getattr(self._current, "set_hands_free", None)
        if setter is not None:
            setter(listener)

    def answer_listened(self, question_id: str, text: str, confidence: float | None) -> bool:
        with self._lock:
            session = self._current
        answer = getattr(session, "answer_listened", None)
        return bool(answer(question_id, text, confidence)) if answer is not None else False

    def listen_failed(self, kind: str, item_id: str) -> None:
        with self._lock:
            session = self._current
        report = getattr(session, "listen_failed", None)
        if report is not None:
            report(kind, item_id)

    def settings_saved(self) -> None:
        self._stale = True

    def answer_voice(self, approval_id: str, transcript: str, confidence: float | None) -> None:
        with self._lock:
            session = self._current
        session.answer_voice(approval_id, transcript, confidence)

    def handle(self, command: protocol.UiCommand) -> None:
        with self._lock:
            if self._stale and isinstance(command, protocol.SubmitGoal):
                self._swap()
            session = self._current
        session.handle(command)

    def close(self, timeout_s: float = 5.0) -> None:
        self._current.close(timeout_s)

    def _swap(self) -> None:
        if self._current.busy:
            return
        try:
            fresh = self._make()
        except Exception:  # keep the old session; the next goal tries again
            return
        old, self._current, self._stale = self._current, fresh, False
        old.close()


class Stoppable(Protocol):
    def stop(self) -> None: ...


class Closable(Protocol):
    def close(self, timeout_s: float = 5.0) -> None: ...


class Lifecycle:
    """Orderly shutdown, shared by window close and the tray Quit item.

    Order: the wake loop and the microphone, speech, the run and any pending approval
    (`session.close`, the same path as a window close), the tray icon, the hotkey threads, then
    the windows.
    """

    def __init__(
        self,
        session: SessionLike,
        tray: Stoppable | None,
        hotkey: Stoppable,
        close_windows: Callable[[], None],
        voice: Closable | None = None,
        *,
        speech: Closable | None = None,
        stop_hotkey: Stoppable | None = None,
    ) -> None:
        self._voice = voice
        self._speech = speech
        self._stop_hotkey = stop_hotkey
        self._session = session
        self._tray = tray
        self._hotkey = hotkey
        self._close_windows = close_windows
        self._lock = threading.Lock()
        self._cleaned = False

    def cleanup(self) -> None:
        """Everything except the windows. Idempotent."""
        with self._lock:
            if self._cleaned:
                return
            self._cleaned = True
        if self._voice is not None:
            self._voice.close()  # the microphone first, then no spoken answer can arrive late
        if self._speech is not None:
            self._speech.close()
        self._session.close()
        if self._tray is not None:
            self._tray.stop()
        self._hotkey.stop()
        if self._stop_hotkey is not None:
            self._stop_hotkey.stop()

    def quit(self) -> None:
        self.cleanup()
        self._close_windows()


class ScriptedSession:
    """Smoke-test stand-in for AgentSession: plays a fixed event sequence, never acts."""

    def __init__(self, sink: Callable[[UiEvent], None]) -> None:
        self._sink = sink
        self._answered = threading.Event()
        self._approval_id = "smoke-1"
        self._question_id = "smoke-q1"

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

    def answer_voice(self, approval_id: str, transcript: str, confidence: float | None) -> None: ...

    def play(self, pause: Callable[[float], None]) -> None:
        sink = self._sink
        sink(protocol.RunStarted(run_id="r1", goal="Покажи файлы в песочнице"))
        pause(1.0)
        for step, status in enumerate(("thinking", "started", "ok")):
            sink(protocol.Progress(run_id="r1", step=step, tool="files.list", status=status))
            pause(0.6)
        sink(
            protocol.QuestionAsk(
                question_id=self._question_id,
                run_id="r1",
                question="Какой файл удалить?",
                options=("old.txt", "new.txt"),
                expires_at="2099-01-01T00:00:00+00:00",
            )
        )
        pause(0.6)
        sink(protocol.QuestionDone(question_id=self._question_id, reason="timeout"))
        sink(protocol.Say(run_id="r1", text="Нужно подтверждение удаления."))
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
    stop_hotkey_spec: str = DEFAULT_STOP_HOTKEY,
    settings_service: SettingsService | None = None,
    voice: VoiceOptions | None = None,
    speech: SpeechOutput | None = None,
) -> int:
    """Open the island and block until it closes. `smoke` seconds: scripted session, then exit."""
    import webview  # lazy: the `ui` extra is optional

    from deskpilot.ui.settings_window import SettingsWindow, voice_note
    from deskpilot.ui.tray import Tray, TrayActions, Win32Tray

    pump = EventPump()
    holder: SessionHolder | None = None
    session: SessionLike
    if smoke:
        session = ScriptedSession(pump.push)
    else:
        session = holder = SessionHolder(session_factory, pump.push, speech)
    settings_window: SettingsWindow | None = None

    def island_sink(event: UiEvent) -> None:
        pump.push(event)
        if isinstance(event, protocol.WakeState) and settings_window is not None:
            settings_window.notify(event)  # the open settings page follows the switch

    shell = WindowShell()
    controller: VoiceController | None = None
    if voice is not None and not smoke:
        from deskpilot.voice.controller import VoiceController

        controller = VoiceController(session, island_sink, voice)
        if holder is not None:
            holder.set_hands_free(controller)
    gate = speech if isinstance(speech, SpeechGate) else None
    if gate is not None and controller is not None:
        gate.attach_mic(controller)
    live = LiveSettings(controller, gate)

    def settings_saved(values: protocol.SettingsValues) -> None:
        if holder is not None:
            holder.settings_saved()
        live.apply(values)

    if settings_service is not None:
        settings_window = SettingsWindow(settings_service, settings_saved)
    switch = (
        WakeSwitch(settings_service, controller, island_sink, voice_note)
        if settings_service is not None and controller is not None
        else None
    )
    emergency_stop = EmergencyStop(session, controller, speech)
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
        js_api=Bridge(
            session,
            pump,
            shell,
            settings_window.open if settings_window is not None else None,
            controller,
            switch,
        ),
    )
    shell.bind(window)
    window.events.closed += pump.detach
    hotkey = win32.HotkeyListener(hotkey_spec, shell.show_chat)
    stop_hotkey = win32.HotkeyListener(stop_hotkey_spec, emergency_stop, hotkey_id=STOP_HOTKEY_ID)

    def close_windows() -> None:
        if settings_window is not None:
            settings_window.close()
        window.destroy()

    def in_thread(action: Callable[[], None]) -> Callable[[], None]:
        """Run on a worker thread: the tray thread must stay free (and quit joins it)."""
        return lambda: threading.Thread(target=action, daemon=True).start()

    tray = Tray(
        TrayActions(
            toggle=shell.toggle,
            new_session=lambda: session.handle(protocol.NewSession()),
            settings=in_thread(settings_window.open) if settings_window else lambda: None,
            quit=in_thread(lambda: lifecycle.quit()),
            stop=in_thread(emergency_stop),
        ),
        Win32Tray(),
    )
    lifecycle = Lifecycle(
        session, tray, hotkey, close_windows, controller, speech=speech, stop_hotkey=stop_hotkey
    )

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
            if not stop_hotkey.start():
                print(
                    f"Аварийная клавиша {stop_hotkey_spec} недоступна (занята другим приложением): "
                    "остановка через значок в трее. Другая комбинация: "
                    "deskpilot ui --stop-hotkey ctrl+alt+x",
                    flush=True,
                )
            tray_ok = tray.start()
            if not tray_ok:
                print("Значок в трее недоступен: окно управляется горячей клавишей.", flush=True)
            if smoke:
                print(f"[smoke] tray icon added: {tray_ok}", flush=True)
            session.start()
            if gate is not None:
                gate.prepare()
            if controller is not None:
                controller.announce()
                controller.start_wake()  # a no-op unless the user enabled the phrase
            if isinstance(session, ScriptedSession):
                _smoke(shell, session, smoke or 0.0, window)
        except Exception:
            print("Не удалось подготовить окно DeskPilot; закрываю его.", flush=True)
            lifecycle.quit()

    try:
        webview.start(boot)
    finally:
        lifecycle.cleanup()
        from deskpilot.adapters.window import stop_foreground_tracker

        stop_foreground_tracker()
        pump.detach()
    return 0
