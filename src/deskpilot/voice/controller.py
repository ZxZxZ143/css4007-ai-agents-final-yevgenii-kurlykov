"""Push-to-talk controller: microphone -> live text -> final transcript -> goal or approval answer.

One capture at a time, started by an explicit user command or, only when the hands-free option is
on (see below), by the wake phrase. A capture runs in a worker thread: load the engines (first use
only), open the mic, feed the streaming engine for partial text, stop on the user's stop, on end
of speech or at the length cap, close the mic, then transcribe the whole utterance with the
final engine.

The transcript is untrusted text. A goal transcript becomes a `SubmitGoal` exactly like typed
text (sent at once after the end of speech with `auto_submit`, the default; otherwise shown first
and sent on Enter). An approval transcript
goes unchanged to `host.answer_voice`, where the approval store alone decides; the controller
never builds a decision. Engines that report no confidence pass 0.0, which always means text.

Hands-free (`wake_enabled`, off by default): `start_wake()` runs a listening loop that owns the
microphone, waits for the wake phrase with `WakeDetector` and hands the microphone to a push-to-talk
capture on request, taking it back afterwards (one lock, never two open microphones). The phrase
only starts listening: the goal is submitted at once through `SubmitGoal`, and nothing said
after the phrase can answer an approval. While a run is busy only "<phrase> стоп" acts. Audio
stays in a ring buffer of at most 10 s and the text heard while waiting is never logged or emitted.

Hands-free answers (`listen_for`): while DeskPilot controls the desktop the mouse must not be
touched, so a voice-only approval, or the takeover question, opens the microphone by itself. One
listening thread per request captures utterance after utterance (silence just listens again, an
unclear answer is judged by the approval store) until `stop_listening`, `close` or a failure. It
waits for a running push-to-talk or hands-free capture and for DeskPilot's own speech, uses the
same microphone lock, and a failure is reported to the host, which shows the buttons at once.

Final engine for approvals: GigaAM (`SherpaOffline`), because the Vosk digit grammar cannot hear
the confirm word and forces digits out of any speech with high confidence.
"""

from __future__ import annotations

import logging
import math
import re
import tempfile
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

from deskpilot.ui import protocol
from deskpilot.ui.protocol import GOAL_MAX, PARTIAL_MAX, UiEvent
from deskpilot.voice.audio import (
    CHUNK_S,
    MAX_UTTERANCE_S,
    SAMPLE_RATE,
    AudioError,
    AudioSource,
    Endpointer,
    MicSilent,
    MicSource,
    ZeroWatch,
    save_wav,
)
from deskpilot.voice.correction import correct_goal
from deskpilot.voice.stt import StreamingRecognizer, Transcriber, VoiceError
from deskpilot.voice.wake import (
    DEFAULT_PHRASE,
    MAX_WAIT_UTTERANCE_S,
    PhraseMatcher,
    WakeDetector,
    WakeMatch,
    is_stop,
    validate_phrase,
)

if TYPE_CHECKING:
    import numpy as np

log = logging.getLogger(__name__)

PARTIAL_INTERVAL_S = 0.1  # at most 10 partial events per second
NO_AUDIO_S = 3.0  # a source that delivers nothing for this long has failed
MIC_HANDOVER_S = 3.0  # how long a push-to-talk capture waits for the hands-free loop to let go
RETRY_DELAYS_S = (1.0, 2.0, 4.0, 8.0, 15.0, 30.0)  # back-off after a lost microphone
MAX_MUTED_CAPTURE_S = 20.0  # a hands-free capture gives up after this long deaf to DeskPilot
ECHO_TAIL_S = 0.6  # the microphone stays deaf this long after DeskPilot stopped speaking
FAILURE_PAUSE_S = 60.0  # after a microphone or model failure hands-free answers are not offered

Purpose = Literal["goal", "approval"]
ListenKind = Literal["approval", "answer"]

_TEXT = {
    "ru": {
        "busy": "Предыдущая задача ещё выполняется.",
        "again": "Микрофон уже занят.",
        "no_speech": "Речь не услышана.",
        "no_audio": "Микрофон не передаёт звук.",
        "failed": "Ошибка распознавания речи.",
        "no_pending": "Нет подтверждения, которое ждёт голосового ответа.",
        "waiting": "Жду фразу «{phrase}».",
        "run_busy": "Задача выполняется. Остановить: «{phrase}, стоп».",
        "unheard": "После «{phrase}» ничего не расслышал.",
        "no_goal": "Цель не услышана, снова жду «{phrase}».",
        "mic_lost": "Микрофон недоступен, пробую снова.",
        "muted": "Микрофон передаёт только тишину: он выключен или выбрано не то устройство.",
        "heard_ptt": "Микрофон слышит комнату, жду речь.",
    },
    "en": {
        "busy": "The previous task is still running.",
        "again": "The microphone is already in use.",
        "no_speech": "No speech heard.",
        "no_audio": "The microphone delivers no audio.",
        "failed": "Speech recognition failed.",
        "no_pending": "No approval is waiting for a spoken answer.",
        "waiting": 'Waiting for "{phrase}".',
        "run_busy": 'A task is running. To stop it say "{phrase}, stop".',
        "unheard": 'Heard nothing after "{phrase}".',
        "no_goal": 'No goal heard, waiting for "{phrase}" again.',
        "mic_lost": "The microphone is unavailable, retrying.",
        "muted": "The microphone delivers only silence: it is muted or the wrong device.",
        "heard_ptt": "The microphone hears the room, waiting for speech.",
    },
}


class VoiceHost(Protocol):
    """What the controller needs from the session (or the holder that wraps it)."""

    @property
    def busy(self) -> bool: ...

    def handle(self, command: protocol.UiCommand) -> None: ...

    def answer_voice(self, approval_id: str, transcript: str, confidence: float | None) -> None: ...

    # Optional, looked up defensively: `answer_question(text)`,
    # `listen_failed(kind, item_id)` and `answer_listened(item_id, text, confidence)`.


@dataclass(frozen=True)
class VoiceOptions:
    language: Literal["ru", "en"] = "ru"
    auto_submit: bool = True  # False: show the text and wait for Enter / the send button
    debug_wav: bool = False  # save each utterance as a WAV in a temp directory
    wake_enabled: bool = False  # hands-free: listen for the wake phrase (needs `start_wake`)
    wake_phrase: str = DEFAULT_PHRASE


def _after(matcher: PhraseMatcher, text: str) -> str:
    """The words after the wake phrase in a partial transcript (nothing until it is there)."""
    hit = matcher.find(text)
    return hit.rest if hit else ""


def _aligned_final_rest(matcher: PhraseMatcher, streaming_rest: str, final_text: str) -> str | None:
    """Recover one final letter after an independently detected, near-matching wake phrase."""
    from deskpilot.voice.wake import _distance, sound_key

    words = list(re.finditer(r"[^\W_]+", final_text, re.UNICODE))
    if len(words) <= matcher.words or len(streaming_rest.split()) < 2:
        return None
    wake_key = "".join(sound_key(m.group()) for m in words[: matcher.words])
    if _distance(wake_key, matcher._key, matcher._allowed + 1) > matcher._allowed + 1:
        return None
    candidate = final_text[words[matcher.words].start() :].strip()
    original = streaming_rest.strip()
    if candidate.casefold() == original.casefold():
        return original
    if not candidate or not candidate[-1].isalpha() or not original or not original[-1].isalpha():
        return None
    if candidate[:-1].casefold() != original.casefold():
        return None
    return candidate


def _voice_models_present() -> bool:
    """The packages and the final model that an approval answer needs (nothing is loaded)."""
    import importlib.util

    from deskpilot.voice import models

    if any(importlib.util.find_spec(m) is None for m in ("numpy", "sounddevice", "sherpa_onnx")):
        return False
    return models.is_installed(models.spec_for("final"))


@dataclass
class _Listen:
    """One hands-free listening: what for, which request, and the events of the running capture."""

    kind: ListenKind
    item_id: str
    done: threading.Event
    stop: threading.Event
    cancel: threading.Event
    thread: threading.Thread | None = None


def _default_streaming() -> StreamingRecognizer:
    from deskpilot.voice.stt import SherpaStreaming

    return SherpaStreaming()


def _default_final() -> Transcriber:
    from deskpilot.voice.stt import SherpaOffline

    return SherpaOffline()


class VoiceController:
    def __init__(
        self,
        host: VoiceHost,
        sink: Callable[[UiEvent], None],
        options: VoiceOptions | None = None,
        *,
        make_streaming: Callable[[], StreamingRecognizer] = _default_streaming,
        make_final: Callable[[], Transcriber] = _default_final,
        make_source: Callable[[], AudioSource] = MicSource,
        make_endpointer: Callable[[], Endpointer] = Endpointer,
        debug_dir: Path | None = None,
        models_present: Callable[[], bool] = _voice_models_present,
    ) -> None:
        self._host = host
        self._sink = sink
        self._options = options or VoiceOptions()
        self._text = _TEXT[self._options.language]
        self._make_streaming = make_streaming
        self._make_final = make_final
        self._make_source = make_source
        self._make_endpointer = make_endpointer
        self._models_present = models_present
        self._debug_dir = (
            (debug_dir or Path(tempfile.gettempdir()) / "deskpilot-voice-debug")
            if self._options.debug_wav
            else None
        )
        self._streaming: StreamingRecognizer | None = None
        self._final: Transcriber | None = None
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()  # finish listening and transcribe
        self._cancel = threading.Event()  # finish listening and drop the audio
        self._closed = False
        self._mic = threading.Lock()  # held by whoever has the microphone open
        self._ptt_wanted = threading.Event()  # a push-to-talk capture waits for the microphone
        self._load_lock = threading.Lock()
        self._wake_thread: threading.Thread | None = None
        self._wake_stop = threading.Event()
        self._configure = threading.Lock()
        self._detector: WakeDetector | None = None
        self._hands_free = False  # a capture started by the wake phrase is running
        self._mute_depth = 0
        self._ptt_requests = 0  # counts push-to-talk captures, even ones shorter than a poll
        self._failures = 0
        self._reported = False
        self._last_floor: float | None = None  # room level of the last capture
        self._listen: _Listen | None = None  # hands-free listening for one request
        self._failed_at: float | None = None
        self._unmuted_at: float | None = None

    # -- public ---------------------------------------------------------------

    @property
    def active(self) -> bool:
        with self._lock:
            return self._thread is not None or self._hands_free

    def announce(self) -> None:
        self._emit(protocol.VoiceReady(auto_submit=self._options.auto_submit))

    def set_auto_submit(self, value: bool) -> None:
        """Applies at once to the next spoken goal."""
        with self._lock:
            self._options = replace(self._options, auto_submit=value)

    def handle(self, command: protocol.VoiceCommand) -> None:
        """Never blocks and never raises."""
        try:
            if isinstance(command, protocol.VoiceStart):
                self._start(command.purpose, command.approval_id)
            elif isinstance(command, protocol.VoiceStop):
                self._stop.set()
            elif isinstance(command, protocol.VoiceCancel):
                self.cancel()
        except Exception:
            log.warning("voice command failed")
            self._emit(protocol.UiError(message=self._text["failed"]))

    def cancel(self) -> None:
        self._cancel.set()
        self._stop.set()

    def close(self, timeout_s: float = 5.0) -> None:
        """Stop any capture, release the microphone and join the worker. Idempotent."""
        with self._lock:
            self._closed = True
            thread = self._thread
        self._end_listen(None, timeout_s)
        self.cancel()
        self._join_wake(timeout_s)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout_s)

    # -- start ----------------------------------------------------------------

    def _start(self, purpose: Purpose, approval_id: str | None) -> None:
        if purpose == "goal" and self._host.busy and not self._question_pending():
            self._emit(protocol.UiError(message=self._text["busy"]))
            return
        with self._lock:
            if self._closed:
                return
            if self._thread is not None or self._hands_free:
                self._emit(protocol.UiError(message=self._text["again"]))
                return
            self._stop, self._cancel = threading.Event(), threading.Event()
            self._thread = threading.Thread(
                target=self._capture,
                args=(purpose, approval_id, self._stop, self._cancel),
                name="deskpilot-voice",
                daemon=True,
            )
            thread = self._thread
        thread.start()

    # -- worker ---------------------------------------------------------------

    def _capture(
        self,
        purpose: Purpose,
        approval_id: str | None,
        stop: threading.Event,
        cancel: threading.Event,
    ) -> None:
        message = ""
        try:
            heard = self._hear(purpose, stop, cancel)
            if heard is None:
                message = "" if cancel.is_set() else self._text["no_speech"]
                return
            text = heard[0][:GOAL_MAX] if purpose == "goal" else heard[0]
            if not text:
                message = self._text["no_speech"]
            elif purpose == "goal":
                self._deliver_goal(text)
            else:
                self._deliver_answer(approval_id, text, heard[1])
        except (VoiceError, AudioError) as exc:
            self._emit(protocol.UiError(message=str(exc)[:500]))
        except Exception:
            log.warning("voice capture failed")
            self._emit(protocol.UiError(message=self._text["failed"]))
        finally:
            with self._lock:
                self._thread = None
            self._state("idle", purpose, message)

    def _hear(
        self,
        purpose: Purpose,
        stop: threading.Event,
        cancel: threading.Event,
        deaf: Callable[[], bool] = lambda: False,
    ) -> tuple[str, float | None] | None:
        """One utterance as (text, confidence); None if cancelled or only silence was heard."""
        samples = self._record(purpose, stop, cancel, deaf)
        if cancel.is_set() or samples is None:
            return None
        self._state("transcribing", purpose)
        assert self._final is not None  # loaded by _record
        transcript = self._final.transcribe(samples)
        if cancel.is_set():
            return None
        if self._debug_dir is not None:
            save_wav(samples, self._debug_dir, uuid.uuid4().hex[:8])
        return transcript.text.strip(), transcript.confidence

    def _record(
        self,
        purpose: Purpose,
        stop: threading.Event,
        cancel: threading.Event,
        deaf: Callable[[], bool] = lambda: False,
    ) -> np.ndarray | None:
        """Listen until stop, end of speech or the length cap. None: nothing but silence."""
        import numpy

        need_streaming = purpose == "goal" and self._streaming is None
        if need_streaming or self._final is None:
            self._state("loading", purpose)
            if need_streaming:
                self._load_streaming()
            self._load_final()
        if cancel.is_set():
            return None
        streaming = self._streaming if purpose == "goal" else None
        endpointer = self._make_endpointer()
        endpointer.seed(self._known_floor())
        chunks: list[np.ndarray] = []
        with self._mic_lease():
            source = self._make_source()
            try:
                source.start()
                self._state("listening", purpose)
                self._pump(source, streaming, endpointer, stop, chunks, deaf=deaf)
            finally:
                source.close()
                self._last_floor = endpointer.level.floor
                if streaming is not None:
                    streaming.final()  # resets the stream for the next utterance
        heard = endpointer.speech_seen or stop.is_set()  # an explicit stop means "use it"
        if not heard or not chunks or cancel.is_set():
            return None
        return numpy.concatenate(chunks)

    def _known_floor(self) -> float | None:
        """The last measured room level: the wake detector's, else the last capture's."""
        detector = self._detector
        floor = detector.floor if detector is not None else None
        return floor if floor is not None else self._last_floor

    @property
    def wake_enabled(self) -> bool:
        return self._options.wake_enabled

    def _pump(
        self,
        source: AudioSource,
        streaming: StreamingRecognizer | None,
        endpointer: Endpointer,
        stop: threading.Event,
        chunks: list[np.ndarray],
        show: Callable[[str], str] = lambda text: text,
        deaf: Callable[[], bool] = lambda: False,
    ) -> None:
        """Read chunks into `chunks` (and the streaming engine) until stop, end of speech or cap.

        While `deaf()` (DeskPilot is speaking) chunks are read and dropped; what was captured
        before stays. Deaf for longer than `MAX_MUTED_CAPTURE_S` ends the capture.
        """
        last_sent, last_text, last_audio = -PARTIAL_INTERVAL_S, "", time.monotonic()
        deaf_since: float | None = None
        zeros = ZeroWatch()
        total = sum(len(c) for c in chunks)
        while not stop.is_set() and total < MAX_UTTERANCE_S * SAMPLE_RATE:
            chunk = source.read(CHUNK_S)
            if chunk is None:
                if time.monotonic() - last_audio > NO_AUDIO_S:
                    raise AudioError(self._text["no_audio"])
                continue
            last_audio = time.monotonic()
            if zeros.dead(chunk):
                raise MicSilent(self._text["muted"])
            if deaf():
                deaf_since = deaf_since or last_audio
                if last_audio - deaf_since > MAX_MUTED_CAPTURE_S:
                    break
                continue
            deaf_since = None
            chunks.append(chunk)
            total += len(chunk)
            if streaming is not None:
                streaming.accept(chunk)
                now = time.monotonic()
                if not last_text or now - last_sent >= PARTIAL_INTERVAL_S:
                    text = show(streaming.partial())[:PARTIAL_MAX]
                    if text and text != last_text:
                        last_sent = now
                        last_text = text
                        self._emit(protocol.VoicePartial(text=text))
            if endpointer.feed(chunk):
                break

    def _load_streaming(self) -> StreamingRecognizer:
        with self._load_lock:
            if self._streaming is None:
                self._streaming = self._make_streaming()
            return self._streaming

    def _load_final(self) -> Transcriber:
        with self._load_lock:
            if self._final is None:
                self._final = self._make_final()
            return self._final

    @contextmanager
    def _mic_lease(self) -> Iterator[None]:
        """The microphone for one push-to-talk capture: the hands-free loop lets go and returns."""
        self._ptt_requests += 1
        self._ptt_wanted.set()
        try:
            if not self._mic.acquire(timeout=MIC_HANDOVER_S):
                raise AudioError(self._text["again"])
            try:
                yield
            finally:
                self._mic.release()
        finally:
            self._ptt_wanted.clear()

    # -- hands-free -------------------------------------------------------------

    def start_wake(self) -> None:
        """Start the hands-free loop (needs `wake_enabled`). Idempotent; never blocks."""
        if not self._options.wake_enabled:
            self._wake_emit("off")
            return
        check = validate_phrase(self._options.wake_phrase, self._options.language)
        if not check.ok:
            self._emit(protocol.UiError(message=check.reason))
            self._wake_emit("error", check.reason)
            return
        with self._lock:
            if self._closed or (self._wake_thread is not None and not self._wake_stop.is_set()):
                return
            self._wake_stop = threading.Event()
            self._wake_thread = threading.Thread(
                target=self._wake_main,
                args=(self._wake_stop, check.phrase),
                name="deskpilot-wake",
                daemon=True,
            )
            thread = self._wake_thread
        thread.start()

    def stop_wake(self, timeout_s: float = 5.0) -> None:
        """Stop listening for the phrase and release the microphone. Idempotent."""
        self._join_wake(timeout_s)

    def configure_wake(self, enabled: bool, phrase: str, timeout_s: float = 5.0) -> None:
        """Change the wake options at run time: stop the loop, then start it again if enabled."""
        with self._configure:
            self.stop_wake(timeout_s)
            with self._lock:
                self._options = replace(self._options, wake_enabled=enabled, wake_phrase=phrase)
                self._detector = None  # it was built for the old phrase
            self.start_wake()

    def mute(self) -> None:
        """DeskPilot starts speaking: the wake loop ignores audio until `unmute`. A counter."""
        with self._lock:
            self._mute_depth += 1
        if self._detector is not None:
            self._detector.mute()

    def unmute(self) -> None:
        """DeskPilot stopped speaking; the wake loop stays deaf for a short echo tail."""
        with self._lock:
            if self._mute_depth == 0:
                return
            self._mute_depth -= 1
            self._unmuted_at = time.monotonic()
        if self._detector is not None:
            self._detector.unmute()

    def _deaf(self) -> bool:
        return self._detector is not None and self._detector.muted

    def _speaking(self) -> bool:
        """DeskPilot is speaking (or has just stopped): its own voice must not be heard."""
        with self._lock:
            tail = (
                self._unmuted_at is not None and time.monotonic() - self._unmuted_at < ECHO_TAIL_S
            )
            return self._mute_depth > 0 or tail or self._deaf()

    # -- hands-free answers -----------------------------------------------------

    def hands_free_ready(self) -> bool:
        """Whether a request may be answered by voice now: models present, no recent failure."""
        with self._lock:
            if self._closed:
                return False
            failed = (
                self._failed_at is not None and time.monotonic() - self._failed_at < FAILURE_PAUSE_S
            )
        try:
            return not failed and bool(self._models_present())
        except Exception:
            return False

    def listen_for(self, kind: ListenKind, item_id: str) -> None:
        """Open the microphone by itself for this request, until `stop_listening` or a failure.

        "approval": utterances go to `host.answer_voice`. "answer": texts go to
        `host.answer_listened` (the takeover question) until it takes one. Never blocks. Replaces
        an older listening.
        """
        self._end_listen(None, 2.0)
        with self._lock:
            if self._closed:
                return
            listen = _Listen(kind, item_id, threading.Event(), threading.Event(), threading.Event())
            listen.thread = threading.Thread(
                target=self._listen_loop, args=(listen,), name="deskpilot-listen", daemon=True
            )
            self._listen = listen
        listen.thread.start()

    def stop_listening(self, item_id: str) -> None:
        """The request is settled, stopped or timed out: close the microphone. Idempotent."""
        self._end_listen(item_id, 2.0)

    def _end_listen(self, item_id: str | None, timeout_s: float) -> None:
        with self._lock:
            listen = self._listen
            if listen is None or (item_id is not None and listen.item_id != item_id):
                return
            self._listen = None
            listen.done.set()
            listen.stop.set()
            listen.cancel.set()  # drops the audio of a capture in progress
        thread = listen.thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout_s)

    def _listen_loop(self, listen: _Listen) -> None:
        try:
            while not listen.done.is_set():
                if self._speaking() or not self._claim(listen):
                    listen.done.wait(0.1)
                    continue
                try:
                    heard = self._hear("approval", listen.stop, listen.cancel, self._speaking)
                finally:
                    with self._lock:
                        self._thread = None
                    self._state("idle", "approval")
                if heard is None or not heard[0] or listen.done.is_set():
                    continue  # silence (or a dropped capture): listen again
                self._deliver_listened(listen, *heard)
        except Exception as exc:
            if not isinstance(exc, VoiceError | AudioError):
                log.warning("hands-free listening failed")
            self._listen_failed(listen)
        finally:
            with self._lock:
                if self._listen is listen:
                    self._listen = None
            listen.done.set()

    def _claim(self, listen: _Listen) -> bool:
        """Take the capture slot if no other capture runs; fresh events for this capture."""
        with self._lock:
            if listen.done.is_set() or self._closed or self._thread is not None or self._hands_free:
                return False
            listen.stop, listen.cancel = threading.Event(), threading.Event()
            self._stop, self._cancel = listen.stop, listen.cancel
            self._thread = threading.current_thread()
            return True

    def _deliver_listened(self, listen: _Listen, text: str, confidence: float | None) -> None:
        if listen.kind == "approval":
            self._deliver_answer(listen.item_id, text, confidence)
            return
        answer = getattr(self._host, "answer_listened", None)
        self._emit(protocol.VoiceFinal(purpose="approval", text=text[:PARTIAL_MAX]))
        if callable(answer) and answer(listen.item_id, text, confidence):
            listen.done.set()  # an unclear answer is asked again by the agent

    def _listen_failed(self, listen: _Listen) -> None:
        """The microphone or a model failed: stop trying for a while, tell the host (buttons)."""
        with self._lock:
            self._failed_at = time.monotonic()
        if listen.done.is_set():
            return
        report = getattr(self._host, "listen_failed", None)
        if callable(report):
            try:
                report(listen.kind, listen.item_id)
            except Exception:
                log.warning("voice failure report failed")

    def _join_wake(self, timeout_s: float) -> None:
        with self._lock:
            thread, hands_free = self._wake_thread, self._hands_free
        self._wake_stop.set()
        if hands_free:
            self.cancel()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout_s)

    def _wake_main(self, wake_stop: threading.Event, phrase: str) -> None:
        try:
            while not wake_stop.is_set():
                if self._ptt_wanted.is_set() or not self._mic.acquire(timeout=0.1):
                    wake_stop.wait(0.05)
                    continue
                delay = 0.0
                try:
                    self._listen_for_phrase(wake_stop, phrase)
                except VoiceError as exc:  # models missing: retrying would not help
                    self._emit(protocol.UiError(message=str(exc)[:500]))
                    self._state("idle", "goal", str(exc)[:200])
                    self._wake_emit("unavailable", str(exc))
                    return
                except Exception as exc:  # a lost device or a bug: retry with back-off
                    if not isinstance(exc, AudioError):
                        log.warning("hands-free listening failed")
                    message = str(exc) if isinstance(exc, MicSilent) else self._text["mic_lost"]
                    if not self._reported:
                        self._reported = True
                        self._emit(protocol.UiError(message=message))
                    self._state("idle", "goal", message)
                    self._wake_emit("error", message)
                    delay = RETRY_DELAYS_S[min(self._failures, len(RETRY_DELAYS_S) - 1)]
                    self._failures += 1
                finally:
                    self._mic.release()  # before any waiting: push-to-talk must be able to start
                if delay:
                    self._back_off(wake_stop, delay)
        finally:
            with self._lock:
                if self._wake_thread is threading.current_thread():
                    self._wake_thread = None
            self._state("idle", "goal")
            if not self._options.wake_enabled:
                self._wake_emit("off")

    def _back_off(self, wake_stop: threading.Event, delay_s: float) -> None:
        """Wait before reopening the microphone; stop or a push-to-talk request ends it early."""
        end, requests = time.monotonic() + delay_s, self._ptt_requests
        while time.monotonic() < end and self._ptt_requests == requests:
            if wake_stop.wait(0.05):
                return

    def _listen_for_phrase(self, wake_stop: threading.Event, phrase: str) -> None:
        """Own the microphone until stop or a push-to-talk request; raises if the device fails."""
        detector = self._detector
        if detector is None:
            self._state("loading", "goal")
            self._wake_emit("loading")
            detector = WakeDetector(phrase, self._load_streaming())
            with self._lock:
                if wake_stop.is_set():  # replaced meanwhile: its phrase may be the old one
                    return
                self._detector = detector
                muted = self._mute_depth
            for _ in range(muted):
                detector.mute()
        source = self._make_source()
        ring: deque[tuple[int, np.ndarray]] = deque(maxlen=round(MAX_WAIT_UTTERANCE_S / CHUNK_S))
        try:
            source.start()
            detector.reset()
            self._waiting(phrase)
            total, last_audio, zeros = 0, time.monotonic(), ZeroWatch()
            while not wake_stop.is_set() and not self._ptt_wanted.is_set():
                chunk = source.read(CHUNK_S)
                if chunk is None:
                    if time.monotonic() - last_audio > NO_AUDIO_S:
                        raise AudioError(self._text["no_audio"])
                    continue
                last_audio = time.monotonic()
                if zeros.dead(chunk):
                    raise MicSilent(self._text["muted"])
                self._failures, self._reported = 0, False
                ring.append((total, chunk))
                total += len(chunk)
                match = detector.feed(chunk)
                if match is None:
                    continue
                self._after_phrase(source, detector, match, list(ring), phrase)
                ring.clear()
                total = 0
                detector.reset()
                self._waiting(phrase)
        finally:
            source.close()
            ring.clear()
            detector.reset()  # nothing heard while waiting is kept across a handover

    def _waiting(self, phrase: str) -> None:
        text = self._text["waiting"].format(phrase=phrase)[:200]
        self._state("idle", "goal", text)
        self._wake_emit("waiting", text)

    def _after_phrase(
        self,
        source: AudioSource,
        detector: WakeDetector,
        match: WakeMatch,
        ring: list[tuple[int, np.ndarray]],
        phrase: str,
    ) -> None:
        stop, cancel = threading.Event(), threading.Event()
        with self._lock:
            if self._closed:
                return
            self._stop, self._cancel = stop, cancel
            self._hands_free = True
        try:
            self._hands_free_capture(source, detector, match, ring, phrase, stop, cancel)
        except (AudioError, VoiceError) as exc:
            self._state("idle", "goal", str(exc)[:200] or self._text["failed"])
            raise
        except Exception:
            log.warning("hands-free capture failed")
            self._emit(protocol.UiError(message=self._text["failed"]))
            self._state("idle", "goal", self._text["failed"])
        finally:
            with self._lock:
                self._hands_free = False

    def _hands_free_capture(
        self,
        source: AudioSource,
        detector: WakeDetector,
        match: WakeMatch,
        ring: list[tuple[int, np.ndarray]],
        phrase: str,
        stop: threading.Event,
        cancel: threading.Event,
    ) -> None:
        """The words after the phrase (same utterance, or the next one) become the goal."""
        import numpy

        matcher = detector.matcher
        streaming = self._load_streaming()
        limited = bool(self._host.busy) and not self._question_pending()
        self._state("listening", "goal")
        self._wake_emit("listening")
        chunks = [c for at, c in ring if at + len(c) > match.start_sample]
        endpointer = self._make_endpointer()
        endpointer.seed(self._known_floor())  # the room before the phrase, never speech
        if not any(endpointer.feed(c) for c in chunks):
            self._pump(
                source,
                streaming,
                endpointer,
                stop,
                chunks,
                lambda t: _after(matcher, t),
                self._deaf,
            )
        heard = matcher.find(streaming.final().text)  # resets the stream
        rest = max(heard.rest if heard else "", match.rest, key=len)
        if cancel.is_set():
            return
        if limited:  # a run is busy (or an approval waits): only the stop word acts
            if is_stop(rest):
                self._host.handle(protocol.Stop())
            else:
                self._state("idle", "goal", self._text["run_busy"].format(phrase=phrase)[:200])
            return
        self._state("transcribing", "goal")
        final_text = self._load_final().transcribe(numpy.concatenate(chunks)).text
        again = matcher.find(final_text)
        if again:
            rest = again.rest
        elif rest:
            rest = _aligned_final_rest(matcher, rest, final_text)
            if rest is None:
                return
        if cancel.is_set():
            return
        if not rest.strip():
            rest = self._next_utterance(source, streaming, stop, cancel, phrase, detector.floor)
        if rest and not cancel.is_set():
            self._deliver_hands_free(rest[:GOAL_MAX], phrase)

    def _next_utterance(
        self,
        source: AudioSource,
        streaming: StreamingRecognizer,
        stop: threading.Event,
        cancel: threading.Event,
        phrase: str,
        floor: float | None = None,
    ) -> str:
        """The phrase came alone: listen for the goal; too long a silence means back to waiting."""
        import numpy

        self._state("listening", "goal")
        endpointer, chunks = self._make_endpointer(), []
        endpointer.seed(floor)
        try:
            self._pump(source, streaming, endpointer, stop, chunks, deaf=self._deaf)
        finally:
            streaming.final()
        if cancel.is_set():
            return ""
        if not (endpointer.speech_seen or stop.is_set()) or not chunks:
            self._state("idle", "goal", self._text["no_goal"].format(phrase=phrase)[:200])
            return ""
        self._state("transcribing", "goal")
        text = self._load_final().transcribe(numpy.concatenate(chunks)).text.strip()
        if not text:
            self._state("idle", "goal", self._text["unheard"].format(phrase=phrase)[:200])
        return text

    def _deliver_hands_free(self, text: str, phrase: str) -> None:
        """Submit at once through the normal path. Never an approval answer."""
        if is_stop(text):
            self._host.handle(protocol.Stop())
        elif self._question_pending():
            self._host.answer_question(text)  # type: ignore[attr-defined]
            self._emit(protocol.VoiceFinal(purpose="goal", text=text, submitted=True))
        elif self._host.busy or self._listen is not None:  # a request waits for its own answer
            self._state("idle", "goal", self._text["run_busy"].format(phrase=phrase)[:200])
        else:
            text, needs_review = correct_goal(text)
            if not needs_review:
                self._host.handle(protocol.SubmitGoal(text=text))
            self._emit(protocol.VoiceFinal(purpose="goal", text=text, submitted=not needs_review))

    def _question_pending(self) -> bool:
        """Optional host hook `awaiting_answer` + `answer_question(text)`, looked up defensively."""
        try:
            return bool(getattr(self._host, "awaiting_answer", False)) and callable(
                getattr(self._host, "answer_question", None)
            )
        except Exception:
            return False

    # -- delivery -------------------------------------------------------------

    def _deliver_goal(self, text: str) -> None:
        asked = self._question_pending()
        needs_review = False
        if not asked:
            text, needs_review = correct_goal(text)
        submitted = (
            self._options.auto_submit and not needs_review and (asked or not self._host.busy)
        )
        if submitted and asked:
            self._host.answer_question(text)  # type: ignore[attr-defined]  # never an approval
        elif submitted:
            self._host.handle(protocol.SubmitGoal(text=text))
        self._emit(protocol.VoiceFinal(purpose="goal", text=text, submitted=submitted))

    def _deliver_answer(self, approval_id: str | None, text: str, confidence: float | None) -> None:
        if approval_id is None:
            self._emit(protocol.UiError(message=self._text["no_pending"]))
            return
        self._emit(protocol.VoiceFinal(purpose="approval", text=text[:PARTIAL_MAX]))
        valid = isinstance(confidence, float) and math.isfinite(confidence)
        self._host.answer_voice(approval_id, text, confidence if valid else 0.0)

    # -- output ---------------------------------------------------------------

    def _wake_emit(self, state: str, message: str = "") -> None:
        self._emit(
            protocol.WakeState(
                state=state,  # type: ignore[arg-type]
                enabled=self._options.wake_enabled,
                phrase=self._options.wake_phrase,
                message=message[:200],
            )
        )

    def _state(self, state: str, purpose: Purpose, message: str = "") -> None:
        self._emit(
            protocol.VoiceState(
                state=state,  # type: ignore[arg-type]
                purpose=purpose,
                message=message,
            )
        )

    def _emit(self, event: UiEvent) -> None:
        try:
            self._sink(event)
        except Exception:
            log.warning("voice event sink failed")
