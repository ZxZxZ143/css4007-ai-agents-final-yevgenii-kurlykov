"""STT model manifest, pinned download over HTTPS, sha256 check and safe archive extraction."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tarfile
import tempfile
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import IO, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict

MODELS_DIR_ENV = "DESKPILOT_MODELS_DIR"
MAX_DOWNLOAD_BYTES = 400 * 1024 * 1024  # hard cap for one archive, whatever the manifest says
MAX_EXTRACT_BYTES = 1024 * 1024 * 1024
MAX_MEMBERS = 200
_ALLOWED_HOSTS = frozenset({"github.com", "alphacephei.com", "huggingface.co"})
_CHUNK = 1024 * 1024
_MARKER = ".deskpilot-ok"

Progress = Callable[[int, int], None]


class ModelError(Exception):
    """Download, verification or extraction failed."""


class ModelSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    purpose: str
    name: str  # archive file name
    url: str
    size: int
    sha256: str
    archive: Literal["tar.bz2", "zip"]


_SHERPA = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"

MANIFEST: tuple[ModelSpec, ...] = (
    ModelSpec(
        key="streaming",
        purpose="live partial text (ru streaming zipformer, int8)",
        name="sherpa-onnx-streaming-zipformer-small-ru-vosk-int8-2025-08-16.tar.bz2",
        url=_SHERPA + "sherpa-onnx-streaming-zipformer-small-ru-vosk-int8-2025-08-16.tar.bz2",
        size=24110855,
        sha256="6ba68a01ff3c5445aaf2d61e9b97b026f1149dcc9049d11af3f44f55176341d8",
        archive="tar.bz2",
    ),
    ModelSpec(
        key="final",
        purpose="final transcript (GigaAM v3 RNN-T, sherpa-onnx export)",
        name="sherpa-onnx-nemo-transducer-giga-am-v3-russian-2025-12-16.tar.bz2",
        url=_SHERPA + "sherpa-onnx-nemo-transducer-giga-am-v3-russian-2025-12-16.tar.bz2",
        size=167388020,
        sha256="20a439491904b839f35eb8efaa3d99cbfaaad0c6dcba22d06ff218bb0056772d",
        archive="tar.bz2",
    ),
    ModelSpec(
        key="digits",
        purpose="approval challenge codes (Vosk small ru, digit grammar)",
        name="vosk-model-small-ru-0.22.zip",
        url="https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip",
        size=46236750,
        # Upstream publishes only md5 (d1759dc83eb8fd87850129afbd9f4b7b, matched); sha256 pinned
        # from our own first download.
        sha256="961d5ff98a17f4aa6de69864d0aa71fa5bac682301d2b5d17a3f24c5c99a46d4",
        archive="zip",
    ),
)


def spec_for(key: str) -> ModelSpec:
    for spec in MANIFEST:
        if spec.key == key:
            return spec
    raise ModelError(f"unknown model key: {key}")


def models_dir() -> Path:
    """`DESKPILOT_MODELS_DIR` or `<repo>/models`."""
    env = os.environ.get(MODELS_DIR_ENV)
    return Path(env) if env else Path(__file__).resolve().parents[3] / "models"


def model_path(key: str, base: Path | None = None) -> Path:
    name = spec_for(key).name.removesuffix(".tar.bz2").removesuffix(".zip")
    return (base or models_dir()) / name


def is_installed(spec: ModelSpec, base: Path | None = None) -> bool:
    marker = model_path(spec.key, base) / _MARKER
    return marker.is_file() and marker.read_text(encoding="ascii").strip() == spec.sha256


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        if urlparse(newurl).scheme != "https":
            raise ModelError(f"redirect to a non-HTTPS URL refused: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _check_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in _ALLOWED_HOSTS:
        raise ModelError(f"download URL not allowed: {url}")


def download_file(spec: ModelSpec, dest: Path, progress: Progress | None = None) -> None:
    """Fetch `spec.url` to `dest`, at most `spec.size` bytes, then verify size and sha256."""
    _check_url(spec.url)
    cap = min(spec.size, MAX_DOWNLOAD_BYTES)
    opener = urllib.request.build_opener(_HttpsOnly)
    digest = hashlib.sha256()
    total = 0
    with opener.open(spec.url, timeout=60) as response, dest.open("wb") as out:
        while chunk := response.read(_CHUNK):
            total += len(chunk)
            if total > cap:
                raise ModelError(f"{spec.name}: larger than the pinned size {cap}")
            digest.update(chunk)
            out.write(chunk)
            if progress:
                progress(total, spec.size)
    if total != spec.size:
        raise ModelError(f"{spec.name}: size {total} != pinned {spec.size}")
    if digest.hexdigest() != spec.sha256:
        raise ModelError(f"{spec.name}: sha256 mismatch")


def _safe_relative(name: str) -> PurePosixPath:
    """Archive member name as a relative path without `..`, drive letters or backslashes."""
    if "\\" in name or ":" in name or name.startswith("/"):
        raise ModelError(f"unsafe archive path: {name!r}")
    path = PurePosixPath(name)
    if any(part == ".." for part in path.parts):
        raise ModelError(f"unsafe archive path: {name!r}")
    return path


def _target(dest: Path, name: str) -> Path:
    target = (dest / _safe_relative(name)).resolve()
    if not target.is_relative_to(dest.resolve()):
        raise ModelError(f"archive path escapes the target: {name!r}")
    return target


def _copy_limited(src: IO[bytes], target: Path, budget: list[int]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as out:
        while chunk := src.read(_CHUNK):
            budget[0] -= len(chunk)
            if budget[0] < 0:
                raise ModelError("archive expands beyond the size limit")
            out.write(chunk)


def extract_archive(archive: Path, kind: Literal["tar.bz2", "zip"], dest: Path) -> None:
    """Extract regular files and directories only; links, devices and bad paths are refused."""
    budget = [MAX_EXTRACT_BYTES]
    if kind == "tar.bz2":
        with tarfile.open(archive, "r:bz2") as tf:
            members = tf.getmembers()
            if len(members) > MAX_MEMBERS:
                raise ModelError("archive has too many members")
            for member in members:
                target = _target(dest, member.name)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    src = tf.extractfile(member)
                    if src is None:
                        raise ModelError(f"unreadable member: {member.name!r}")
                    _copy_limited(src, target, budget)
                else:
                    raise ModelError(f"link or special file refused: {member.name!r}")
    else:
        with zipfile.ZipFile(archive) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_MEMBERS:
                raise ModelError("archive has too many members")
            for info in infos:
                target = _target(dest, info.filename)
                mode = info.external_attr >> 16
                if mode and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                    raise ModelError(f"link or special file refused: {info.filename!r}")
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    with zf.open(info) as src:
                        _copy_limited(src, target, budget)


def install(spec: ModelSpec, base: Path | None = None, progress: Progress | None = None) -> Path:
    """Download, verify, extract into a staging dir, then move into place. Returns the model dir."""
    base = base or models_dir()
    final = model_path(spec.key, base)
    if is_installed(spec, base):
        return final
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base, prefix=".staging-") as tmp:
        staging = Path(tmp)
        archive = staging / spec.name
        download_file(spec, archive, progress)
        unpacked = staging / "unpacked"
        unpacked.mkdir()
        extract_archive(archive, spec.archive, unpacked)
        roots = list(unpacked.iterdir())
        if len(roots) != 1 or not roots[0].is_dir():
            raise ModelError(f"{spec.name}: expected one top-level directory")
        (roots[0] / _MARKER).write_text(spec.sha256, encoding="ascii")
        if final.exists():
            shutil.rmtree(final)
        os.replace(roots[0], final)
    return final
