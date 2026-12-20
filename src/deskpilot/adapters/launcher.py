"""`app.launch` starts eligible Start menu programs by name.

The model passes a name only. Code matches it against the Windows AppsFolder catalog, judges
the resolved entry (policy/launch.py: deny by default), shows the real target in the approval
card and resolves it again before starting. A changed entry is refused. Direct trusted
requests use the verified executable without arguments. Approved packaged apps use
ActivateApplication. Other approved entries use ShellExecuteEx on the AppsFolder item.
"""

from __future__ import annotations

import ctypes
import logging
import ntpath
import os
import re
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from typing import Final, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from deskpilot import limits
from deskpilot.adapters.apps import (
    _SHELL_CLASSES,
    AppSpec,
    MockProcessLayer,
    ProcessLayer,
    Win32ProcessLayer,
    Window,
)
from deskpilot.adapters.base import Lang, ToolContext, ToolError, ToolSpec, VerifyResult, tr
from deskpilot.adapters.registry import ToolRegistry
from deskpilot.adapters.texts import fit, quote
from deskpilot.policy.launch import (
    MAX_SUGGESTIONS,
    CatalogEntry,
    Decision,
    _in_windows_dir,
    classify,
    clean,
    closest_names,
    decision_fingerprint,
    make_entry,
    ranked_matches,
    verify_publisher_signature,
)
from deskpilot.policy.types import RiskClass

TOOL_APP_LAUNCH: Final = "app.launch"
_POLL_S: Final = 0.25
_EXISTING_MIN_POLLS: Final = 8  # an existing window in front is accepted after this many polls
_CARD_MEMORY: Final = 32
_SW_SHOWNORMAL: Final = 1
_SEE_MASK_NOASYNC: Final = 0x100
_SEE_MASK_FLAG_NO_UI: Final = 0x400
_COINIT_APARTMENTTHREADED: Final = 2
_APPS_FOLDER: Final = "shell:AppsFolder"
_log = logging.getLogger(__name__)
_INDEX: Final = re.compile(r"^(.*\S)\s+#([0-9]{1,2})$")
_COUNTS_MEMORY: Final = 64
_PROPS: Final = (
    "System.AppUserModel.ID",
    "System.Link.TargetParsingPath",
    "System.Link.Arguments",
)


class CatalogLayer(Protocol):
    def entries(self, fresh: bool = False) -> list[CatalogEntry]:
        """The catalog; `fresh` skips any cache (used right before starting)."""
        ...

    def invalidate(self) -> None: ...
    def real_path(self, path: str) -> str:
        """Real path of an existing file (links and long names resolved), or ""."""
        ...

    def start(self, entry: CatalogEntry, decision: Decision) -> None:
        """Start a non-packaged entry (packaged ones go through ProcessLayer.launch)."""
        ...


# -- real layer ---------------------------------------------------------------------------


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint32),
        ("fMask", ctypes.c_ulong),
        ("hwnd", ctypes.c_void_p),
        ("lpVerb", ctypes.c_wchar_p),
        ("lpFile", ctypes.c_wchar_p),
        ("lpParameters", ctypes.c_wchar_p),
        ("lpDirectory", ctypes.c_wchar_p),
        ("nShow", ctypes.c_int),
        ("hInstApp", ctypes.c_void_p),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", ctypes.c_wchar_p),
        ("hkeyClass", ctypes.c_void_p),
        ("dwHotKey", ctypes.c_uint32),
        ("hIcon", ctypes.c_void_p),
        ("hProcess", ctypes.c_void_p),
    ]


def _read_apps_folder(query: str | None = None) -> list[CatalogEntry]:
    """Read-only enumeration of shell:AppsFolder (what Get-StartApps lists). Own COM thread."""
    import comtypes
    import comtypes.client

    initialised = False
    try:
        comtypes.CoInitialize()
        initialised = True
    except OSError:  # the thread was initialised differently; it still works
        pass
    try:
        shell = comtypes.client.CreateObject("Shell.Application")
        items = shell.NameSpace(_APPS_FOLDER).Items()
        found: list[CatalogEntry] = []
        if items.Count > limits.LAUNCH_MAX_ENTRIES:
            if query is not None:
                raise ToolError("internal", "the program catalog is too large to resolve safely")
            _log.warning(
                "app catalog cut: %d of %d entries", limits.LAUNCH_MAX_ENTRIES, items.Count
            )
        started_at = time.monotonic()
        candidates = []
        for i in range(min(items.Count, limits.LAUNCH_MAX_ENTRIES)):
            try:
                item = comtypes.client.dynamic.Dispatch(items.Item(i))
                raw_name = item.Name
                candidates.append((item, raw_name, make_entry(raw_name, "", "", "", "")))
            except Exception:
                if query is not None:
                    raise  # An unreadable name could hide an ambiguous match.
        _log.debug("app.launch catalog names: %.3fs", time.monotonic() - started_at)
        if query is not None:
            base = _INDEX.match(query.strip())
            search = base.group(1) if base else query
            placeholders = [entry for _, _, entry in candidates]
            matched = ranked_matches(search, placeholders)
            wanted = {id(entry) for _, entry in matched}
            if not wanted:
                near = set(closest_names(query, placeholders))
                wanted = {id(entry) for entry in placeholders if entry.name in near}
            candidates = [
                (item, raw, entry) for item, raw, entry in candidates if id(entry) in wanted
            ]
        started_at = time.monotonic()
        for item, raw_name, _entry in candidates:
            try:
                app_id, target, args = (item.ExtendedProperty(p) for p in _PROPS)
                found.append(make_entry(raw_name, app_id or item.Path, item.Path, target, args))
            except Exception:
                if query is not None:
                    raise  # An unreadable candidate must not disappear from resolution.
        _log.debug("app.launch catalog properties: %.3fs", time.monotonic() - started_at)
        return found
    finally:
        if initialised:
            comtypes.CoUninitialize()


class ShellCatalogLayer:
    """Windows only; the module imports everywhere."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        if sys.platform != "win32":
            raise ToolError("unsupported", "starting programs needs Windows")
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: tuple[float, list[CatalogEntry]] | None = None
        self._failure: tuple[float, ToolError] | None = None  # kept briefly, then retried

    def entries(self, fresh: bool = False) -> list[CatalogEntry]:
        with self._lock:
            now = self._clock()
            if self._failure and now - self._failure[0] < limits.LAUNCH_ERROR_TTL_S:
                raise self._failure[1]
            if not fresh and self._cache and now - self._cache[0] < limits.LAUNCH_CATALOG_TTL_S:
                return self._cache[1]
            try:
                found = self._read()
            except ToolError as exc:
                self._failure = (now, exc)
                raise
            self._failure = None
            self._cache = (now, found)
            return found

    def matching_entries(self, name: str) -> list[CatalogEntry]:
        """Fresh names and matching properties, never stored in the full-catalog cache."""
        return self._read(name)

    def invalidate(self) -> None:
        with self._lock:
            self._cache = None

    @staticmethod
    def _read(query: str | None = None) -> list[CatalogEntry]:
        box: list[list[CatalogEntry] | ToolError] = []

        def work() -> None:
            try:
                box.append(_read_apps_folder(query) if query is not None else _read_apps_folder())
            except ImportError:
                box.append(ToolError("unsupported", "the 'comtypes' package is missing"))
            except Exception:
                box.append(
                    ToolError("internal", "the list of installed programs could not be read")
                )

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        worker.join(limits.LAUNCH_CATALOG_TIMEOUT_S)
        if worker.is_alive() or not box:
            raise ToolError("timeout", "reading the list of installed programs took too long")
        if isinstance(box[0], ToolError):
            raise box[0]
        return box[0]

    def real_path(self, path: str) -> str:
        if not os.path.isfile(path):
            return ""
        real = os.path.realpath(path)
        if real.startswith("\\\\?\\UNC\\"):
            return "\\\\" + real[8:]
        return real.removeprefix("\\\\?\\")

    def start(self, entry: CatalogEntry, decision: Decision) -> None:
        target = entry.target if decision.kind == "steam" else f"{_APPS_FOLDER}\\{entry.parsing}"
        shell32, ole32 = ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32")
        shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_ShellExecuteInfo)]
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        info = _ShellExecuteInfo()
        info.cbSize = ctypes.sizeof(info)
        info.fMask = _SEE_MASK_NOASYNC | _SEE_MASK_FLAG_NO_UI
        info.lpFile = target  # lpVerb stays None: the default verb, never "runas"
        info.nShow = _SW_SHOWNORMAL
        initialised = ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED) in (0, 1)
        try:
            ok = shell32.ShellExecuteExW(ctypes.byref(info))
        finally:
            if initialised:
                ole32.CoUninitialize()
        if not ok:
            raise ToolError("internal", "could not start the program")


# -- mock layer ---------------------------------------------------------------------------


class MockCatalogLayer:
    """In-memory catalog. `on_start(entry)` lets a test add windows; `started` records calls."""

    def __init__(
        self,
        entries: list[CatalogEntry] | None = None,
        *,
        missing: frozenset[str] = frozenset(),
        links: dict[str, str] | None = None,
        on_start: Callable[[CatalogEntry], None] | None = None,
    ) -> None:
        self.items = list(entries or [])
        self.missing = missing
        self.links = links or {}
        self.on_start = on_start
        self.started: list[CatalogEntry] = []
        self.reads = 0

    def entries(self, fresh: bool = False) -> list[CatalogEntry]:
        self.reads += 1
        return list(self.items)

    def invalidate(self) -> None:
        pass

    def real_path(self, path: str) -> str:
        return "" if path in self.missing else self.links.get(path, path)

    def start(self, entry: CatalogEntry, decision: Decision) -> None:
        self.started.append(entry)
        if self.on_start:
            self.on_start(entry)


# A small stand-in catalog for mock runs (no COM, no real programs).
MOCK_APPS: Final = (
    CatalogEntry(
        "Notepad",
        "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App",
        "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App",
    ),
    CatalogEntry(
        "Calculator",
        "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App",
        "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App",
    ),
)


# -- models -------------------------------------------------------------------------------


class LaunchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=64)


class LaunchResult(BaseModel):
    name: str = Field(max_length=100)
    target: str = Field(max_length=320)
    window: Literal["new", "existing", "none"]
    process: str = Field(default="", max_length=100)
    hwnd: int | None = None
    verified: bool
    detail: str = Field(max_length=200)


# -- tools --------------------------------------------------------------------------------


def _where(entry: CatalogEntry, decision: Decision, lang: Lang = "en") -> str:
    if decision.kind == "packaged":
        return f"{tr(lang, 'package', 'приложение')} {entry.app_id}"
    if decision.kind == "steam":
        game = entry.target.rpartition("/")[2]
        return tr(lang, f"Steam game {game}", f"игра Steam {game}")
    return decision.real or entry.target


def _belongs(win: Window, entry: CatalogEntry, decision: Decision) -> bool:
    """The window belongs to the entry by package or image path; never by title.

    Discord.exe starts app-1.2\\Discord.exe and steam.exe shows bin\\steamwebhelper.exe, so the
    same image, the same file name below the target's folder or any program in a subfolder of it
    counts, unless that folder is a shared one. A different exe right beside the target does not.
    """
    if win.cloaked or win.class_name.casefold() in _SHELL_CLASSES:
        return False
    if decision.kind == "packaged":
        family = entry.app_id.partition("!")[0].casefold()
        return (win.package or "").casefold() == family
    if decision.kind != "exe" or win.package is not None:
        return False
    image, target = ntpath.normcase(win.image), ntpath.normcase(decision.real)
    folder = ntpath.dirname(target)
    if image == target:
        return True
    shared = len(folder.split("\\")) < 3 or _in_windows_dir(target)
    if shared or not image.startswith(folder + "\\"):
        return False
    below = ntpath.dirname(image) != folder
    return below or ntpath.basename(image) == ntpath.basename(target)


def _focus_identity(win: Window, entry: CatalogEntry, decision: Decision) -> bool:
    if decision.kind != "exe" or win.package is not None or win.cloaked:
        return False
    if entry.args and not (
        ntpath.basename(decision.real).casefold() in {"chrome.exe", "msedge.exe"}
        and entry.args == "--source-shortcut-location=start-menu"
    ):
        return False
    image = ntpath.normcase(ntpath.normpath(win.image))
    target = ntpath.normcase(ntpath.normpath(decision.real))
    if not ntpath.isabs(image) or not ntpath.isabs(target):
        return False
    if image == target:
        return True
    folder = ntpath.dirname(target)
    try:
        relative = ntpath.relpath(image, folder)
    except ValueError:
        return False
    steam = ntpath.basename(target) == "steam.exe" and relative in {
        r"bin\steamwebhelper.exe",
        r"bin\cef\cef.win64\steamwebhelper.exe",
    }
    discord = (
        ntpath.basename(target) == "discord.exe"
        and re.fullmatch(r"app-\d+(?:\.\d+)+\\discord\.exe", relative) is not None
    )
    if not (steam or discord):
        return False
    # Both images must independently authenticate as the expected publisher.
    return verify_publisher_signature(target) and verify_publisher_signature(image)


class LaunchTools:
    def __init__(
        self,
        mock_catalog: CatalogLayer,
        mock_process: ProcessLayer,
        real_catalog: CatalogLayer | None = None,
        real_process: ProcessLayer | None = None,
    ) -> None:
        self._mock = (mock_catalog, mock_process)
        self._real_catalog = real_catalog
        self._real_process = real_process
        self.mode = "mock"  # the run's mode, for the approval text (see bind_mode)
        self._cards: dict[str, str] = {}
        self._counts: dict[str, int] = {}
        self._trusted: dict[str, tuple[str, str]] = {}
        self.timings: dict[str, float] = {}

    @contextmanager
    def _timed(self, phase: str):
        started = time.perf_counter()
        try:
            yield
        finally:
            self.timings[phase] = round((time.perf_counter() - started) * 1000, 3)

    def _layers(self, mode: str) -> tuple[CatalogLayer, ProcessLayer]:
        if mode == "mock":
            return self._mock
        if self._real_catalog is None:
            self._real_catalog = ShellCatalogLayer()
        if self._real_process is None:
            self._real_process = Win32ProcessLayer()
        return self._real_catalog, self._real_process

    def _judge(
        self, matched: list[tuple[int, CatalogEntry]], catalog: CatalogLayer
    ) -> list[tuple[int, CatalogEntry, Decision]]:
        return [(t, e, classify(e, catalog.real_path)) for t, e in matched]

    @staticmethod
    def _labels(
        cands: list[tuple[CatalogEntry, Decision]],
    ) -> list[tuple[str, CatalogEntry, Decision]]:
        """Names the model can pass back: equal names get ' #1', ' #2' in target order."""
        ordered = sorted(cands, key=lambda c: (c[0].name.casefold(), _where(*c), c[0].app_id))
        total = Counter(e.name.casefold() for e, _ in ordered)
        seen: Counter[str] = Counter()
        out = []
        for e, d in ordered:
            key = e.name.casefold()
            seen[key] += 1
            out.append((f"{e.name} #{seen[key]}" if total[key] > 1 else e.name, e, d))
        return out

    def resolve(
        self, name: str, catalog: CatalogLayer, fresh: bool = False, strict_unique: bool = False
    ) -> tuple[CatalogEntry, Decision]:
        """The one allowed entry the name stands for, or a ToolError that helps the model."""
        if fresh and isinstance(catalog, ShellCatalogLayer):
            entries = catalog.matching_entries(name)
        else:
            entries = catalog.entries(fresh)
        if strict_unique and sum(t == 0 for t, _ in ranked_matches(name, entries)) != 1:
            raise ToolError("permission", "trusted program is no longer unique")
        shown = quote(clean(name, 64), 70)
        if (indexed := _INDEX.match(name.strip())) is not None:
            judged = self._judge(ranked_matches(indexed.group(1), entries), catalog)
            group = [(e, d) for _, e, d in judged if d.kind]
            for label, e, d in self._labels(
                list({e.fingerprint(): (e, d) for e, d in group}.values())
            ):
                if label.casefold() == " ".join(name.casefold().split()):
                    return e, d
        judged = self._judge(ranked_matches(name, entries), catalog)
        if not judged:
            near = [
                n for n in closest_names(name, entries) if self._allowed_name(n, entries, catalog)
            ]
            hint = f"; closest: {'; '.join(near[:MAX_SUGGESTIONS])}" if near else ""
            raise ToolError("not_found", f"no installed program matches {shown}{hint}")
        ok = [(t, e, d) for t, e, d in judged if d.kind]
        no = [(t, e, d) for t, e, d in judged if not d.kind]
        # A refused entry must not hide an allowed one, but an exact match on a refused entry
        # (tier 0 or 1) is a refusal, never a silent switch to another program.
        if not ok or (no and no[0][0] <= 1 and no[0][0] < ok[0][0]):
            raise ToolError("permission", f"{shown} is not allowed: {no[0][2].reason}")
        best = [(e, d) for t, e, d in ok if t == ok[0][0]]
        unique = list({decision_fingerprint(e, d): (e, d) for e, d in best}.values())
        if len(unique) > 1:
            labels = "; ".join(
                f"{quote(lab)} ({_tail(_where(e, d))})"
                for lab, e, d in self._labels(unique)[:MAX_SUGGESTIONS]
            )
            raise ToolError(
                "invalid_args",
                f"several programs match {shown}: {labels}. Ask the user which one, "
                "then pass that exact quoted name",
            )
        return unique[0]

    @staticmethod
    def _allowed_name(name: str, entries: list[CatalogEntry], catalog: CatalogLayer) -> bool:
        return any(e.name == name and classify(e, catalog.real_path).kind for e in entries)

    def card(self, args: LaunchArgs, lang: Lang = "en") -> str:
        self.timings.clear()
        with self._timed("card_ms"):
            # The hook gets no run id, so cards are keyed by the name; launch() consumes the card.
            catalog, _ = self._layers(self.mode)
            entry, decision = self.resolve(args.name, catalog)
            if len(self._cards) >= _CARD_MEMORY:
                self._cards.pop(next(iter(self._cards)))
            self._cards[args.name] = decision_fingerprint(entry, decision)
            extra_en = f", arguments {quote(entry.args)}" if entry.args else ""
            extra_ru = f", параметры {quote(entry.args)}" if entry.args else ""
            where = quote(_where(entry, decision, lang))
            return fit(
                tr(
                    lang,
                    f"Start the program {quote(entry.name)}: {where}{extra_en}",
                    f"Запустить программу {quote(entry.name)}: {where}{extra_ru}",
                )
            )

    def launch(self, args: LaunchArgs, ctx: ToolContext) -> LaunchResult:
        self.mode = ctx.mode
        if args.name not in self._cards:
            self.timings.clear()
        catalog, process = self._layers(ctx.mode)
        # A fresh read, not the cache the card used: the entry must still be what was shown.
        started_at = time.monotonic()
        try:
            entry, decision = self.resolve(
                args.name, catalog, fresh=True, strict_unique=ctx.trusted_launch
            )
        finally:
            self.timings["catalog_refresh_ms"] = round((time.monotonic() - started_at) * 1000, 3)
            _log.debug("app.launch catalog refresh: %.3fs", time.monotonic() - started_at)
        trusted = self._trusted.pop(args.name, None)
        shown = self._cards.pop(args.name, None)  # one approval serves one launch
        if ctx.trusted_launch and trusted is None:
            raise ToolError("permission", "trusted program binding missing")
        if not ctx.trusted_launch:
            trusted = None
        # Mock runs start nothing, so a call that never had a card (a conformance probe) is fine.
        if shown != decision_fingerprint(entry, decision) and (
            shown is not None or ctx.mode != "mock"
        ):
            raise ToolError("permission", "the program changed since it was shown; ask again")
        if trusted is not None and (
            ctx.mode != "real"
            or trusted[1] != shown
            or trusted[1] != decision_fingerprint(entry, decision)
        ):
            raise ToolError("permission", "trusted program changed; ask again")
        if self._counts.get(ctx.run_id, 0) >= limits.LAUNCH_MAX_PER_RUN:
            raise ToolError("permission", "too many programs started in this run")

        def mine() -> list[Window]:
            return [w for w in process.windows() if _belongs(w, entry, decision)]

        with self._timed("running_lookup_ms"):
            initial = mine()
            before = {w.hwnd for w in initial}
            # Only an exact, unique image already in front can satisfy a no-argument EXE launch.
            identities: dict[str, bool] = {}
            exact = []
            for win in initial:
                key = ntpath.normcase(ntpath.normpath(win.image))
                if key not in identities:
                    identities[key] = _focus_identity(win, entry, decision)
                if identities[key] and not win.cloaked and win.package is None:
                    exact.append(win)
        if len(exact) == 1:
            if trusted is not None:
                from deskpilot.adapters.trusted_exe import trusted_exe

                with self._timed("recheck_ms"):
                    trusted_ok = trusted_exe(trusted[0], entry, decision)
                if not trusted_ok:
                    raise ToolError("permission", "trusted program verification failed")
            with self._timed("focus_ms"):
                front = process.foreground()
                if front != exact[0]:
                    if not process.focus(exact[0]):
                        raise ToolError("internal", "could not focus the running program")
                    front = process.foreground()
                if front != exact[0]:
                    raise ToolError(
                        "internal", "the running program did not come to the foreground"
                    )
            return LaunchResult(
                name=entry.name,
                target=_where(entry, decision),
                window="existing",
                process=ntpath.basename(front.image),
                hwnd=front.hwnd,
                verified=True,
                detail=_detail("existing", decision),
            )
        started_at = time.monotonic()
        with self._timed("start_ms"):
            if trusted is not None:
                from deskpilot.adapters.trusted_exe import trusted_exe

                if not trusted_exe(trusted[0], entry, decision, start=True):
                    raise ToolError("permission", "trusted program verification failed")
            elif decision.kind == "packaged":
                family = entry.app_id.partition("!")[0]
                process.launch(AppSpec("launch", entry.name, (), pfn=family, aumid=entry.app_id))
            else:
                catalog.start(entry, decision)
        _log.debug("app.launch start: %.3fs", time.monotonic() - started_at)
        catalog.invalidate()
        if len(self._counts) >= _COUNTS_MEMORY:
            self._counts.pop(next(iter(self._counts)))
        self._counts[ctx.run_id] = self._counts.get(ctx.run_id, 0) + 1  # only a real start counts
        found: Window | None = None
        window: Literal["new", "existing", "none"] = "none"
        started_at = time.monotonic()
        with self._timed("verification_ms"):
            if decision.kind != "steam":  # a game window has no identity to match
                for polls in range(int(limits.LAUNCH_VERIFY_S / _POLL_S) + 1):
                    current = mine()
                    new = [w for w in current if w.hwnd not in before]
                    front = process.foreground()
                    old = [w for w in current if front is not None and w.hwnd == front.hwnd]
                    if new:
                        found, window = new[0], "new"
                        break
                    if old and polls >= _EXISTING_MIN_POLLS:
                        found, window = old[0], "existing"
                        break
                    process.sleep(_POLL_S)
        _log.debug("app.launch verification: %.3fs", time.monotonic() - started_at)
        return LaunchResult(
            name=entry.name,
            target=_where(entry, decision),
            window=window,
            process=ntpath.basename(found.image) if found else "",
            hwnd=found.hwnd if found else None,
            verified=found is not None,
            detail=_detail(window, decision),
        )

    def verify(self, _args: LaunchArgs, result: LaunchResult, ctx: ToolContext) -> VerifyResult:
        if result.hwnd is None:
            return VerifyResult(ok=False, detail=result.detail)
        _, process = self._layers(ctx.mode)
        alive = any(w.hwnd == result.hwnd for w in process.windows())
        return VerifyResult(ok=alive, detail=result.detail if alive else "the window is gone")


def _detail(window: str, decision: Decision) -> str:
    if window == "new":
        return "a new window of the program appeared"
    if window == "existing":
        return "no new window; an existing window of the program is in front"
    if decision.kind == "steam":
        return "Steam was asked to start the game; its window cannot be identified, not verified"
    return f"started, but no window appeared in {limits.LAUNCH_VERIFY_S} s: not verified"


def bind_mode(registry: ToolRegistry, mode: str) -> None:
    """Tell app.launch the run's mode, so the approval card reads the right catalog."""
    spec = registry.get(TOOL_APP_LAUNCH)
    owner = getattr(spec.summary, "__self__", None) if spec else None
    if isinstance(owner, LaunchTools):
        owner.mode = mode


def take_launch_timings(registry: ToolRegistry) -> dict[str, float]:
    spec = registry.get(TOOL_APP_LAUNCH)
    owner = getattr(spec.summary, "__self__", None) if spec else None
    if not isinstance(owner, LaunchTools):
        return {}
    timings = owner.timings.copy()
    owner.timings.clear()
    return timings


def is_trusted_launch(registry: ToolRegistry, goal: str, mode: str, name: str) -> bool:
    """Bind a verified, unique catalog entry to the immediately following launch."""
    spec = registry.get(TOOL_APP_LAUNCH)
    owner = getattr(spec.summary, "__self__", None) if spec else None
    if not isinstance(owner, LaunchTools):
        return False
    if mode != "real":
        owner._trusted.pop(name, None)
        return False
    from deskpilot.policy.launch import direct_launch_goal

    if direct_launch_goal(goal) not in {"steam", "discord", "chrome", "edge", "firefox"}:
        owner._trusted.pop(name, None)
        return False
    cached = owner._trusted.get(name)
    if cached == (goal, owner._cards.get(name)):
        return True
    owner._trusted.pop(name, None)
    try:
        from deskpilot.adapters.trusted_exe import trusted_exe

        catalog, _ = owner._layers(mode)
        matches = ranked_matches(name, catalog.entries(False))
        if not matches or matches[0][0] != 0 or sum(t == 0 for t, _ in matches) != 1:
            return False
        entry, decision = owner.resolve(name, catalog, fresh=False)
        fingerprint = decision_fingerprint(entry, decision)
        with owner._timed("signature_ms"):
            trusted = trusted_exe(goal, entry, decision)
        if owner._cards.get(name) != fingerprint or not trusted:
            return False
        owner._trusted[name] = (goal, fingerprint)
        return True
    except Exception:
        return False


def register_launch_tools(
    registry: ToolRegistry,
    *,
    mock_process: ProcessLayer | None = None,
    real_process: ProcessLayer | None = None,
    mock_catalog: CatalogLayer | None = None,
    real_catalog: CatalogLayer | None = None,
) -> None:
    tools = LaunchTools(
        mock_catalog or MockCatalogLayer(list(MOCK_APPS)),
        mock_process or MockProcessLayer(),
        real_catalog,
        real_process,
    )
    registry.register(
        ToolSpec(
            name=TOOL_APP_LAUNCH,
            description=(
                "Start an installed program (Start menu) by its name, for example Discord, "
                "Telegram or Steam. Pass the name only. Approval may be required. If several "
                "programs match, ask which one."
            ),
            args_model=LaunchArgs,
            result_model=LaunchResult,
            risk=RiskClass.MODIFY,
            execute=tools.launch,
            mock=tools.launch,
            verify=tools.verify,
            summary=tools.card,
        )
    )


def _tail(text: str, limit: int = 60) -> str:
    return text if len(text) <= limit else "\u2026" + text[-(limit - 1) :]
