"""Push-to-talk controller: microphone -> live text -> final transcript -> goal or approval answer.

One capture at a time, always started by an explicit user command (no wake word, no always-on
listening). A capture runs in a worker thread: load the engines (first use only), open the mic,
feed the streaming engine for partial text, stop on the user's stop, on end of speech or at the
length cap, close the mic, then transcribe the whole utterance with the final engine.

The transcript is untrusted text. A goal transcript becomes a `SubmitGoal` exactly like typed
text (shown first, sent on Enter, or sent at once with `auto_submit`). An approval transcript
goes unchanged to `host.answer_voice`, where the approval store alone decides; the controller
never builds a decision. Engines that report no confidence pass 0.0, which always means text.

Final engine for approvals: GigaAM (`SherpaOffline`), because the Vosk digit grammar cannot hear
the confirm word and forces digits out of any speech with high confidence.
"""

from __future__ import annotations

import logging
import math
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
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
    MicSource,
    save_wav,
)
from deskpilot.voice.stt import StreamingRecognizer, Transcriber, VoiceError

if TYPE_CHECKING:
    import numpy as np

log = logging.getLogger(__name__)

PARTIAL_INTERVAL_S = 0.1  # at most 10 partial events per second
NO_AUDIO_S = 3.0  # a source that delivers nothing for this long has failed

Purpose = Literal["goal", "approval"]

_TEXT = {
    "ru": {
        "busy": "Предыдущая задача ещё выполняется.",
        "again": "Микрофон уже занят.",
        "no_speech": "Речь не услышана.",
        "no_audio": "Микрофон не передаёт звук.",
        "failed": "Ошибка распознавания речи.",
        "no_pending": "Нет подтверждения, которое ждёт голосового ответа.",
    },
    "en": {
        "busy": "The previous task is still running.",
        "again": "The microphone is already in use.",
        "no_speech": "No speech heard.",
        "no_audio": "The microphone delivers no audio.",
        "failed": "Speech recognition failed.",
        "no_pending": "No approval is waiting for a spoken answer.",
    },
}


class VoiceHost(Protocol):
    """What the controller needs from the session (or the holder that wraps it)."""

    @property
    def busy(self) -> bool: ...

    def handle(self, command: protocol.UiCommand) -> None: ...

    def answer_voice(self, approval_id: str, transcript: str, confidence: float | None) -> None: ...


@dataclass(frozen=True)
class VoiceOptions:
    language: Literal["ru", "en"] = "ru"
    auto_submit: bool = False  # False: show the text and wait for Enter / the send button
    debug_wav: bool = False  # save each utterance as a WAV in a temp directory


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
    ) -> None:
        self._host = host
        self._sink = sink
        self._options = options or VoiceOptions()
        self._text = _TEXT[self._options.language]
        self._make_streaming = make_streaming
        self._make_final = make_final
        self._make_source = make_source
        self._make_endpointer = make_endpointer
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

    # -- public ---------------------------------------------------------------

    @property
    def active(self) -> bool:
        with self._lock:
            return self._thread is not None

    def announce(self) -> None:
        self._emit(protocol.VoiceReady(auto_submit=self._options.auto_submit))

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
        self.cancel()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout_s)

    # -- start ----------------------------------------------------------------

    def _start(self, purpose: Purpose, approval_id: str | None) -> None:
        if purpose == "goal" and self._host.busy:
            self._emit(protocol.UiError(message=self._text["busy"]))
            return
        with self._lock:
            if self._closed:
                return
            if self._thread is not None:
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
            samples = self._record(purpose, stop, cancel)
            if cancel.is_set():
                return
            if samples is None:
                message = self._text["no_speech"]
                return
            self._state("transcribing", purpose)
            assert self._final is not None  # loaded by _record
            transcript = self._final.transcribe(samples)
            if cancel.is_set():
                return
            if self._debug_dir is not None:
                save_wav(samples, self._debug_dir, uuid.uuid4().hex[:8])
            text = transcript.text.strip()
            if not text:
                message = self._text["no_speech"]
            elif purpose == "goal":
                self._deliver_goal(text[:GOAL_MAX])
            else:
                self._deliver_answer(approval_id, text, transcript.confidence)
        except (VoiceError, AudioError) as exc:
            self._emit(protocol.UiError(message=str(exc)[:500]))
        except Exception:
            log.warning("voice capture failed")
            self._emit(protocol.UiError(message=self._text["failed"]))
        finally:
            with self._lock:
                self._thread = None
            self._state("idle", purpose, message)

    def _record(
        self, purpose: Purpose, stop: threading.Event, cancel: threading.Event
    ) -> np.ndarray | None:
        """Listen until stop, end of speech or the length cap. None: nothing but silence."""
        import numpy

        need_streaming = purpose == "goal" and self._streaming is None
        if need_streaming or self._final is None:
            self._state("loading", purpose)
            if need_streaming:
                self._streaming = self._make_streaming()
            if self._final is None:
                self._final = self._make_final()
        if cancel.is_set():
            return None
        streaming = self._streaming if purpose == "goal" else None
        endpointer = self._make_endpointer()
        source = self._make_source()
        chunks: list[np.ndarray] = []
        try:
            source.start()
            self._state("listening", purpose)
            last_sent, last_text, last_audio = -PARTIAL_INTERVAL_S, "", time.monotonic()
            total = 0
            while not stop.is_set() and total < MAX_UTTERANCE_S * SAMPLE_RATE:
                chunk = source.read(CHUNK_S)
                if chunk is None:
                    if time.monotonic() - last_audio > NO_AUDIO_S:
                        raise AudioError(self._text["no_audio"])
                    continue
                last_audio = time.monotonic()
                chunks.append(chunk)
                total += len(chunk)
                if streaming is not None:
                    streaming.accept(chunk)
                    now = time.monotonic()
                    if now - last_sent >= PARTIAL_INTERVAL_S:
                        last_sent = now
                        text = streaming.partial()[:PARTIAL_MAX]
                        if text != last_text:
                            last_text = text
                            self._emit(protocol.VoicePartial(text=text))
                if endpointer.feed(chunk):
                    break
        finally:
            source.close()
            if streaming is not None:
                streaming.final()  # resets the stream for the next utterance
        heard = endpointer.speech_seen or stop.is_set()  # an explicit stop means "use it"
        if not heard or not chunks or cancel.is_set():
            return None
        return numpy.concatenate(chunks)

    # -- delivery -------------------------------------------------------------

    def _deliver_goal(self, text: str) -> None:
        submitted = self._options.auto_submit and not self._host.busy
        if submitted:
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
