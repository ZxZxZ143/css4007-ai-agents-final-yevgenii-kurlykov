"""Safe storage for files downloaded by the browser.

The server-suggested name is attacker-controlled. `safe_name` reduces it to one plain
component, `store` refuses executable and script types and MZ content, never overwrites
(exclusive creation), re-checks the final path with the path policy, tags the file with
Mark of the Web (ZoneId=3, no source URL) and removes the temp source. Nothing is opened
or executed.

Extension choice: the last extension of the cleaned name decides, because that is the one
Windows acts on. `report.pdf.exe` is refused; `report.exe.pdf` and `invoice.example.com.pdf`
are kept. MZ content is refused whatever the name says.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import stat
import unicodedata
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict

from deskpilot.adapters.base import ToolError
from deskpilot.policy.paths import PathPolicy, _known_folder
from deskpilot.settings import Settings

MAX_DOWNLOAD_BYTES: Final = 200 * 1024 * 1024
MAX_NAME_CHARS: Final = 120
MAX_EXT_CHARS: Final = 20
MAX_COLLISIONS: Final = 100
CHUNK: Final = 1024 * 1024
DOWNLOADS_FOLDER_ID: Final = "374DE290-123F-4565-9164-39C4925E467B"
ZONE_STREAM: Final = b"[ZoneTransfer]\r\nZoneId=3\r\n"
FALLBACK_NAME: Final = "download"

BLOCKED_EXTENSIONS: Final = frozenset(
    {
        "exe", "msi", "msix", "appx", "msixbundle", "appxbundle", "appinstaller", "msp", "msu",
        "mst", "bat", "cmd", "com", "scr", "pif", "ps1", "psm1", "psd1", "ps1xml", "vbs", "vbe",
        "vb", "js", "jse", "wsf", "wsh", "wsc", "hta", "cpl", "dll", "sys", "drv", "lnk", "url",
        "reg", "jar", "jnlp", "inf", "scf", "iso", "img", "vhd", "vhdx", "chm", "msc", "gadget",
        "application", "appref-ms", "settingcontent-ms", "diagcab", "xll",
        "docm", "dotm", "xlsm", "xltm", "xlam", "xlsb", "pptm", "potm", "ppam", "ppsm", "sldm",
    }
)  # fmt: skip
_RESERVED: Final = frozenset({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}) | frozenset(
    f"{name}{i}" for name in ("COM", "LPT") for i in range(1, 10)
)
_BAD_CHARS: Final = re.compile(r'[<>:"|?*]')
_BAD_CATEGORIES: Final = frozenset({"Cc", "Cf", "Zl", "Zp"})  # control, format (bidi), separators


class StoredFile(BaseModel):
    model_config = ConfigDict(frozen=True)

    path: Path
    name: str
    size: int
    renamed: bool
    sha256: str | None = None


def download_dir(settings: Settings) -> Path:
    """`<sandbox>/Downloads` in a sandbox, else the user's Downloads known folder."""
    if settings.sandbox_dir is not None:
        folder = settings.sandbox_dir / "Downloads"
    else:
        known = _known_folder(DOWNLOADS_FOLDER_ID)
        folder = Path(known) if known else Path.home() / "Downloads"
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise ToolError("internal", "downloads folder is not available") from None
    return folder


def safe_name(suggested: str) -> str:
    """Reduce a server-suggested name to one harmless file name component."""
    text = unicodedata.normalize("NFKC", suggested)
    text = "".join(c for c in text if unicodedata.category(c) not in _BAD_CATEGORIES)
    text = re.split(r"[\\/]", text)[-1]
    text = _BAD_CHARS.sub("_", text).lstrip(". ").rstrip(". ")
    if len(text) > MAX_NAME_CHARS:
        stem, dot, ext = text.rpartition(".")
        if dot and stem and len(ext) <= MAX_EXT_CHARS:
            text = stem[: MAX_NAME_CHARS - len(ext) - 1] + "." + ext
        else:
            text = text[:MAX_NAME_CHARS]
        text = text.rstrip(". ")
    if text.split(".")[0].rstrip(" ").upper() in _RESERVED:
        text = "_" + text
    return text or FALLBACK_NAME


def pdf_name(suggested: str) -> str:
    """A name for a response the server called application/pdf but gave no file name with an
    extension. A name the type check would refuse is returned unchanged, so it is still refused:
    a content type never rescues a name."""
    name = safe_name(suggested)
    extension = name.rpartition(".")[2].lower() if "." in name else ""
    if extension in BLOCKED_EXTENSIONS:
        return suggested
    return name if extension == "pdf" else f"{name}.pdf"


def _refuse_type(name: str) -> None:
    _, dot, extension = name.lower().rpartition(".")
    if dot and extension.strip() in BLOCKED_EXTENSIONS:
        raise ToolError("permission", "executable and script file types are not stored")


def _candidate(name: str, n: int) -> str:
    if n == 0:
        return name
    stem, dot, ext = name.rpartition(".")
    return f"{stem} ({n}).{ext}" if dot and stem else f"{name} ({n})"


def _checked(policy: PathPolicy, path: Path) -> Path:
    check = policy.check(str(path))
    if not check.ok or check.resolved is None:
        raise ToolError("permission", "download destination denied")
    return check.resolved


def _inspect_source(temp: Path) -> int:
    try:
        info = temp.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ToolError("invalid_args", "download source is not a regular file")
        if info.st_size == 0:
            raise ToolError("invalid_args", "downloaded file is empty")
        if info.st_size > MAX_DOWNLOAD_BYTES:
            raise ToolError("invalid_args", "downloaded file is too large")
        with temp.open("rb") as fh:
            if fh.read(2) == b"MZ":
                raise ToolError("permission", "executable content is not stored")
    except FileNotFoundError:
        raise ToolError("not_found", "download source is missing") from None
    except OSError:
        raise ToolError("internal", "download source is not readable") from None
    return info.st_size


def _create_exclusive(policy: PathPolicy, folder: Path, name: str) -> tuple[Path, int]:
    """Create a new empty file; return its checked path and an open descriptor."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    for n in range(MAX_COLLISIONS + 1):
        target = _checked(policy, folder / _candidate(name, n))
        try:
            return target, os.open(target, flags, 0o600)
        except FileExistsError:
            continue
        except OSError:
            raise ToolError("internal", "could not create the download file") from None
    raise ToolError("invalid_args", "too many files with this name")


def _copy(temp: Path, fd: int) -> tuple[int, str]:
    total = 0
    digest = hashlib.sha256()
    with temp.open("rb") as src, os.fdopen(fd, "wb") as dst:
        while chunk := src.read(CHUNK):
            total += len(chunk)
            if total > MAX_DOWNLOAD_BYTES:
                raise ToolError("invalid_args", "downloaded file is too large")
            dst.write(chunk)
            digest.update(chunk)
    return total, digest.hexdigest()


def _mark_of_the_web(path: Path) -> None:
    with open(f"{path}:Zone.Identifier", "wb") as stream:
        stream.write(ZONE_STREAM)


def store(temp: Path, suggested: str, settings: Settings, path_policy: PathPolicy) -> StoredFile:
    """Move a downloaded temp file into the downloads folder safely; always drop `temp`."""
    try:
        name = safe_name(suggested)
        _refuse_type(name)
        _inspect_source(temp)
        folder = _checked(path_policy, download_dir(settings))
        target, fd = _create_exclusive(path_policy, folder, name)
        try:
            size, sha256 = _copy(temp, fd)
            if size == 0:
                raise ToolError("invalid_args", "downloaded file is empty")
            _checked(path_policy, Path(os.path.realpath(target)))  # swapped folder after create
            try:
                _mark_of_the_web(target)
            except OSError:
                raise ToolError("internal", "could not mark the file as downloaded") from None
        except Exception as exc:
            with contextlib.suppress(OSError):
                target.unlink()
            if isinstance(exc, ToolError):
                raise
            raise ToolError("internal", "could not store the download") from None
        return StoredFile(
            path=target,
            name=target.name,
            size=size,
            renamed=target.name != suggested,
            sha256=sha256,
        )
    finally:
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)
