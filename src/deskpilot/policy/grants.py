"""Standing permissions ("grants"): a saved rule "this tool, in this folder tree, without asking".

Only the user creates a grant (the "always allow" button or a confirmed phrase). No model text,
tool output or web content reaches this module as authority: a grant is built from a validated
`GrantOffer`, and `GrantStore.covers()` reads only the validated fields of an `ActionRequest`.

A grant never turns DENY into ALLOW: the gate runs its forbidden, path and budget checks first.
The store file lives in the hard-denied DeskPilot settings folder, so no tool can write it.
Anything unreadable, malformed, oversized or unknown yields NO grant, never a wider rule.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import unicodedata
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from deskpilot.limits import (
    CREATE_ONLY_TOOLS,
    GRANT_APP_TOOLS,
    GRANTABLE_TOOLS,
    MAX_GRANTS,
    MAX_GRANTS_FILE_BYTES,
)
from deskpilot.policy.paths import PathPolicy
from deskpilot.policy.types import ActionRequest, RiskClass
from deskpilot.settings import default_settings_path

GrantSource = Literal["button", "phrase"]
_APP_MAX = 64
_SCOPE_MAX = 1024

_VERBS: dict[str, tuple[str, str]] = {
    "files.create_file": ("Создавать файлы", "Create files"),
    "files.create_folder": ("Создавать папки", "Create folders"),
    "files.write": ("Записывать новые текстовые файлы", "Write new text files"),
    "files.append": ("Дописывать в конец текстовых файлов", "Append to the end of text files"),
    "files.copy": ("Копировать файлы и папки", "Copy files and folders"),
    "files.move": ("Перемещать файлы и папки", "Move files and folders"),
    "files.rename": ("Переименовывать файлы и папки", "Rename files and folders"),
    "app.type_text": ("Дописывать текст в приложении", "Add text in the app"),
    "app.close": ("Закрывать приложение", "Close the app"),
}


class GrantError(ValueError):
    """A grant could not be added or saved; nothing was stored."""


def default_grants_path() -> Path:
    """Next to the settings file: the folder is hard-denied for every file tool."""
    return default_settings_path().parent / "grants.json"


def normalize_app(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    return " ".join(folded.split()).removesuffix(".exe")


def _grant_id(tool: str, scope: str | None, app: str | None) -> str:
    payload = json.dumps([tool, scope, app], ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _parts(path: Path) -> tuple[str, ...]:
    return tuple(os.path.normcase(p) for p in path.parts)


def _within(path: Path, scope: Path) -> bool:
    p, s = _parts(path), _parts(scope)
    return len(p) >= len(s) and p[: len(s)] == s


def _check_fields(tool: str, scope: str | None, app: str | None) -> None:
    if tool not in GRANTABLE_TOOLS:
        raise ValueError("tool cannot be granted")
    if tool in GRANT_APP_TOOLS:
        if scope is not None or not app:
            raise ValueError("app tools need an app id and no folder")
    elif app is not None or scope is None:
        raise ValueError("file tools need a folder and no app id")
    if app is not None and (app != normalize_app(app) or not 0 < len(app) <= _APP_MAX):
        raise ValueError("bad app id")
    if scope is not None and (len(scope) > _SCOPE_MAX or not Path(scope).is_absolute()):
        raise ValueError("scope must be an absolute path")


class GrantOffer(BaseModel):
    """The exact rule that would be saved. Descriptions are built by code from these fields."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool: str
    scope: str | None = None  # resolved folder; None for app tools (and for "anywhere" on revoke)
    app: str | None = None

    @field_validator("tool")
    @classmethod
    def _grantable(cls, tool: str) -> str:
        if tool not in GRANTABLE_TOOLS:
            raise ValueError("tool cannot be granted")
        return tool

    def describe(self, language: Literal["ru", "en"]) -> str:
        ru, en = _VERBS[self.tool]
        verb = ru if language == "ru" else en
        if self.app is not None:
            return f"{verb} {self.app}" + (
                " без запроса" if language == "ru" else " without asking"
            )
        if self.scope is None:
            where = "везде" if language == "ru" else "anywhere"
            return f"{verb}: {where}"
        if language == "ru":
            return f"{verb} в папке {self.scope} без запроса"
        return f"{verb} in the folder {self.scope} without asking"

    @property
    def description_ru(self) -> str:
        return self.describe("ru")

    @property
    def description_en(self) -> str:
        return self.describe("en")


class Grant(BaseModel):
    """One saved rule. The id is derived from the rule, so an edited file is detected."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    tool: str
    scope: str | None = None
    app: str | None = None
    created_at: datetime
    source: GrantSource

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _check_fields(self.tool, self.scope, self.app)
        if self.id != _grant_id(self.tool, self.scope, self.app):
            raise ValueError("grant id does not match the rule")
        return self

    @classmethod
    def create(cls, offer: GrantOffer, source: GrantSource, *, scope: str | None) -> Self:
        return cls(
            id=_grant_id(offer.tool, scope, offer.app),
            tool=offer.tool,
            scope=scope,
            app=offer.app,
            created_at=datetime.now(UTC),
            source=source,
        )

    def offer(self) -> GrantOffer:
        return GrantOffer(tool=self.tool, scope=self.scope, app=self.app)


class _StoreFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1]
    grants: list[Grant] = Field(max_length=MAX_GRANTS)


def _appends_only(action: ActionRequest) -> bool:
    """app.type_text with mode=replace wipes the open document: only append may be granted."""
    return action.tool != "app.type_text" or action.args.get("mode") == "append"


def _is_create_only(action: ActionRequest) -> bool:
    return action.tool in CREATE_ONLY_TOOLS and action.args.get("overwrite") is not True


class GrantStore:
    """Thread-safe, atomically written list of at most 50 grants, checked at every use."""

    def __init__(self, path: Path, paths: PathPolicy) -> None:
        self._path = path
        self._paths = paths
        self._lock = threading.RLock()
        self._grants: tuple[Grant, ...] = ()
        self._signature: tuple[int, int] | None = None
        with self._lock:
            self._sync()

    @property
    def path(self) -> Path:
        return self._path

    def list(self) -> tuple[Grant, ...]:
        with self._lock:
            self._sync()
            return self._grants

    def add(self, offer: GrantOffer, source: GrantSource) -> Grant:
        """Save the rule (deduplicated; a wider scope replaces narrower ones). Raises GrantError."""
        with self._lock:
            self._sync()
            scope = self._validated_scope(offer)
            grant = Grant.create(offer, source, scope=scope)
            kept = []
            for old in self._grants:
                if self._same_target(old, grant) and self._wider_or_equal(old, grant):
                    return old
                if not (self._same_target(old, grant) and self._wider_or_equal(grant, old)):
                    kept.append(old)
            if len(kept) >= MAX_GRANTS:
                raise GrantError(f"at most {MAX_GRANTS} standing permissions")
            self._write((*kept, grant))
            return grant

    def remove(self, grant_id: str) -> bool:
        with self._lock:
            self._sync()
            kept = tuple(g for g in self._grants if g.id != grant_id)
            if len(kept) == len(self._grants):
                return False
            self._write(kept)
            return True

    def revoke(self, offer: GrantOffer) -> int:
        """Remove grants of the offer's tool (and app) inside its scope; no scope means all."""
        with self._lock:
            self._sync()
            kept = tuple(g for g in self._grants if not self._revoked_by(g, offer))
            removed = len(self._grants) - len(kept)
            if removed:
                self._write(kept)
            return removed

    def clear(self) -> int:
        with self._lock:
            self._sync()
            count = len(self._grants)
            if count:
                self._write(())
            return count

    def covers(self, action: ActionRequest, *, create_only: bool = False) -> Grant | None:
        """The grant that lets this exact validated action run unasked, else None (fail closed).

        `create_only` (untrusted content was seen) restricts the match to tools that cannot
        overwrite. The gate decides whether grants apply at all; this checks only the rule.
        """
        try:
            if (
                action.tool not in GRANTABLE_TOOLS
                or action.risk_class is not RiskClass.MODIFY
                or action.args.get("overwrite") is True
                or not _appends_only(action)
                or (create_only and not _is_create_only(action))
            ):
                return None
            with self._lock:
                self._sync()
                for grant in self._grants:
                    if grant.tool == action.tool and self._matches(grant, action):
                        return grant
        except Exception:
            return None
        return None

    # -- internals (lock held) ----------------------------------------------------

    def _matches(self, grant: Grant, action: ActionRequest) -> bool:
        if grant.app is not None:
            app = action.args.get("app")
            return not action.paths and isinstance(app, str) and normalize_app(app) == grant.app
        scope = self._live_scope(grant)
        if scope is None or not action.paths:
            return False
        for raw in action.paths:
            checked = self._paths.check(raw)
            if not checked.ok or checked.resolved is None or not _within(checked.resolved, scope):
                return False
        return True

    def _live_scope(self, grant: Grant) -> Path | None:
        """The scope as it resolves right now; None if it moved or the policy rejects it."""
        if grant.scope is None:
            return None
        checked = self._paths.check(grant.scope)
        if not checked.ok or checked.resolved is None:
            return None
        if _parts(checked.resolved) != _parts(Path(grant.scope)):
            return None
        return checked.resolved

    def _validated_scope(self, offer: GrantOffer) -> str | None:
        try:
            _check_fields(offer.tool, offer.scope, offer.app)
        except ValueError as exc:
            raise GrantError(str(exc)) from exc
        if offer.scope is None:
            return None
        checked = self._paths.check(offer.scope)
        if not checked.ok or checked.resolved is None:
            raise GrantError(f"folder is not allowed: {checked.detail}")
        if not checked.resolved.is_dir():
            raise GrantError("folder does not exist")
        return str(checked.resolved)

    @staticmethod
    def _same_target(a: Grant, b: Grant) -> bool:
        return a.tool == b.tool and a.app == b.app

    @staticmethod
    def _wider_or_equal(wide: Grant, narrow: Grant) -> bool:
        if wide.scope is None or narrow.scope is None:
            return wide.scope == narrow.scope
        return _within(Path(narrow.scope), Path(wide.scope))

    @staticmethod
    def _revoked_by(grant: Grant, offer: GrantOffer) -> bool:
        if grant.tool != offer.tool or (offer.app is not None and grant.app != offer.app):
            return False
        if offer.scope is None or grant.scope is None:
            return True
        return _within(Path(grant.scope), Path(offer.scope))

    def _signature_now(self) -> tuple[int, int] | None:
        try:
            st = self._path.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _sync(self) -> None:
        signature = self._signature_now()
        if signature != self._signature:
            self._grants = self._read()
            self._signature = signature

    def _read(self) -> tuple[Grant, ...]:
        try:
            with self._path.open("rb") as fh:
                raw = fh.read(MAX_GRANTS_FILE_BYTES + 1)
            if len(raw) > MAX_GRANTS_FILE_BYTES:
                return ()
            data: Any = json.loads(raw.decode("utf-8"))
            grants = _StoreFile.model_validate(data).grants
            return tuple(g for g in grants if g.scope is None or self._paths.check(g.scope).ok)
        except (OSError, ValueError, ValidationError):
            return ()

    def _write(self, grants: tuple[Grant, ...]) -> None:
        document = {"version": 1, "grants": [g.model_dump(mode="json") for g in grants]}
        text = json.dumps(document, ensure_ascii=False, indent=2)
        temp = self._path.with_name(f".{self._path.name}.{uuid.uuid4().hex}.tmp")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temp.write_text(text, encoding="utf-8")
            os.replace(temp, self._path)
        except OSError as exc:
            temp.unlink(missing_ok=True)
            raise GrantError("cannot save standing permissions") from exc
        self._grants = grants
        self._signature = self._signature_now()


def _common_scope(paths: list[Path]) -> Path | None:
    shared: list[str] = []
    for group in zip(*(p.parts for p in paths), strict=False):
        if len({os.path.normcase(part) for part in group}) != 1:
            break
        shared.append(group[0])
    return Path(*shared) if shared else None


def offer_for(action: ActionRequest, path_policy: PathPolicy) -> GrantOffer | None:
    """The exact rule the "always allow" button would save for this action, or None.

    Built only from the validated action and the path policy; never from model text.
    """
    try:
        if action.tool not in GRANTABLE_TOOLS or action.risk_class is not RiskClass.MODIFY:
            return None
        if action.tool in GRANT_APP_TOOLS:
            app = action.args.get("app")
            if (
                not _appends_only(action)
                or action.paths
                or not isinstance(app, str)
                or not normalize_app(app)
            ):
                return None
            return GrantOffer(tool=action.tool, app=normalize_app(app))
        if not action.paths or action.args.get("overwrite") is True:
            return None
        resolved = []
        for raw in action.paths:
            checked = path_policy.check(raw)
            if not checked.ok or checked.resolved is None:
                return None
            resolved.append(checked.resolved)
        scope = resolved[0].parent if len(resolved) == 1 else _common_scope(resolved)
        if scope is not None and len(resolved) > 1 and not scope.is_dir():
            scope = scope.parent
        if scope is None:
            return None
        checked = path_policy.check(str(scope))
        if not checked.ok or checked.resolved is None:
            return None
        return GrantOffer(tool=action.tool, scope=str(checked.resolved))
    except Exception:
        return None
