"""Local text-to-speech: a queued, interruptible engine over offline Windows voices.

Backend: one long-lived, fixed Windows PowerShell worker that uses the WinRT `SpeechSynthesizer`
(OneCore voices, so Russian "Pavel" and "Irina" are available) and plays the WAV from memory with
`System.Media.SoundPlayer`. Requests are base64 JSON lines on its stdin, so the text is data: it is
never part of a script or a command line, and the plain-text synthesis API does not read SSML.
`stop()` kills the worker (it is restarted at once); `close()` kills it for good.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict

MAX_ITEM_CHARS = 300
MAX_QUEUE = 5
_UTTERANCE_TIMEOUT_S = 30.0
_START_TIMEOUT_S = 20.0
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class SpeechError(Exception):
    """Speech could not be produced (no voice, backend crash, timeout)."""


class VoiceInfo(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    language: str  # BCP-47, e.g. "ru-RU"
    engine: str = "onecore"  # "onecore" (WinRT) or "sapi" (System.Speech)


class SpeechOutput(Protocol):
    on_change: Callable[[bool], None] | None  # True: speech began, False: it ended or was stopped

    def speak(self, text: str, language: str) -> bool | None:
        """Queue text; False means it was not queued."""
        ...

    def stop(self) -> None:
        """Silence now and drop everything queued."""
        ...

    @property
    def speaking(self) -> bool: ...

    def close(self) -> None:
        """Stop and release the backend. Idempotent."""
        ...


class NullSpeech:
    """Speech switched off."""

    on_change: Callable[[bool], None] | None = None
    speaking = False

    def speak(self, text: str, language: str) -> bool:
        return False

    def stop(self) -> None:
        return None

    def close(self) -> None:
        return None


class FakeSpeech:
    """Records what would be spoken. `speaking` is whatever a test sets it to."""

    def __init__(self) -> None:
        self.on_change: Callable[[bool], None] | None = None
        self.spoken: list[tuple[str, str]] = []
        self.stops = 0
        self.closed = False
        self.speaking = False

    def speak(self, text: str, language: str) -> None:
        self.spoken.append((clean_for_speech(text), language))

    def stop(self) -> None:
        self.stops += 1
        self.set_speaking(False)

    def set_speaking(self, value: bool) -> None:
        if value != self.speaking:
            self.speaking = value
            if self.on_change is not None:
                self.on_change(value)

    def close(self) -> None:
        self.closed = True


# -- text cleaning -----------------------------------------------------------------------------

_FENCE = re.compile(r"```[^\n]*\n?")
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_PATH = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\)[^\s,;]*|(?:[\w.~-]*[\\/]){2,}[\w.~-]*")
_LINE_MARK = re.compile(r"^\s*(?:#{1,6}\s+|>\s?|[-*+]\s+|\d+[.)]\s+)", re.MULTILINE)
_EMPHASIS = re.compile(r"[*_~`]{1,3}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_SSML = re.compile(r"</?[A-Za-z][^>]*>|[<>&]")


def clean_for_speech(text: str) -> str:
    """Plain speakable text: no markdown, URLs, long paths, markup or control characters."""
    text = _FENCE.sub(" ", text)
    text = _LINK.sub(r"\1", text)
    text = _URL.sub(" ", text)
    text = _PATH.sub(" ", text)
    text = _LINE_MARK.sub("", text)
    text = _EMPHASIS.sub("", text)
    text = _SSML.sub(" ", text)
    text = _CONTROL.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def _shorten(text: str) -> str:
    if len(text) <= MAX_ITEM_CHARS:
        return text
    cut = text[:MAX_ITEM_CHARS]
    space = cut.rfind(" ")
    return (cut[:space] if space > MAX_ITEM_CHARS // 2 else cut).rstrip()


# -- voice choice ------------------------------------------------------------------------------

_PREFERRED_VOICE = {"ru": "irina"}


def pick_voice(voices: list[VoiceInfo], language: str, preferred: str | None = None) -> VoiceInfo:
    """The configured name, else the preferred voice, else any voice of the language."""
    lang = language.lower().split("-")[0]
    matching = [v for v in voices if v.language.lower().split("-")[0] == lang]
    if not matching:
        raise SpeechError("no voice for this language")
    for wanted in (preferred, _PREFERRED_VOICE.get(lang)):
        if wanted:
            for voice in matching:
                if wanted.lower() in voice.name.lower():
                    return voice
    return matching[0]


# -- backend -----------------------------------------------------------------------------------


class SpeechBackend(Protocol):
    def voices(self) -> list[VoiceInfo]: ...

    def play(self, text: str, voice: VoiceInfo, rate: float, on_start: Callable[[], None]) -> None:
        """Synthesize and play, blocking. Raises SpeechError on failure; on_start fires at audio."""
        ...

    def cancel(self) -> None:
        """Silence the current utterance from another thread."""
        ...

    def close(self) -> None: ...


_WORKER_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$synthType = [Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]
$streamType = [Windows.Media.SpeechSynthesis.SpeechSynthesisStream, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
  $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
Add-Type -AssemblyName System.Speech
$synth = New-Object $synthType.FullName
$sapi = New-Object System.Speech.Synthesis.SpeechSynthesizer
foreach ($v in $synthType::AllVoices) { Write-Output ("VOICE`t" + $v.DisplayName + "`t" + $v.Language + "`tonecore") }
foreach ($v in $sapi.GetInstalledVoices()) { $i = $v.VoiceInfo; Write-Output ("VOICE`t" + $i.Name + "`t" + $i.Culture.Name + "`tsapi") }
Write-Output 'READY'
while ($true) {
  $line = [Console]::In.ReadLine()
  if ($null -eq $line) { break }
  try {
    $req = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($line)) | ConvertFrom-Json
    $ms = New-Object IO.MemoryStream
    if ($req.engine -eq 'sapi') {
      $sapi.SelectVoice($req.voice)
      $sapi.Rate = [int][Math]::Max(-10, [Math]::Min(10, [Math]::Round(($req.rate - 1) * 6)))
      $sapi.SetOutputToWaveStream($ms)
      $sapi.Speak([string]$req.text)
      $sapi.SetOutputToNull()
    } else {
      $voice = $synthType::AllVoices | Where-Object { $_.DisplayName -eq $req.voice } | Select-Object -First 1
      if ($null -eq $voice) { throw 'voice not found' }
      $synth.Voice = $voice
      $synth.Options.SpeakingRate = [double]$req.rate
      $task = $asTask.MakeGenericMethod($streamType).Invoke($null, @($synth.SynthesizeTextToStreamAsync([string]$req.text)))
      $task.Wait() | Out-Null
      [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($task.Result).CopyTo($ms)
    }
    $ms.Position = 0
    $player = New-Object Media.SoundPlayer $ms
    $player.Load()
    Write-Output ('STARTED ' + $ms.Length)
    if ($req.play) { $player.PlaySync() }
    Write-Output 'DONE'
  } catch {
    Write-Output ('ERROR ' + ($_.Exception.Message -replace '\s+', ' '))
  }
}
"""  # noqa: E501


def _powershell_exe() -> str:
    root = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
    return str(root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")


class PowerShellBackend:
    """WinRT SpeechSynthesizer in a fixed PowerShell worker. `play=False` synthesizes to memory."""

    def __init__(self, play: bool = True, timeout_s: float = _UTTERANCE_TIMEOUT_S) -> None:
        self._play = play
        self._timeout_s = timeout_s
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._voices: list[VoiceInfo] = []

    def _ensure(self) -> subprocess.Popen[bytes]:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return self._proc
            if sys.platform != "win32":
                raise SpeechError("speech needs Windows")
            encoded = base64.b64encode(_WORKER_SCRIPT.encode("utf-16-le")).decode("ascii")
            argv = [
                _powershell_exe(), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded,
            ]  # fmt: skip
            try:
                proc = subprocess.Popen(  # noqa: S603
                    argv,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    shell=False,
                    creationflags=_CREATE_NO_WINDOW,
                )
            except OSError as exc:
                raise SpeechError("speech backend is not available") from exc
            self._proc = proc
        timer = threading.Timer(_START_TIMEOUT_S, proc.kill)
        timer.start()
        try:
            voices: list[VoiceInfo] = []
            while True:
                line = self._readline(proc)
                if line is None:
                    raise SpeechError("speech backend failed to start")
                if line == "READY":
                    break
                parts = line.split("\t")
                if parts[0] == "VOICE" and len(parts) == 4:
                    voices.append(VoiceInfo(name=parts[1], language=parts[2], engine=parts[3]))
        except SpeechError:
            self._kill(proc)
            raise
        finally:
            timer.cancel()
        self._voices = voices
        return proc

    @staticmethod
    def _readline(proc: subprocess.Popen[bytes]) -> str | None:
        assert proc.stdout is not None
        raw = proc.stdout.readline()
        return raw.decode("utf-8", errors="replace").strip() if raw else None

    @staticmethod
    def _kill(proc: subprocess.Popen[bytes]) -> None:
        try:
            proc.kill()
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        for pipe in (proc.stdin, proc.stdout):
            try:
                if pipe is not None:
                    pipe.close()
            except OSError:
                pass

    def voices(self) -> list[VoiceInfo]:
        self._ensure()
        return list(self._voices)

    def play(self, text: str, voice: VoiceInfo, rate: float, on_start: Callable[[], None]) -> None:
        proc = self._ensure()
        request = {
            "voice": voice.name,
            "engine": voice.engine,
            "rate": rate,
            "text": text,
            "play": self._play,
        }
        payload = base64.b64encode(json.dumps(request).encode("utf-8")) + b"\n"
        timer = threading.Timer(self._timeout_s, proc.kill)
        timer.start()
        try:
            assert proc.stdin is not None
            proc.stdin.write(payload)
            proc.stdin.flush()
            while True:
                line = self._readline(proc)
                if line is None:
                    raise SpeechError("speech backend stopped")
                if line.startswith("STARTED"):
                    on_start()
                elif line == "DONE":
                    return
                elif line.startswith("ERROR"):
                    raise SpeechError(line[6:200] or "synthesis failed")
        except OSError as exc:
            raise SpeechError("speech backend stopped") from exc
        finally:
            timer.cancel()

    def cancel(self) -> None:
        proc = self._proc
        if proc is not None:
            with contextlib.suppress(OSError):
                proc.kill()

    def close(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is not None:
            self._kill(proc)


# -- engine ------------------------------------------------------------------------------------


class WindowsSpeech:
    """Queued speech on one worker thread. Callers never see backend errors."""

    def __init__(
        self,
        backend: SpeechBackend | None = None,
        voice: str | None = None,
        rate: float = 0.95,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        self.on_change: Callable[[bool], None] | None = None
        self._backend: SpeechBackend = backend or PowerShellBackend()
        self._voice = voice
        self._rate = min(max(rate, 0.5), 3.0)
        self._on_error = on_error
        self._cond = threading.Condition()
        self._queue: deque[tuple[str, str]] = deque(maxlen=MAX_QUEUE)
        self._busy = False
        self._closed = False
        self._cancelled = False
        self._error_reported = False
        self.last_latency_s: float | None = None  # dequeue to audio start
        self._thread = threading.Thread(target=self._run, name="deskpilot-tts", daemon=True)
        self._thread.start()

    @property
    def speaking(self) -> bool:
        return self._busy

    def speak(self, text: str, language: str) -> bool:
        clean = _shorten(clean_for_speech(text))
        if not clean:
            return False
        with self._cond:
            if self._closed:
                return False
            self._queue.append((clean, language))
            self._cond.notify()
            return True

    def stop(self) -> None:
        with self._cond:
            self._queue.clear()
            self._cancelled = self._busy
        self._backend.cancel()

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._queue.clear()
            self._cancelled = True
            self._cond.notify_all()
        self._backend.cancel()
        self._thread.join(timeout=10)
        self._backend.close()

    def _emit(self, speaking: bool) -> None:
        if self.on_change is not None:
            with contextlib.suppress(Exception):
                self.on_change(speaking)

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._queue and not self._closed:
                    self._cond.wait()
                if self._closed:
                    return
                text, language = self._queue.popleft()
                was_busy, self._busy, self._cancelled = self._busy, True, False
            if not was_busy:
                self._emit(True)
            self._speak_one(text, language)
            with self._cond:
                if self._queue or self._closed:
                    continue
                self._busy = False
            self._emit(False)

    def _speak_one(self, text: str, language: str) -> None:
        try:
            voice = pick_voice(self._backend.voices(), language, self._voice)
            if self._cancelled:  # stopped while the worker was starting: say nothing
                return
            began = time.perf_counter()
            self._backend.play(text, voice, self._rate, lambda: self._mark(began))
            self._error_reported = False
        except SpeechError as exc:
            if not self._cancelled:
                self._report(str(exc))
        except Exception:  # an unexpected backend crash is reported once  # noqa: BLE001
            if not self._cancelled:
                self._report("speech backend crashed")
        if self._cancelled and not self._closed:
            with contextlib.suppress(Exception):
                self._backend.voices()  # restart the killed worker now, not at the next phrase

    def _mark(self, began: float) -> None:
        self.last_latency_s = time.perf_counter() - began

    def _report(self, message: str) -> None:
        if self._error_reported:
            return
        self._error_reported = True
        if self._on_error is not None:
            with contextlib.suppress(Exception):
                self._on_error(message)
