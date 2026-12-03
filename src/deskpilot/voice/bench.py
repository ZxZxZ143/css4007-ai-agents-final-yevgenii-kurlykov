"""Benchmark of the local STT engines on TTS fixtures, and the fixture generator.

Fixtures are Windows SAPI text-to-speech, not real human speech: the numbers show speed and
memory, and only a rough picture of accuracy.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import wave
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

from deskpilot.voice.models import MANIFEST, is_installed
from deskpilot.voice.stt import SAMPLE_RATE, SherpaOffline, SherpaStreaming, Transcriber, VoskDigits

if TYPE_CHECKING:
    import numpy as np

FIXTURE_DIR = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "voice"
ENGINES = ("streaming", "final", "digits")
_FACTORIES: dict[str, Callable[[], Transcriber]] = {
    "streaming": SherpaStreaming,
    "final": SherpaOffline,
    "digits": VoskDigits,
}


class Fixture(BaseModel):
    name: str
    voice: str  # SAPI culture
    text: str  # what the TTS voice says
    expected: str  # what the digit engine should return (the phrase itself for phrases)
    digits: bool = False


FIXTURES: tuple[Fixture, ...] = (
    Fixture(name="ru_phrase_1", voice="ru-RU", text="открой блокнот", expected="открой блокнот"),
    Fixture(
        name="ru_phrase_2",
        voice="ru-RU",
        text="найди причину ошибки установки",
        expected="найди причину ошибки установки",
    ),
    Fixture(
        name="en_phrase_1", voice="en-US", text="open the browser", expected="open the browser"
    ),
    Fixture(
        name="ru_digits_1",
        voice="ru-RU",
        text="три один пять ноль восемь два",
        expected="315082",
        digits=True,
    ),
    Fixture(
        name="ru_digits_2",
        voice="ru-RU",
        text="девять девять один четыре",
        expected="9914",
        digits=True,
    ),
)

_PS_SCRIPT = """\
param([string]$Spec)
Add-Type -AssemblyName System.Speech
$items = Get-Content -Raw -Encoding UTF8 $Spec | ConvertFrom-Json
foreach ($item in $items) {
  $synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
  $voice = $synth.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -eq $item.voice }
  $synth.SelectVoice(($voice | Select-Object -First 1).VoiceInfo.Name)
  $format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
    16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
    [System.Speech.AudioFormat.AudioChannel]::Mono)
  $synth.SetOutputToWaveFile($item.path, $format)
  $synth.Speak($item.text)
  $synth.Dispose()
}
"""


def generate_fixtures(directory: Path = FIXTURE_DIR) -> list[Path]:
    """Render FIXTURES with Windows SAPI to 16 kHz mono WAV files (fixed script, no shell)."""
    directory.mkdir(parents=True, exist_ok=True)
    paths = [directory / f"{f.name}.wav" for f in FIXTURES]
    spec = [
        {"voice": f.voice, "text": f.text, "path": str(p)}
        for f, p in zip(FIXTURES, paths, strict=True)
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
            timeout=120,
        )  # fmt: skip
    return paths


def read_wav(path: Path) -> np.ndarray:
    """float32 mono 16 kHz samples from a 16-bit PCM WAV."""
    import numpy

    with wave.open(str(path), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (SAMPLE_RATE, 1, 2):
            raise ValueError(f"{path.name}: need 16 kHz mono 16-bit PCM")
        raw = wav.readframes(wav.getnframes())
    return numpy.frombuffer(raw, dtype=numpy.int16).astype(numpy.float32) / 32768.0


def word_error_rate(expected: str, got: str) -> float:
    ref, hyp = expected.lower().split(), got.lower().split()
    row = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        prev, row[0] = row[0], i
        for j, h in enumerate(hyp, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (r != h))
    return row[-1] / max(len(ref), 1)


class FileResult(BaseModel):
    name: str
    audio_s: float
    decode_s: float
    rtf: float
    text: str
    expected: str
    ok: bool  # digit engine: exact digits; others: word error rate 0


class EngineResult(BaseModel):
    engine: str
    load_s: float
    peak_rss_mb: float
    mean_rtf: float
    files: list[FileResult]


def _peak_rss_mb() -> float:
    import psutil

    info = psutil.Process().memory_info()
    return getattr(info, "peak_wset", info.rss) / (1024 * 1024)


def run_engine(engine: str, directory: Path = FIXTURE_DIR) -> EngineResult:
    """Measure one engine in this process (call it in a fresh process for a clean peak RSS)."""
    start = time.perf_counter()
    transcriber = _FACTORIES[engine]()
    load_s = time.perf_counter() - start
    wanted = [f for f in FIXTURES if f.digits or engine != "digits"]
    if wanted:  # warm-up: first inference pays one-off allocation costs
        transcriber.transcribe(read_wav(directory / f"{wanted[0].name}.wav"))
    files: list[FileResult] = []
    for fixture in wanted:
        samples = read_wav(directory / f"{fixture.name}.wav")
        began = time.perf_counter()
        transcript = transcriber.transcribe(samples)
        decode_s = time.perf_counter() - began
        audio_s = len(samples) / SAMPLE_RATE
        expected = fixture.expected if engine == "digits" else fixture.text
        ok = (
            transcript.text == expected
            if engine == "digits"
            else word_error_rate(expected, transcript.text) == 0
        )
        files.append(
            FileResult(
                name=fixture.name,
                audio_s=round(audio_s, 2),
                decode_s=round(decode_s, 3),
                rtf=round(decode_s / audio_s, 3),
                text=transcript.text,
                expected=expected,
                ok=ok,
            )
        )
    mean_rtf = sum(f.rtf for f in files) / len(files)
    return EngineResult(
        engine=engine,
        load_s=round(load_s, 2),
        peak_rss_mb=round(_peak_rss_mb(), 0),
        mean_rtf=round(mean_rtf, 3),
        files=files,
    )


def run_all(directory: Path = FIXTURE_DIR) -> list[EngineResult]:
    """Run every installed engine in its own process so each peak RSS is its own."""
    results: list[EngineResult] = []
    for spec in MANIFEST:
        if not is_installed(spec):
            continue
        proc = subprocess.run(
            [sys.executable, "-m", "deskpilot.voice.bench", spec.key, str(directory)],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=600,
        )
        results.append(EngineResult.model_validate_json(proc.stdout.strip().splitlines()[-1]))
    return results


def format_table(results: list[EngineResult]) -> str:
    lines = ["engine     load_s  peakRSS_MB  mean_RTF"]
    for r in results:
        lines.append(f"{r.engine:<10} {r.load_s:>6}  {r.peak_rss_mb:>10.0f}  {r.mean_rtf:>8}")
    lines.append("")
    for r in results:
        for f in r.files:
            mark = "ok " if f.ok else "BAD"
            lines.append(
                f"{r.engine:<10} {f.name:<12} {f.audio_s:>5}s rtf={f.rtf:<6} {mark} "
                f"{f.text!r} (want {f.expected!r})"
            )
    return "\n".join(lines)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    print(run_engine(sys.argv[1], Path(sys.argv[2])).model_dump_json())
