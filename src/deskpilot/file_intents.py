"""Strict single-intent file requests under an explicitly allowed Downloads root."""

import os
import re
from pathlib import Path

from deskpilot.settings import Settings, known_folders

_NAME = r"[\w-]{1,100}"
_FILE = r"[\w-]{1,100}\.txt"
_RESERVED = {"con", "prn", "aux", "nul"} | {f"{p}{i}" for p in ("com", "lpt") for i in range(1, 10)}
_FLAGS = re.IGNORECASE


def match_create_folder(goal: str) -> re.Match[str] | None:
    """Match the same narrow folder grammar used by routing and the prefilter."""
    match = re.fullmatch(
        rf"создай(?:те)? в загрузках папку (?P<folder>{_NAME})[.!]?", goal.strip(), _FLAGS
    )
    match = match or re.fullmatch(
        rf"создай(?:те)? папку (?P<folder>{_NAME}) в загрузках[.!]?", goal.strip(), _FLAGS
    )
    if match and match.group("folder").casefold() not in _RESERVED:
        return match
    return None


def parse_file_goal(goal: str, settings: Settings) -> tuple[str, dict] | None:
    """Return only fully specified requests; never infer a location or file contents."""
    text = goal.strip()
    folder = match_create_folder(text)
    create = re.fullmatch(
        rf"создай(?:те)? в папке (?P<folder>{_NAME}) в загрузках файл (?P<file>{_FILE}) "
        r"и напиши(?:те)? в него «(?P<text>[^«»\r\n]*)»[.!]?",
        text,
        _FLAGS,
    )
    create = create or re.fullmatch(
        rf"создай(?:те)? файл (?P<file>{_FILE}) в папке (?P<folder>{_NAME}) в загрузках "
        r"и напиши(?:те)? в него «(?P<text>[^«»\r\n]*)»[.!]?",
        text,
        _FLAGS,
    )
    delete = re.fullmatch(
        rf"удали(?:те)? файл (?P<file>{_FILE}) из папки (?P<folder>{_NAME}) в загрузках[.!]?",
        text,
        _FLAGS,
    )
    match = folder or create or delete
    if not match:
        return None
    real = known_folders().get("Downloads")
    candidates = [real] if real else []
    if settings.sandbox_dir is not None:
        candidates = [settings.sandbox_dir / "Downloads"]
    roots = [
        root
        for root in settings.allowed_roots
        if any(os.path.normcase(str(root)) == os.path.normcase(str(p)) for p in candidates)
    ]
    if len(roots) != 1:
        return None
    parts = [match.group("folder")]
    if not folder:
        parts.append(match.group("file"))
    if any(p.split(".")[0].casefold() in _RESERVED for p in parts):
        return None
    path = str(Path(roots[0]).joinpath(*parts))
    if folder:
        return "files.create_folder", {"path": path}
    if create:
        return "files.create_file", {"path": path, "text": create.group("text")}
    return "files.delete", {"path": path, "file_only": True}
