# ruff: noqa: E501  (the message tables are long plain sentences)
"""`deskpilot voice mic-check`: a manual microphone test. Nothing is stored or logged.

Two phases on the default input: a quiet one (room level) and one where the user says the wake
phrase and a short goal. It reports the device, the levels, whether speech was detected and
whether the wake phrase was recognized, then one plain line per problem. The recognized text is
never printed, only whether the phrase was in it. Audio stays in memory and is dropped.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from deskpilot.settings import SettingsError, load_settings
from deskpilot.voice.audio import (
    ABS_MIN,
    CHUNK_S,
    CHUNK_SAMPLES,
    AudioError,
    AudioSource,
    Endpointer,
    MicSource,
    rms_of,
)
from deskpilot.voice.stt import StreamingRecognizer, VoiceError
from deskpilot.voice.wake import DEFAULT_PHRASE, WakeDetector

if TYPE_CHECKING:
    import numpy as np

QUIET_S = 2.0
NOISY_ROOM = 0.02
WEAK_MARGIN = 2.0  # speech peak over room level below this: hard to tell apart
NO_AUDIO_S = 3.0

_TEXT = {
    "ru": {
        "device": "Устройство ввода: {name}",
        "quiet": "Помолчите {s:.0f} с: измеряю шум комнаты…",
        "speak": "Скажите «{phrase}, открой блокнот» ({s:.0f} с)…",
        "noise": "Шум комнаты (RMS): {v:.4f}",
        "speech": "Уровень речи (RMS, пик): {v:.4f}",
        "detected": "Речь обнаружена: {v}",
        "wake": "Фраза «{phrase}» распознана: {v}",
        "yes": "да",
        "no": "нет",
        "skipped": "не проверено (нет моделей или пакета: deskpilot voice download)",
        "failed": "Ошибка микрофона: {m}",
        "ok": "Проблем не найдено.",
        "muted": "Проблема: микрофон передаёт только нули. Он выключен в Windows или выбрано не то устройство.",
        "loud": "Проблема: в комнате шумно, фраза и конец речи определяются хуже. Закройте окно, выключите вентилятор или говорите ближе.",
        "quiet_speech": "Проблема: речь не слышна или слишком тихая. Поднимите уровень микрофона в Windows или говорите ближе.",
        "weak": "Проблема: речь лишь немного громче шума. Поднимите уровень микрофона в Windows или говорите ближе.",
        "no_wake": "Проблема: фраза не распознана. Скажите её чётко и без паузы перед следующими словами.",
    },
    "en": {
        "device": "Input device: {name}",
        "quiet": "Stay quiet for {s:.0f} s: measuring the room…",
        "speak": 'Say "{phrase}, open notepad" ({s:.0f} s)…',
        "noise": "Room level (RMS): {v:.4f}",
        "speech": "Speech level (RMS, peak): {v:.4f}",
        "detected": "Speech detected: {v}",
        "wake": 'Phrase "{phrase}" recognized: {v}',
        "yes": "yes",
        "no": "no",
        "skipped": "not checked (no models or package: deskpilot voice download)",
        "failed": "Microphone error: {m}",
        "ok": "No problems found.",
        "muted": "Problem: the microphone delivers only zeros. It is muted in Windows or the wrong device is selected.",
        "loud": "Problem: the room is noisy, the phrase and the end of speech are harder to find. Close the window, turn off the fan or speak closer.",
        "quiet_speech": "Problem: speech is not heard or too quiet. Raise the microphone level in Windows or speak closer.",
        "weak": "Problem: speech is only a little louder than the room. Raise the microphone level in Windows or speak closer.",
        "no_wake": "Problem: the phrase was not recognized. Say it clearly, without a pause before the next words.",
    },
}  # fmt: skip


def _read(source: AudioSource, count: int, sink: Callable[[np.ndarray], None]) -> None:
    """Read `count` chunks; a source that sends nothing for a few seconds has failed."""
    got, last = 0, time.monotonic()
    while got < count:
        chunk = source.read(CHUNK_S)
        if chunk is None:
            if time.monotonic() - last > NO_AUDIO_S:
                raise AudioError("no audio")
            continue
        last = time.monotonic()
        got += 1
        sink(chunk)


def _recognizer(make: Callable[[], StreamingRecognizer] | None) -> StreamingRecognizer | None:
    try:
        if make is None:
            from deskpilot.voice.stt import SherpaStreaming

            return SherpaStreaming()
        return make()
    except (ImportError, VoiceError, OSError):
        return None


def run(
    seconds: float,
    settings_path: Path | None,
    stdout: TextIO,
    *,
    make_source: Callable[[], AudioSource] = MicSource,
    make_streaming: Callable[[], StreamingRecognizer] | None = None,
) -> int:
    import numpy

    try:
        settings = load_settings(settings_path).settings
        language, phrase = settings.language, settings.wake_phrase
    except SettingsError:
        language, phrase = "ru", DEFAULT_PHRASE
    text = _TEXT[language]

    def say(line: str) -> None:
        print(line, file=stdout, flush=True)

    seconds = min(max(seconds, 2.0), 30.0)
    recognizer = _recognizer(make_streaming)
    detector = WakeDetector(phrase, recognizer) if recognizer is not None else None
    woke = False
    endpointer = Endpointer()
    levels: list[list[float]] = [[], []]
    nonzero = False
    source = make_source()
    try:
        source.start()
        say(text["device"].format(name=getattr(source, "device_name", "") or "?"))
        phases = ((QUIET_S, "quiet", {}), (seconds, "speak", {"phrase": phrase}))
        for index, (length, key, extra) in enumerate(phases):
            say(text[key].format(s=length, **extra))

            def take(chunk: np.ndarray, index: int = index) -> None:
                nonlocal woke, nonzero
                nonzero = nonzero or bool(chunk.any())
                levels[index].append(rms_of(chunk))
                if index == 0:
                    endpointer.level.observe(levels[0][-1])  # learn the room first
                else:
                    endpointer.feed(chunk)
                if detector is not None and detector.feed(chunk) is not None:
                    woke = True

            _read(source, round(length / CHUNK_S), take)
        if detector is not None and not woke:  # let a finished utterance end and be decoded
            silence = numpy.zeros(CHUNK_SAMPLES, "float32")
            woke = any(detector.feed(silence) is not None for _ in range(12))
    except (AudioError, OSError) as exc:
        say(text["failed"].format(m=str(exc)[:200]))
        return 1
    finally:
        source.close()
        if detector is not None:
            detector.reset()

    noise = sum(levels[0]) / max(len(levels[0]), 1)
    peak = float(numpy.percentile(levels[1], 95)) if levels[1] else 0.0
    heard = endpointer.speech_seen
    yes, no = text["yes"], text["no"]
    say(text["noise"].format(v=noise))
    say(text["speech"].format(v=peak))
    say(text["detected"].format(v=yes if heard else no))
    say(
        text["wake"].format(
            phrase=phrase, v=text["skipped"] if detector is None else (yes if woke else no)
        )
    )
    problems = []
    if not nonzero:
        problems.append("muted")
    else:
        if noise > NOISY_ROOM:
            problems.append("loud")
        if not heard or peak < ABS_MIN:
            problems.append("quiet_speech")
        elif peak < WEAK_MARGIN * noise:
            problems.append("weak")
        if heard and detector is not None and not woke:
            problems.append("no_wake")
    for key in problems or ["ok"]:
        say(text[key])
    return 0 if not problems else 1
