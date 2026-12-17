"""Which Start-menu entries `app.launch` may start, and how a spoken name finds one.

Pure code: no COM, no files except through the injected `exists`. Deny by default: an entry is
allowed only as a packaged app, an `.exe` target or `steam://rungameid/<digits>`, and only when
target, arguments, AppID and name together look like an ordinary program. Names in the catalog
are untrusted data and are only ever compared, never obeyed.
"""

from __future__ import annotations

import difflib
import hashlib
import ntpath
import os
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Literal

from deskpilot.desktop.policy import _refusal as _desktop_refusal
from deskpilot.desktop.types import AppWindow, Rect
from deskpilot.router import _DENIED_APPS

Kind = Literal["packaged", "exe", "steam"]
MAX_NAME_CHARS: Final = 80
MAX_FIELD_CHARS: Final = 300
MAX_SUGGESTIONS: Final = 5

_PACKAGED: Final = re.compile(r"^[A-Za-z0-9.\-]{3,60}_[a-z0-9]{13}![A-Za-z0-9.\-_]{1,80}$")
_STEAM: Final = re.compile(r"^steam://rungameid/[0-9]{1,12}$")
_DRIVE_PATH: Final = re.compile(r"^[A-Za-z]:\\")
_SQUIRREL: Final = re.compile(r'^--processStart "?([A-Za-z0-9 ._\-]{1,60}\.exe)"?$')
_START_MENU_FLAG: Final = "--source-shortcut-location=start-menu"  # what Chrome and Edge add
_WRITABLE_DIRS: Final = frozenset({"downloads", "temp", "tmp"})
# Programs in the Windows folder are tools of the system itself, except these accessories.
_SYSTEM_OK: Final = frozenset(
    {
        "charmap", "magnify", "osk", "narrator", "livecaptions", "voiceaccess", "mspaint",
        "notepad", "wordpad", "calc", "snippingtool", "soundrecorder",
    }
)  # fmt: skip
# Words of a program or package name: installers, shells, interpreters, system tools.
_NAME_TOKENS: Final = frozenset(
    {
        "uninstall", "uninstaller", "installer", "install", "setup", "updater", "update",
        "bash", "cmd", "shell", "run", "python", "idle", "pydoc", "node", "nodejs", "powershell",
        "pwsh", "terminal", "wsl", "regedit", "vpn", "wireguard", "openvpn", "tailscale",
        "выполнить", "терминал", "реестр", "установка", "установщик", "удаление", "обновление",
        "пароли", "паролей",
    }
)  # fmt: skip
_NAME_PHRASES: Final = (
    "command prompt", "командная строка", "панель управления",
    "task manager", "диспетчер задач", "remote desktop", "удаленн", "password", "stack builder",
    "windows security", "безопасность windows",
)  # fmt: skip
# Parts of an AppID that name a settings, security, remote, shell or installing program.
_ID_PARTS: Final = (
    "rundialog", "windows.controlpanel", "windowsterminal", "sechealth", "quickassist",
    "powerautomate", "windowsstore", "pythonmanager", "updater", "installer", "uninstall",
    "remotedesktop",
    "administrativetools", "taskmanager",
)  # fmt: skip
# The Settings app is an ordinary window: starting it asks like any program.
_SETTINGS_APP: Final = "windows.immersivecontrolpanel_cw5n1h2txyewy!"
_EXTRA_DENIED: Final = frozenset({"runas", "taskkill", "tasklist", "net1", "netsh"})
# Words in the name, package or file name of Linux distributions, remote access and vaults.
_DEEP_PARTS: Final = (
    "ubuntu", "debian", "kali", "suse", "alpine", "fedora", "archlinux", "oraclelinux", "linux",
    "windows365", "vault", "remotedesktop", "anydesk", "teamviewer", "rustdesk", "bitwarden",
    "keepass", "lastpass", "dashlane", "1password", "nordpass", "enpass", "roboform",
)  # fmt: skip
_STEM_PARTS: Final = ("setup", "install", "uninst", "unins0", "update", "wizard", "wintoast")

# Spoken spellings -> catalog names. Keys are normalised (ё/е, case, punctuation).
_ALIASES: Final = {
    "дискорд": "discord", "дискорт": "discord", "телеграм": "telegram", "телеграмм": "telegram",
    "телега": "telegram", "стим": "steam", "хром": "google chrome", "гугл хром": "google chrome",
    "эдж": "microsoft edge", "спотифай": "spotify", "спотик": "spotify", "вайбер": "viber",
    "скайп": "skype", "зум": "zoom", "тимс": "microsoft teams", "оутлук": "outlook",
    "аутлук": "outlook", "ворд": "word", "эксель": "excel", "пейнт": "paint", "пэйнт": "paint",
    "вотсап": "whatsapp", "ватсап": "whatsapp", "дота": "dota", "обс": "obs studio",
    "нотепад": "notepad", "калькулятор": "calculator", "фотошоп": "photoshop",
    "параметры": "настройки", "settings": "настройки", "пубг": "pubg", "кс": "counter strike 2",
    "кс 2": "counter strike 2", "кс2": "counter strike 2", "эпик геймс": "epic games launcher",
    "ориджин": "origin",
}  # fmt: skip
_DROP: Final = frozenset({"desktop", "app", "bit", "x64", "x86", "64bit", "64"})
_SPLIT: Final = re.compile(r"[\W_]+")


@dataclass(frozen=True)
class CatalogEntry:
    """One Start-menu item as the shell reports it. Every text is bounded and has no controls."""

    name: str  # display name (may be cleaned)
    app_id: str  # System.AppUserModel.ID
    parsing: str  # shell parsing name: what `shell:AppsFolder\<parsing>` opens
    target: str = ""  # System.Link.TargetParsingPath
    args: str = ""  # System.Link.Arguments
    altered: bool = False  # cleaning or cutting changed id, parsing name, target or arguments

    def fingerprint(self) -> str:
        text = "\x00".join((self.app_id, self.parsing, self.target, self.args))
        return hashlib.sha256(text.encode("utf-8")).hexdigest()


def clean(text: object, limit: int) -> str:
    """Untrusted shell text: no control or invisible characters, one line, bounded."""
    flat = "".join(
        " " if unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp", "Zs") else c
        for c in str(text or "")[: limit * 2]
    )
    return " ".join(flat.split())[:limit]


def make_entry(
    name: object, app_id: object, parsing: object, target: object, args: object
) -> CatalogEntry:
    raw = [str(v or "") for v in (app_id, parsing, target, args)]
    fields = [clean(v, MAX_FIELD_CHARS) for v in raw]
    altered = fields != raw
    return CatalogEntry(clean(name, MAX_NAME_CHARS), *fields, altered=altered)


@dataclass(frozen=True)
class Decision:
    kind: Kind | None  # None: refused
    reason: str = ""
    started: str = ""  # Squirrel: the exe the stub starts
    real: str = ""  # exe: the target after resolving links and long names


def decision_fingerprint(entry: CatalogEntry, decision: Decision) -> str:
    """What an approval is bound to: the entry as shown and the path it really resolves to."""
    return hashlib.sha256(f"{entry.fingerprint()}\x00{decision.real}".encode()).hexdigest()


def _stem(path: str) -> str:
    name = ntpath.basename(path.strip().lower())
    return name.removesuffix(".exe")


def _squash(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def _word_refusal(entry: CatalogEntry) -> str:
    low = entry.name.casefold().replace("ё", "е")
    tokens = set(_SPLIT.split(low))
    if tokens & _NAME_TOKENS or any(p in low for p in _NAME_PHRASES):
        return "shells, interpreters, installers and system tools are not started"
    ident = entry.app_id.casefold()
    if any(p in ident for p in _ID_PARTS):
        return "settings, security, installer and shell programs are not started"
    whole = _squash(f"{entry.name} {entry.app_id} {_stem(entry.target)}")
    if any(p in whole for p in _DEEP_PARTS):
        return "Linux distributions, remote access and password programs are not started"
    return ""


def _stem_variants(base: str) -> set[str]:
    """The stem, without an architecture suffix, and (long names only) without a version."""
    arch = re.sub(r"[\s_.\-]*(?:x?64|x?86|32)$", "", base) or base
    out = {base, arch}
    if len(arch) >= 5:
        out.add(re.sub(r"[\s_.\-]*\d+(?:\.\d+)*$", "", arch) or arch)
    return out


def _program_refusal(stem: str, image: str = "") -> str:
    """Reuse the desktop lists: shells, admin, security, password, remote and VM tools."""
    base = stem.removesuffix(".exe")
    if not base:
        return "shells, system tools and installers are not started"
    folder = ntpath.dirname(image) if image else r"C:\x"
    for variant in _stem_variants(base):
        if (
            variant in _DENIED_APPS
            or variant in _EXTRA_DENIED
            or any(p in variant for p in _STEM_PARTS)
        ):
            return "shells, system tools and installers are not started"
        probe = AppWindow(
            0, 0, f"{variant}.exe", ntpath.join(folder, f"{variant}.exe"), "", "", Rect(0, 0, 0, 0)
        )
        if _desktop_refusal(probe) not in (None, "browser"):
            return "this kind of program is not started"
    return ""


def _writable(path: str) -> bool:
    parts = {p.casefold() for p in ntpath.normpath(path).split("\\")[:-1]}
    return bool(parts & _WRITABLE_DIRS)


def _in_windows_dir(path: str) -> bool:
    root = ntpath.normcase(os.environ.get("SYSTEMROOT") or r"C:\Windows")
    return ntpath.normcase(ntpath.normpath(path)).startswith(root + "\\")


def _args_ok(entry: CatalogEntry) -> tuple[bool, str]:
    """(allowed, started exe). Only the Chrome/Edge flag and the exact Squirrel pattern."""
    args = entry.args.strip()
    if not args or args == _START_MENU_FLAG:
        return True, ""
    squirrel = _SQUIRREL.match(args)
    if squirrel and _stem(entry.target) == "update":
        return True, squirrel.group(1)
    return False, ""


def classify(entry: CatalogEntry, resolve: Callable[[str], str]) -> Decision:
    """Allowed kind, or a short reason for the refusal. Deny by default.

    `resolve(path)` returns the real path of an existing file (links, junctions and long names
    resolved) or "". The resolved path is what is judged and what the approval is bound to.
    """
    if entry.altered:
        return Decision(None, "the entry has hidden or overlong text")
    if not entry.name or not entry.app_id:
        return Decision(None, "the entry is incomplete")
    target = entry.target
    if entry.app_id.casefold().startswith(_SETTINGS_APP) and not target and not entry.args:
        return Decision("packaged")
    if reason := _word_refusal(entry):
        return Decision(None, reason)
    if not target and _PACKAGED.match(entry.app_id) and not entry.args:
        family, _, app = entry.app_id.partition("!")
        for part in (family.partition("_")[0].rpartition(".")[2], app.rpartition(".")[2]):
            if reason := _program_refusal(part.casefold()):
                return Decision(None, reason)
        return Decision("packaged")
    if _STEAM.match(target) and target == entry.parsing and not entry.args:
        return Decision("steam")
    if not _DRIVE_PATH.match(target) or not target.lower().endswith(".exe"):
        return Decision(None, "the target is not a plain program (.exe, package or steam game)")
    args_ok, started = _args_ok(entry)
    if not args_ok:
        return Decision(None, "the shortcut passes arguments, so it may start something else")
    real = resolve(target)
    if not real:
        return Decision(None, "the target program does not exist")
    if real.startswith("\\\\") or not _DRIVE_PATH.match(real) or not real.lower().endswith(".exe"):
        return Decision(None, "the target resolves to a network path or to something else")
    for path in (target, real):
        if _writable(path):
            return Decision(None, "the target is in a download or temp folder")
        if _in_windows_dir(path) and _stem(path) not in _SYSTEM_OK:
            return Decision(None, "programs of the Windows folder are not started")
    # A Squirrel stub (Update.exe) is judged by the program it starts, never by its own name.
    judged = [(_stem(target), target), (_stem(real), real)]
    if started:
        judged = [(_stem(started), ntpath.join(ntpath.dirname(real), started))]
    for stem, image in judged:
        if reason := _program_refusal(stem, image):
            return Decision(None, reason)
    return Decision("exe", started=started, real=real)


# -- name matching ------------------------------------------------------------------------


def _tokens(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    return [t for t in _SPLIT.split(folded) if t]


def _keys(text: str) -> tuple[str, str]:
    """(full, core): core drops version numbers and words like 'Desktop' or '(64-bit)'."""
    tokens = _tokens(text)
    core = [t for t in tokens if t not in _DROP and not t.isdigit()]
    return " ".join(tokens), " ".join(core)


def _expand(query: str) -> str:
    full = " ".join(_tokens(query))
    if full in _ALIASES:
        return _ALIASES[full]
    return " ".join(_ALIASES.get(t, t) for t in full.split())


def _tier(q_full: str, q_core: str, entry: CatalogEntry) -> int | None:
    e_full, e_core = _keys(entry.name)
    if q_full == e_full:
        return 0
    if q_core and q_core == e_core:
        return 1
    if q_core and e_core.startswith(q_core + " "):
        return 2
    if q_core and set(q_core.split()) <= set(e_core.split()):
        return 3
    return None


def ranked_matches(query: str, entries: list[CatalogEntry]) -> list[tuple[int, CatalogEntry]]:
    """(tier, entry), best first. The words as said and their alias both count."""
    spellings = [_keys(text) for text in dict.fromkeys((query, _expand(query)))]
    ranked = []
    for entry in entries:
        tiers = [t for full, core in spellings if (t := _tier(full, core, entry)) is not None]
        if tiers:
            ranked.append((min(tiers), entry))
    return sorted(ranked, key=lambda r: r[0])


def best_matches(query: str, entries: list[CatalogEntry]) -> list[CatalogEntry]:
    """The entries of the best matching tier: exact, then core name, prefix, then word match."""
    ranked = ranked_matches(query, entries)
    return [e for t, e in ranked if t == ranked[0][0]] if ranked else []


def closest_names(query: str, entries: list[CatalogEntry]) -> list[str]:
    """Up to five catalog names that look like the query, for a not-found answer."""
    q = _keys(_expand(query))[1]
    names = {e.name: _keys(e.name)[1] for e in entries}
    scored = sorted(
        ((difflib.SequenceMatcher(None, q, core).ratio(), n) for n, core in names.items()),
        reverse=True,
    )
    return [n for score, n in scored if score >= 0.5][:MAX_SUGGESTIONS]
