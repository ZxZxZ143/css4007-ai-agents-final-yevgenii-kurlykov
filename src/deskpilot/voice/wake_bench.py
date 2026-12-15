"""Synthetic speech for wake phrase measurements (never played, never committed).

Windows voices render text to WAV files in a temporary directory: SAPI (System.Speech) and
OneCore (WinRT) through one fixed PowerShell script that reads its work from a JSON file, so no
text is ever interpolated into a command. The result is synthetic speech, not a real
microphone: it shows relative behaviour, not what a person in a room will get.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
import wave
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from deskpilot.voice.audio import SAMPLE_RATE

if TYPE_CHECKING:
    import numpy as np

Engine = Literal["sapi", "onecore"]

_PS_SCRIPT = """\
param([string]$Spec)
Add-Type -AssemblyName System.Speech
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Media.SpeechSynthesis.SpeechSynthesizer,Windows.Media.SpeechSynthesis,ContentType=WindowsRuntime]
[void][Windows.Storage.Streams.DataReader,Windows.Storage.Streams,ContentType=WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
  $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) {
  $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(-1) | Out-Null; $t.Result
}
$items = Get-Content -Raw -Encoding UTF8 $Spec | ConvertFrom-Json
foreach ($item in $items) {
  if ($item.engine -eq 'sapi') {
    $synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
    $synth.SelectVoice($item.voice)
    $synth.Rate = [int]$item.rate
    $format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
      16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
      [System.Speech.AudioFormat.AudioChannel]::Mono)
    $synth.SetOutputToWaveFile($item.path, $format)
    $synth.Speak($item.text)
    $synth.Dispose()
  } else {
    $synth = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer
    $synth.Voice = [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices |
      Where-Object { $_.DisplayName -like "*$($item.voice)*" } | Select-Object -First 1
    $synth.Options.SpeakingRate = [double]$item.rate
    $stream = Await ($synth.SynthesizeTextToStreamAsync($item.text)) `
      ([Windows.Media.SpeechSynthesis.SpeechSynthesisStream])
    $reader = New-Object Windows.Storage.Streams.DataReader($stream)
    [void](Await ($reader.LoadAsync([uint32]$stream.Size)) ([uint32]))
    $bytes = New-Object byte[] $stream.Size
    $reader.ReadBytes($bytes)
    [IO.File]::WriteAllBytes($item.path, $bytes)
  }
}
"""


class Voice(BaseModel):
    engine: Engine
    name: str  # SAPI voice name, or a part of the OneCore display name


class Job(BaseModel):
    voice: Voice
    rate: float  # SAPI: -10..10; OneCore: 0.5..6.0 (1.0 is normal)
    text: str


VOICES: tuple[Voice, ...] = (
    Voice(engine="sapi", name="Microsoft Irina Desktop"),
    Voice(engine="onecore", name="Pavel"),
    Voice(engine="onecore", name="Irina"),
)
RATES: dict[Engine, tuple[float, ...]] = {"sapi": (-2, 0, 2), "onecore": (0.85, 1.0, 1.25)}


def read_any_wav(path: Path) -> np.ndarray:
    """float32 mono 16 kHz from a 16-bit PCM WAV of any sample rate (linear resampling)."""
    import numpy

    with wave.open(str(path), "rb") as wav:
        rate, channels = wav.getframerate(), wav.getnchannels()
        raw = wav.readframes(wav.getnframes())
    data = numpy.frombuffer(raw, dtype="<i2").astype(numpy.float32) / 32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    if rate != SAMPLE_RATE:
        target = int(len(data) * SAMPLE_RATE / rate)
        data = numpy.interp(
            numpy.linspace(0, len(data) - 1, target), numpy.arange(len(data)), data
        ).astype(numpy.float32)
    return data


def synthesize(jobs: list[Job], directory: Path) -> list[np.ndarray]:
    """Render every job to a WAV in `directory` and return the 16 kHz samples."""
    paths = [directory / f"{i:04d}.wav" for i in range(len(jobs))]
    spec = [
        {
            "engine": j.voice.engine,
            "voice": j.voice.name,
            "rate": j.rate,
            "text": j.text,
            "path": str(p),
        }
        for j, p in zip(jobs, paths, strict=True)
    ]
    with tempfile.TemporaryDirectory() as tmp:
        script, spec_file = Path(tmp) / "tts.ps1", Path(tmp) / "spec.json"
        script.write_text(_PS_SCRIPT, encoding="utf-8-sig")
        spec_file.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
             str(spec_file)],
            check=True,
            capture_output=True,
            timeout=1800,
        )  # fmt: skip
    return [read_any_wav(p) for p in paths]


# ---- corpus ----------------------------------------------------------------------------------

PHRASE = "Джарвис"
WAKE_TEXTS = (
    "Джарвис",
    "Джарвис, открой блокнот",
    "Привет, Джарвис, найди причину ошибки установки",
    "Джарвис, покажи погоду на завтра",
)
SIMILAR = ("сервис", "Дарвин", "джаз", "Борис", "нарцисс", "Жар-птица")
SENTENCES = (
    "Сервис не отвечает уже целый час, придётся звонить в поддержку.",
    "Дарвин плыл на корабле почти пять лет и собрал огромную коллекцию.",
    "Джаз по вечерам играют в маленьком клубе недалеко от моего дома.",
    "Борис сказал, что завтра встреча переносится на два часа дня.",
    "Нарцисс расцвёл на подоконнике раньше, чем мы ожидали весной.",
    "Жар-птица улетела за синее море, а царевич остался ни с чем.",
    "Сервис доставки привёз заказ быстрее обычного и без опозданий.",
    "Борис открыл браузер и начал искать причину ошибки установки.",
    "Дарвин написал книгу о происхождении видов путём естественного отбора.",
    "Джаз и блюз зародились в Америке, но стали известны по всему миру.",
    "Жар-птица стала символом сказки, которую знают с самого детства.",
    "Нарцисс любовался своим отражением в воде и не заметил подкравшуюся беду.",
    "Открой, пожалуйста, окно, в комнате стало слишком душно.",
    "Найди в интернете расписание поездов до Санкт-Петербурга на пятницу.",
    "Завтра с утра обещают дождь, поэтому лучше взять с собой зонт.",
    "Я забыл пароль от почты и теперь не могу войти в свой аккаунт.",
    "Нужно закончить отчёт до конца недели и отправить его руководителю.",
    "Мы вчера ходили в музей и долго рассматривали старинные карты.",
    "Компьютер работает медленно, возможно, закончилось место на диске.",
    "Сохрани этот файл в папку с документами и закрой программу.",
    "Расскажи, как установить библиотеку и почему возникает ошибка.",
    "Кошка спит на диване и совершенно не обращает внимания на шум.",
    "В магазине на углу сегодня большая скидка на молоко и хлеб.",
    "Поезд прибывает на третий путь через десять минут, будьте внимательны.",
    "Учитель попросил нас прочитать главу и ответить на вопросы после неё.",
    "Давай встретимся в семь часов у входа в парк и пойдём гулять.",
    "Сервис обновлений выдал странное сообщение при попытке установить пакет.",
    "Мой друг купил новый телефон, но жалуется на быстро садящуюся батарею.",
    "Погода в этом году удивительная: в ноябре ещё тепло и сухо.",
    "Нужно позвонить врачу и перенести приём на следующий вторник.",
    "Борис и Дарвин спорили о том, кто лучше знает историю науки.",
    "Скачай, пожалуйста, последнюю версию программы и проверь, запускается ли она.",
    "Река разлилась после дождей, и дорога к деревне оказалась закрыта.",
    "Покажи мне список последних сообщений и отметь важные из них.",
    "Музыка играла так громко, что соседи несколько раз стучали в стену.",
    "Сервис поддержки ответил только через два дня и совсем не по делу.",
    "Дети рисовали на асфальте разноцветными мелками до самого вечера.",
    "Вчера я читал статью о том, как работают нейронные сети.",
    "Жар в комнате стоял невыносимый, и мы открыли все окна.",
    "Борис Николаевич работает в банке и каждый день ездит на метро.",
)


def build_jobs(texts: tuple[str, ...], voices: tuple[Voice, ...] = VOICES) -> list[Job]:
    return [Job(voice=v, rate=r, text=t) for v in voices for r in RATES[v.engine] for t in texts]


def with_margins(samples: np.ndarray, lead_s: float = 0.6, tail_s: float = 1.6) -> np.ndarray:
    import numpy

    return numpy.concatenate(
        [
            numpy.zeros(int(lead_s * SAMPLE_RATE), numpy.float32),
            samples,
            numpy.zeros(int(tail_s * SAMPLE_RATE), numpy.float32),
        ]
    )


def add_noise(samples: np.ndarray, snr_db: float, seed: int) -> np.ndarray:
    """White noise at `snr_db` relative to the speech level (RMS of the loud part)."""
    import numpy

    loud = samples[numpy.abs(samples) > 0.02]
    level = float(numpy.sqrt(numpy.mean(numpy.square(loud, dtype="float64")))) if len(loud) else 0.1
    noise = numpy.random.default_rng(seed).normal(0.0, level / 10 ** (snr_db / 20), len(samples))
    return (samples + noise).astype(numpy.float32)


# ---- measurements ----------------------------------------------------------------------------


class Detection(BaseModel):
    samples: int
    detected: int
    rate: float
    mean_latency_s: float  # from the start of speech to the detection, detected only
    by_condition: dict[str, str]


class FalseActivations(BaseModel):
    audio_s: float
    activations: int
    per_hour: float
    by_text: dict[str, int]


class CpuShare(BaseModel):
    silence: float  # CPU seconds per audio second: 0.05 is 5 % of one core
    speech: float


def _detect(detector: object, samples: np.ndarray) -> tuple[int, int] | None:
    """Feed `samples` in 100 ms chunks; (chunk index, at_sample) of the first match."""
    from deskpilot.voice.audio import CHUNK_SAMPLES

    for index, start in enumerate(range(0, len(samples), CHUNK_SAMPLES)):
        match = detector.feed(samples[start : start + CHUNK_SAMPLES])  # type: ignore[attr-defined]
        if match is not None:
            return index, match.at_sample
    return None


def measure_detection(directory: Path, recognizer: object) -> Detection:
    import numpy

    from deskpilot.voice.wake import WakeDetector

    jobs = build_jobs(WAKE_TEXTS)
    clean = synthesize(jobs, directory)
    detector = WakeDetector(PHRASE, recognizer)  # type: ignore[arg-type]
    total = hits = 0
    latencies: list[float] = []
    cells: dict[str, list[int]] = {}
    for n, (job, speech) in enumerate(zip(jobs, clean, strict=True)):
        for label, snr in (("clean", None), ("snr20", 20.0), ("snr10", 10.0)):
            audio = with_margins(speech)
            if snr is not None:
                audio = add_noise(audio, snr, seed=n)
            detector.reset()
            found = _detect(detector, audio)
            total += 1
            cell = cells.setdefault(f"{job.voice.engine}/{job.voice.name}/{label}", [0, 0])
            cell[1] += 1
            if found is not None:
                hits += 1
                cell[0] += 1
                latencies.append(found[1] / SAMPLE_RATE - 0.6)  # 0.6 s of lead-in silence
    return Detection(
        samples=total,
        detected=hits,
        rate=round(hits / total, 4),
        mean_latency_s=round(float(numpy.mean(latencies)), 2) if latencies else 0.0,
        by_condition={k: f"{a}/{b}" for k, (a, b) in sorted(cells.items())},
    )


def measure_false_activations(
    directory: Path, recognizer: object, minutes: float = 15.0, snr_db: float | None = None
) -> tuple[FalseActivations, np.ndarray]:
    """Stream utterances without the phrase (about `minutes` of them) through a detector."""
    import numpy

    from deskpilot.voice.wake import WakeDetector

    texts = SENTENCES + tuple(w for w in SIMILAR for _ in range(3))
    jobs = build_jobs(texts)
    speech = synthesize(jobs, directory)
    detector = WakeDetector(PHRASE, recognizer)  # type: ignore[arg-type]
    seconds, by_text = 0.0, {}
    order = numpy.random.default_rng(7).permutation(len(jobs))
    pieces: list[np.ndarray] = []
    for n in order:
        if seconds >= minutes * 60:
            break
        audio = with_margins(speech[n], 0.5, 1.2)
        if snr_db is not None:
            audio = add_noise(audio, snr_db, seed=int(n))
        detector.reset()
        if _detect(detector, audio) is not None:
            by_text[jobs[n].text] = by_text.get(jobs[n].text, 0) + 1
        seconds += len(audio) / SAMPLE_RATE
        pieces.append(audio)
    count = sum(by_text.values())
    result = FalseActivations(
        audio_s=round(seconds, 1),
        activations=count,
        per_hour=round(count / (seconds / 3600), 2),
        by_text=by_text,
    )
    return result, numpy.concatenate(pieces)


def measure_cpu(recognizer: object, speech: np.ndarray, seconds: float = 60.0) -> CpuShare:
    """CPU seconds per audio second of the detector alone: in quiet room noise and on speech."""
    import numpy

    from deskpilot.voice.wake import WakeDetector

    detector = WakeDetector(PHRASE, recognizer)  # type: ignore[arg-type]
    quiet = (numpy.random.default_rng(1).normal(0, 0.001, int(seconds * SAMPLE_RATE))).astype(
        numpy.float32
    )
    talk = speech[: int(seconds * SAMPLE_RATE)]
    shares = []
    for audio in (quiet, talk):
        detector.reset()
        began = time.process_time()
        _detect(detector, audio)
        shares.append((time.process_time() - began) / (len(audio) / SAMPLE_RATE))
    return CpuShare(silence=round(shares[0], 5), speech=round(shares[1], 3))


def run_all() -> dict[str, object]:
    """The whole report (needs the streaming model and Windows voices): takes some minutes."""
    from deskpilot.voice.stt import SherpaStreaming

    recognizer = SherpaStreaming()
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        (base / "a").mkdir()
        (base / "b").mkdir()
        detection = measure_detection(base / "a", recognizer)
        (base / "c").mkdir()
        clean, speech = measure_false_activations(base / "b", recognizer)
        noisy, _ = measure_false_activations(base / "c", recognizer, minutes=5.0, snr_db=15.0)
        cpu = measure_cpu(recognizer, speech)
    return {
        "detection": detection.model_dump(),
        "false_clean": clean.model_dump(),
        "false_snr15": noisy.model_dump(),
        "cpu": cpu.model_dump(),
    }


if __name__ == "__main__":
    import sys

    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    print(json.dumps(run_all(), ensure_ascii=False, indent=2))
