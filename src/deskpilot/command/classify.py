"""Default-closed risk classifier for the restricted PowerShell command layer.

The classifier only decides risk; it never executes anything. Anything it does not
recognise is FORBIDDEN (unknown syntax) or DANGEROUS (unknown command name). The result
is advisory input for the action gate and is never a permission.

Known limits, by design: overwriting an existing file without -Force stays MODIFY (the approval
policy for MODIFY decides); wildcards are never expanded, they only escalate or deny.
"""

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from pathlib import Path, PureWindowsPath
from typing import Literal

from pydantic import BaseModel, ConfigDict

from deskpilot.command import tables as T
from deskpilot.command.astmodel import AstNode, ParseFailed
from deskpilot.command.ceilings import MAX_STAGES
from deskpilot.command.parser import Parser
from deskpilot.limits import HARD_DENY_FILE_PATTERNS
from deskpilot.policy.paths import PathPolicy
from deskpilot.policy.types import RiskClass

_ORDER = {RiskClass.READ: 0, RiskClass.MODIFY: 1, RiskClass.DANGEROUS: 2, RiskClass.FORBIDDEN: 3}
ALLOWED_TYPES = frozenset(
    {
        "ScriptBlockAst",
        "NamedBlockAst",
        "PipelineAst",
        "CommandAst",
        "CommandParameterAst",
        "StringConstantExpressionAst",
        "ConstantExpressionAst",
        "ArrayLiteralAst",
        "VariableExpressionAst",
    }
)
_STRING_TYPES = frozenset({"BareWord", "SingleQuoted", "DoubleQuoted"})
_LITERAL_VARS = frozenset({"true", "false", "null"})
_BAD_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
_NAME_RE = re.compile(r"[A-Za-z0-9_.+\-\\/:~]+")
_PARAM_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*")
_URL_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]+)://")
_WILD_RE = re.compile(r"[*?\[]")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_SLASH_FLAG_RE = re.compile(r"^/[A-Za-z?][A-Za-z0-9?]*(:.*)?$")
_PLUS_FLAG_RE = re.compile(r"^\+[A-Za-z]$")
_DIGIT_FLAG_RE = re.compile(r"^-\d+$")
_BOOL_WORDS = frozenset({"true", "false", "0", "1", "yes", "no", "null"})
_PLAIN_REQ_RE = re.compile(
    r"(@[a-z0-9._-]+/)?[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9._,-]+\])?"
    r"(@[A-Za-z0-9.^~*-]+|(===|==|>=|<=|~=|!=|<|>)[A-Za-z0-9.*+!-]+)?"
)


class Classification(BaseModel):
    model_config = ConfigDict(frozen=True)

    risk: RiskClass
    kind: Literal["native", "cmdlet"] | None
    text: str
    argv: tuple[str, ...] = ()
    command_names: tuple[str, ...] = ()
    paths: tuple[Path, ...] = ()
    reasons: tuple[str, ...] = ()


class _Deny(Exception):
    """Internal: the command is FORBIDDEN for this reason code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class _Ctx:
    cwd: Path
    policy: PathPolicy
    paths: list[Path] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    floor: RiskClass = RiskClass.READ  # escalations found while checking arguments


@dataclass(frozen=True)
class _Item:
    """One command element after the AST walk: a parameter ("flag") or an argument."""

    kind: Literal["flag", "value"]
    text: str
    attached: bool = False  # value written as -name:value
    quoted: bool = False
    literal: bool = False  # $true/$false/$null
    number: bool = False
    in_array: bool = False
    group: int = -1  # AST index of the array literal this value belongs to


@dataclass(frozen=True)
class _Stage:
    name: str  # as written
    cmd: str  # normalized
    explicit: bool  # path or .exe: no alias resolution
    path_invoked: bool
    cmdlet: bool
    items: tuple[_Item, ...]


def _max(*risks: RiskClass) -> RiskClass:
    return max(risks, key=_ORDER.__getitem__)


def classify(text: str, cwd: Path, *, parser: Parser, path_policy: PathPolicy) -> Classification:
    ctx = _Ctx(cwd, path_policy)
    try:
        return _classify(text, ctx, parser)
    except _Deny as deny:
        reason = deny.reason
    except ParseFailed as exc:
        reason = f"parse_failed:{exc}"
    except Exception:
        reason = "classifier_error"
    return Classification(
        risk=RiskClass.FORBIDDEN,
        kind=None,
        text=text,
        command_names=tuple(ctx.names),
        reasons=(reason,),
    )


def _classify(text: str, ctx: _Ctx, parser: Parser) -> Classification:
    cwd_check = ctx.policy.check(str(ctx.cwd))
    if not cwd_check.ok:
        raise _Deny(f"cwd_denied:{_why(cwd_check.reason)}")
    parsed = parser.parse(text)
    if parsed.errors:
        raise _Deny(f"parse_failed:{parsed.errors[0]}")
    for node in parsed.nodes:
        if node.type not in ALLOWED_TYPES:
            raise _Deny(f"unknown_syntax:{node.type}")
    stages = _read_stages(parsed.nodes)
    ctx.names.extend(s.cmd for s in stages)
    for s in stages:
        _check_name(s)
    if len(stages) > 1 and any(not s.cmdlet for s in stages):
        raise _Deny("native_in_pipeline")
    if stages[0].cmd in T.DOWNLOAD_CMDLETS and any(
        s.cmd not in T.DOWNLOAD_SINKS and not s.cmd.startswith("format-") for s in stages[1:]
    ):
        raise _Deny("download_pipeline")
    risk = RiskClass.READ
    for idx, s in enumerate(stages):
        risk = _max(risk, _stage_risk(s, ctx, idx, stages))
    risk = _max(risk, ctx.floor)
    native = not stages[0].cmdlet
    argv = (stages[0].name, *_native_args(stages[0])) if native else ()
    return Classification(
        risk=risk,
        kind="native" if native else "cmdlet",
        text=text,
        argv=argv,
        command_names=tuple(ctx.names),
        paths=tuple(dict.fromkeys(ctx.paths)),
        reasons=tuple(ctx.reasons),
    )


def _why(reason: object) -> str:
    return str(getattr(reason, "value", reason or "invalid"))


# --- AST walk ---


def _read_stages(nodes: tuple[AstNode, ...]) -> list[_Stage]:
    kids: dict[int | None, list[AstNode]] = defaultdict(list)
    for n in nodes:
        kids[n.parent].append(n)
    roots = kids[None]
    if len(roots) != 1 or roots[0].type != "ScriptBlockAst":
        raise _Deny("unknown_syntax:structure")
    blocks = kids[roots[0].index]
    if len(blocks) != 1 or blocks[0].type != "NamedBlockAst":
        raise _Deny("unknown_syntax:structure")
    pipes = kids[blocks[0].index]
    if not pipes:
        raise _Deny("empty_command")
    if len(pipes) > 1:
        raise _Deny("multiple_statements")
    if pipes[0].type != "PipelineAst":
        raise _Deny(f"unknown_syntax:{pipes[0].type}")
    cmds = kids[pipes[0].index]
    if not 1 <= len(cmds) <= MAX_STAGES:
        raise _Deny("too_many_stages")
    seen = {roots[0].index, blocks[0].index, pipes[0].index}
    stages = []
    for cmd in cmds:
        if cmd.type != "CommandAst":
            raise _Deny(f"unknown_syntax:{cmd.type}")
        seen.add(cmd.index)
        stages.append(_read_stage(cmd, kids, seen))
    if len(seen) != len(nodes):
        raise _Deny("unknown_syntax:structure")
    return stages


def _read_stage(cmd: AstNode, kids: dict[int | None, list[AstNode]], seen: set[int]) -> _Stage:
    if cmd.op != "Unknown":
        raise _Deny(f"invocation_operator:{cmd.op}")
    elements = kids[cmd.index]
    head = elements[0] if elements else None
    if (
        head is None
        or cmd.name is None
        or head.type != "StringConstantExpressionAst"
        or head.string_type != "BareWord"
        or head.value != cmd.name
    ):
        raise _Deny("non_bare_command_name")
    seen.add(head.index)
    name = cmd.name
    if not _NAME_RE.fullmatch(name):
        raise _Deny("suspicious_name")
    lower = name.casefold()
    path_invoked = any(c in lower for c in "\\/:")
    base = re.split(r"[\\/]", lower)[-1]
    explicit = path_invoked or base.endswith(".exe")
    base = base.removesuffix(".exe")
    if not base:
        raise _Deny("suspicious_name")
    if base.endswith(T.SCRIPT_SUFFIXES):
        raise _Deny(f"script_exec:{base}")
    resolved = base if explicit else T.ALIASES.get(base, base)
    cmdlet = not explicit and (resolved in T.CMDLETS or "-" in resolved)
    items: list[_Item] = []
    for element in elements[1:]:
        items.extend(_read_element(element, kids, seen, resolved == "git" and not path_invoked))
    return _Stage(name, resolved, explicit, path_invoked, cmdlet, tuple(items))


def _read_element(
    node: AstNode,
    kids: dict[int | None, list[AstNode]],
    seen: set[int],
    allow_dd: bool = False,
) -> list[_Item]:
    seen.add(node.index)
    match node.type:
        case "StringConstantExpressionAst" | "ConstantExpressionAst" | "VariableExpressionAst":
            return [_read_value(node)]
        case "ArrayLiteralAst":
            members = kids[node.index]
            seen.update(m.index for m in members)
            return [
                replace(_read_value(m, in_array=True), group=node.index)
                if m.type in ("StringConstantExpressionAst", "ConstantExpressionAst")
                else _unknown(m)
                for m in members
            ]
        case "CommandParameterAst":
            if allow_dd and node.name == "-" and not kids[node.index]:
                return [_Item("flag", "-")]  # end-of-options marker, git only
            if node.name is None or not _PARAM_RE.fullmatch(node.name):
                raise _Deny("suspicious_parameter")
            out = [_Item("flag", node.name)]
            for child in kids[node.index]:
                seen.add(child.index)
                out.append(_read_value(child, attached=True))
            return out
    raise _Deny(f"unknown_syntax:{node.type}")


def _unknown(node: AstNode) -> _Item:
    raise _Deny(f"unknown_syntax:{node.type}")


def _read_value(node: AstNode, *, attached: bool = False, in_array: bool = False) -> _Item:
    if node.type == "VariableExpressionAst":
        if node.splat:
            raise _Deny("splat")
        if (node.name or "").casefold() not in _LITERAL_VARS:
            raise _Deny("unknown_syntax:VariableExpressionAst")
        return _Item("value", node.name or "", attached, literal=True, in_array=in_array)
    if node.type not in ("StringConstantExpressionAst", "ConstantExpressionAst"):
        raise _Deny(f"unknown_syntax:{node.type}")
    if node.type == "StringConstantExpressionAst" and node.string_type not in _STRING_TYPES:
        raise _Deny("unknown_syntax:here_string")
    value = node.value
    if value is None:
        raise _Deny("suspicious_argument")
    if any(unicodedata.category(c) in _BAD_CATEGORIES for c in value):
        raise _Deny("suspicious_argument")
    if value == "--%" or value[:1] in T.DASHES or (value[:1] == "-" and value[1:2] in T.DASHES):
        raise _Deny("suspicious_argument")
    return _Item(
        "value",
        value,
        attached,
        quoted=node.type == "StringConstantExpressionAst" and node.string_type != "BareWord",
        number=node.type == "ConstantExpressionAst",
        in_array=in_array,
    )


# --- names ---


def _check_name(stage: _Stage) -> None:
    cmd = stage.cmd
    if cmd in T.FORBIDDEN_NAMES or any(fnmatchcase(cmd, p) for p in T.FORBIDDEN_NAME_PATTERNS):
        raise _Deny(f"forbidden_name:{cmd}")


# --- per-stage risk ---------------------------------------------------------------------------


def _stage_risk(stage: _Stage, ctx: _Ctx, idx: int, stages: list[_Stage]) -> RiskClass:
    risk = RiskClass.DANGEROUS if stage.path_invoked else RiskClass.READ
    if stage.path_invoked:
        ctx.reasons.append("path_invoked")
        _check_path(stage.name, ctx)
    if stage.cmdlet:
        return _max(risk, _cmdlet_risk(stage, ctx, idx, stages))
    return _max(risk, _native_risk(stage, ctx))


def _escalate(ctx: _Ctx, reason: str) -> None:
    ctx.floor = RiskClass.DANGEROUS
    if reason not in ctx.reasons:
        ctx.reasons.append(reason)


def _denied_name(component: str) -> bool:
    """True if a file name (or a glob that could match one) hits a hard-denied name."""
    c = component.casefold()
    patterns = [p.casefold() for p in HARD_DENY_FILE_PATTERNS]
    if any(fnmatchcase(c, p) for p in patterns):
        return True
    if _WILD_RE.search(c) and re.sub(r"[*?\[\]]", "", c):
        return any(fnmatchcase(p.replace("*", "x"), c) for p in patterns)
    return False


def _check_glob(text: str, ctx: _Ctx) -> None:
    """-Include/-Filter/-Exclude values: denied names are FORBIDDEN, any wildcard escalates."""
    if _denied_name(re.split(r"[\\/]", text)[-1]):
        raise _Deny("path_denied:denied_name_pattern")
    if _WILD_RE.search(text):
        _escalate(ctx, "wildcard")


def _check_write_target(resolved: Path, raw: str) -> None:
    parts = [p.casefold() for p in resolved.parts]
    name = parts[-1]
    if (
        any(d in parts for d in T.WRITE_TARGET_DIRS)
        or name in T.WRITE_TARGET_NAMES
        or name.endswith(T.WRITE_SUFFIXES)
        or raw.casefold().endswith(T.WRITE_SUFFIXES)
    ):
        raise _Deny(f"write_target:{name}")


def _check_path(raw: str, ctx: _Ctx) -> Path:
    if _WILD_RE.search(raw):
        _check_glob(raw, ctx)
    check = ctx.policy.check(_anchor(_literal_prefix(raw), ctx.cwd))
    if not check.ok or check.resolved is None:
        raise _Deny(f"path_denied:{_why(check.reason)}")
    ctx.paths.append(check.resolved)
    return check.resolved


def _literal_prefix(raw: str) -> str:
    """Wildcards are checked on the literal directory prefix; a wildcard root is denied."""
    if not _WILD_RE.search(raw):
        return raw
    parts = re.split(r"[\\/]", raw)
    if _WILD_RE.search(parts[0]) and (parts[0].endswith(":") or raw.startswith(("\\\\", "//"))):
        raise _Deny("path_denied:wildcard_root")
    keep = []
    for part in parts:
        if _WILD_RE.search(part):
            break
        keep.append(part)
    prefix = "\\".join(keep)
    if _DRIVE_RE.fullmatch(prefix):
        prefix += "\\"
    return prefix or "."


def _anchor(raw: str, cwd: Path) -> str:
    if raw.startswith(("~", "%")):
        return raw
    pure = PureWindowsPath(raw)
    if pure.is_absolute() or pure.drive.startswith("\\\\"):
        return raw
    return str(PureWindowsPath(cwd) / raw)


def _is_pathlike(text: str) -> bool:
    return any(c in text for c in "\\/:") or text.startswith((".", "~"))


def _check_value(item: _Item, forbid_values: frozenset[str] = frozenset()) -> None:
    """Checks that apply to every argument text: providers, URL schemes, forbidden values."""
    text = item.text
    if T.PROVIDER_RE.search(text):
        raise _Deny("forbidden_provider")
    if text.casefold() in forbid_values:
        raise _Deny(f"forbidden_value:{text.casefold()}")
    url = _URL_RE.match(text)
    if url and url.group(1).casefold() not in ("http", "https"):
        raise _Deny(f"url_scheme:{url.group(1).casefold()}")


def _is_url(text: str) -> bool:
    return _URL_RE.match(text) is not None


# --- cmdlets ---

_EMPTY = T.CmdSpec(RiskClass.DANGEROUS)
_GLOB_PARAMS = frozenset({"filter", "include", "exclude"})
_SOURCE_PARAMS = frozenset({"path", "literalpath", "pspath", "lp", "filepath"})
_STRING_OUTPUT = frozenset({"get-content", "out-string", "write-output", "convertto-json"})
_PASS_THROUGH = frozenset({"select-object", "sort-object", "where-object"})


def _units(items: tuple[_Item, ...]) -> list[list[_Item]]:
    """Group the members of one array literal so they share a role."""
    units: list[list[_Item]] = []
    for it in items:
        if units and it.group >= 0 and units[-1][-1].group == it.group:
            units[-1].append(it)
        else:
            units.append([it])
    return units


def _string_fed(stages: list[_Stage], idx: int) -> bool:
    """True if stage idx receives plain strings (never file or process objects)."""
    prev = stages[idx - 1].cmd
    if prev in _STRING_OUTPUT:
        return True
    return prev in _PASS_THROUGH and idx > 1 and _string_fed(stages, idx - 1)


def _cmdlet_risk(stage: _Stage, ctx: _Ctx, idx: int, stages: list[_Stage]) -> RiskClass:
    known = T.CMDLETS.get(stage.cmd)
    spec = known or _EMPTY
    risk = spec.risk
    if known is None:
        ctx.reasons.append(f"unknown_command:{stage.cmd}")
    elif risk is RiskClass.DANGEROUS:
        ctx.reasons.append(f"dangerous_command:{stage.cmd}")
    units = _units(stage.items)
    bound: set[str] = set()
    positional: list[list[_Item]] = []
    roles: list[tuple[_Item, str]] = []
    sources: set[int] = set()  # ids of items bound to a source path parameter
    forbidden = T.GLOBAL_FORBIDDEN_PARAMS | spec.forbid
    i = 0
    while i < len(units):
        unit = units[i]
        first = unit[0]
        if first.kind == "value":
            positional.append(unit)
            i += 1
            continue
        p = first.text.casefold()
        if any(f.startswith(p) for f in forbidden):
            raise _Deny(f"forbidden_param:{p}")
        matches = {p} if p in spec.known else {k for k in spec.known if k.startswith(p)}
        bound |= matches
        if spec.risk is RiskClass.MODIFY and "force".startswith(p):
            risk = _max(risk, RiskClass.DANGEROUS)
            ctx.reasons.append("force_escalation")
        role = "unknown"
        if matches & spec.path:
            role = "path"
        elif matches & _GLOB_PARAMS:
            role = "glob"
        elif matches and matches <= spec.switches:
            role = "switch"
        elif matches:
            role = "value"
        elif known is not None:
            risk = _max(risk, RiskClass.DANGEROUS)
            ctx.reasons.append(f"unknown_param:{p}")
        nxt = units[i + 1] if i + 1 < len(units) and units[i + 1][0].kind == "value" else None
        take = nxt is not None and (role != "switch" or nxt[0].attached)
        if (
            "windowstyle".startswith(p)
            and "windowstyle" in spec.val
            and nxt is not None
            and nxt[0].text.casefold() in ("hidden", "1")
        ):
            raise _Deny("forbidden_param:windowstyle_hidden")
        if "argumentlist".startswith(p):
            roles.append((first, "arglist"))
        if take and nxt is not None:
            roles.extend((it, role) for it in nxt)
            if matches & _SOURCE_PARAMS:
                sources.update(id(it) for it in nxt)
            i += 2
        else:
            i += 1
    free = [n for n in spec.pos if n not in bound]
    for k, unit in enumerate(positional):
        name = free[k] if k < len(free) else None
        role = "path" if name in spec.path else "glob" if name in _GLOB_PARAMS else "positional"
        roles.extend((it, role) for it in unit)
        if name in _SOURCE_PARAMS:
            sources.update(id(it) for it in unit)
    exec_targets: list[str] = []
    has_path = False
    for item, role in roles:
        if item.kind == "flag":
            continue
        _check_value(item, spec.forbid_values)
        if role == "path":
            has_path = has_path or id(item) in sources
            if item.literal:
                raise _Deny("suspicious_argument")
        if role == "glob":
            _check_glob(item.text, ctx)
            continue
        if _is_url(item.text):
            continue
        pathlike = (
            role == "path" or _is_pathlike(item.text) or (role == "unknown" and bool(spec.path))
        )
        if pathlike:
            resolved = _check_path(item.text, ctx)
            if role == "path":
                exec_targets.append(item.text)
            if spec.risk is RiskClass.MODIFY:
                _check_write_target(resolved, item.text)
    if idx > 0 and spec.path and not has_path:
        # The path comes from the pipeline (strings, file or process objects): it cannot be
        # checked. Only Select-String may read strings as text rather than as paths.
        if spec.risk is not RiskClass.READ:
            raise _Deny(f"pipeline_path:{stage.cmd}")
        if not (stage.cmd == "select-string" and _string_fed(stages, idx)):
            risk = _max(risk, RiskClass.DANGEROUS)
            ctx.reasons.append(f"pipeline_path:{stage.cmd}")
    if "argumentlist" in spec.val and any(r == "arglist" for _, r in roles):
        target = exec_targets[0] if exec_targets else ""
        base = re.split(r"[\\/]", target.casefold())[-1].removesuffix(".exe")
        if base not in T.ARGLIST_ALLOWED_EXES:
            raise _Deny("forbidden_param:argumentlist")
    if spec.target:
        for target in exec_targets:
            base = re.split(r"[\\/]", target.casefold())[-1]
            if base.endswith(T.SCRIPT_SUFFIXES):
                raise _Deny(f"script_exec:{base}")
            if base.removesuffix(".exe") in T.FORBIDDEN_NAMES:
                raise _Deny(f"forbidden_name:{base.removesuffix('.exe')}")
    return risk


# --- natives ---


@dataclass(frozen=True)
class _Arg:
    text: str
    flag: bool
    value_text: str | None = None  # the part after = / : for flags written as one token


def _native_args(stage: _Stage) -> tuple[str, ...]:
    return tuple(a.text for a in _arguments(stage, T.NativeSpec(RiskClass.DANGEROUS)))


def _arguments(stage: _Stage, spec: T.NativeSpec) -> list[_Arg]:
    out: list[_Arg] = []
    after_dd = False
    for item in stage.items:
        if item.in_array or item.literal:
            raise _Deny("suspicious_argument")
        if item.number and not re.fullmatch(r"-?\d+", item.text):
            raise _Deny("suspicious_argument")
        if item.kind == "flag":
            out.append(_Arg(f"-{item.text}", True))
            after_dd = after_dd or item.text == "-"
        elif item.attached and out and out[-1].flag:
            out[-1] = _Arg(f"{out[-1].text}:{item.text}", True, item.text)
        else:
            text = item.text
            flag = text.startswith("-") and len(text) > 1 and not after_dd
            if spec.slash_flags:
                flag = flag or bool(_SLASH_FLAG_RE.match(text) or _PLUS_FLAG_RE.match(text))
            out.append(_Arg(text, flag, text.split("=", 1)[1] if flag and "=" in text else None))
    return out


def _flag_key(arg: _Arg, spec: T.NativeSpec) -> str:
    text = arg.text
    if text in spec.flags:
        return text
    if _DIGIT_FLAG_RE.match(text):
        return "-N"
    if text.startswith("/"):
        return text.split(":", 1)[0].casefold()
    if spec.slash_flags and text[:1] in "+-":
        return text.split(":", 1)[0].casefold()
    return text.split("=", 1)[0].split(":", 1)[0]


def _native_risk(stage: _Stage, ctx: _Ctx) -> RiskClass:
    name = stage.cmd
    spec = None if stage.path_invoked else T.NATIVES.get(name)
    listed = spec is not None
    args = _arguments(stage, spec or T.NativeSpec(RiskClass.DANGEROUS))
    risk = RiskClass.DANGEROUS
    if spec is not None:
        risk, reasons = _listed_native(spec, args)
        ctx.reasons.extend(reasons)
        if spec.risk is RiskClass.DANGEROUS:
            ctx.reasons.append(f"dangerous_command:{name}")
    elif not stage.path_invoked and name in T.PYTHON_NAMES:
        risk, reasons = _python(args)
        ctx.reasons.extend(reasons)
        listed = True
    else:
        ctx.reasons.append(f"unknown_command:{name}")
    if not listed:
        _check_unlisted_params(stage)
    first_value = next((n for n, a in enumerate(args) if not a.flag), -1)
    skip_first = spec is not None and (
        bool(spec.subs)
        or (
            spec.pattern_first
            and not any(_flag_key(a, spec) in ("/c", "/g") for a in args if a.flag)
        )
    )
    write = spec is not None and spec.file_args and spec.risk is RiskClass.MODIFY
    skip_next = False
    after_dd = False
    for n, arg in enumerate(args):
        text = arg.text
        if arg.flag:
            after_dd = after_dd or text == "--"
            skip_next = spec is not None and _flag_key(arg, spec) in spec.value_flags
            for part in _flag_value_parts(arg):
                _check_value(_Item("value", part))
                resolved = _check_path(part, ctx)
                if write:
                    _check_write_target(resolved, part)
            continue
        _check_value(_Item("value", text))
        if _is_url(text):
            if spec is None or not spec.url_ok:
                risk = _max(risk, RiskClass.DANGEROUS)
                ctx.reasons.append("url_argument")
            continue
        if (skip_next and not after_dd) or (n == first_value and skip_first):
            skip_next = False
            continue
        if (spec is not None and spec.file_args) or _is_pathlike(text):
            resolved = _check_path(text, ctx)
            if write:
                _check_write_target(resolved, text)
    return risk


def _flag_value_parts(arg: _Arg) -> list[str]:
    """Path-like values written inside a flag: /d:dir1;dir2 and --opt=./x."""
    if arg.text.startswith("/") and ":" in arg.text:
        value = arg.text.split(":", 1)[1]
        return [v for v in value.split(";") if _is_pathlike(v) or _WILD_RE.search(v)]
    if arg.value_text is not None and (
        arg.value_text.startswith((".", "~")) or any(c in arg.value_text for c in "\\/")
    ):
        return [arg.value_text]
    return []


def _check_unlisted_params(stage: _Stage) -> None:
    for item in stage.items:
        if item.kind == "flag" and any(
            f.startswith(item.text.casefold()) for f in T.GLOBAL_FORBIDDEN_PARAMS
        ):
            raise _Deny(f"forbidden_param:{item.text.casefold()}")


def _python(args: list[_Arg]) -> tuple[RiskClass, list[str]]:
    if len(args) >= 2 and args[0].text == "-m" and args[1].text == "pip" and not args[1].flag:
        return _listed_native(T.PIP, args[2:])
    if args and all(a.flag and a.text in T.PYTHON_READ_FLAGS for a in args):
        return RiskClass.READ, []
    return RiskClass.DANGEROUS, ["native_dangerous:python"]


def _listed_native(spec: T.NativeSpec, args: list[_Arg]) -> tuple[RiskClass, list[str]]:
    reasons: list[str] = []
    for a in args:
        if a.flag and _flag_key(a, spec).casefold() in spec.forbid_flags:
            raise _Deny(f"forbidden_flag:{_flag_key(a, spec)}")
    flags = [a for a in args if a.flag]
    values = [a for a in args if not a.flag]
    sub = None
    risk = spec.risk
    first_value = next((n for n, a in enumerate(args) if not a.flag), len(args))
    allowed = spec.flags
    if spec.subs and values:
        sub = spec.sub(values[0].text.casefold())
        if sub is None:
            return RiskClass.DANGEROUS, [f"unlisted_subcommand:{values[0].text}"]
        risk = sub.risk
    for n, f in enumerate(args):
        if not f.flag:
            continue
        key = _flag_key(f, spec)
        # flags before the subcommand are global options: only the top-level list applies
        ok = allowed if n < first_value or sub is None else allowed | sub.flags
        if key not in ok:
            risk = RiskClass.DANGEROUS
            reasons.append(f"unlisted_flag:{key}")
    extra = values[1:] if sub is not None else values
    if sub is not None:
        if sub.value_risk is not None and extra:
            risk = _max(risk, sub.value_risk)
        if sub.danger_values and any(v.text in sub.danger_values for v in extra):
            risk = RiskClass.DANGEROUS
            reasons.append("dangerous_argument")
        if sub.local_install and any(_local_arg(v.text) for v in extra):
            risk = RiskClass.DANGEROUS
            reasons.append("local_install")
        if sub.require_flag and not _flag_once(sub.require_flag, flags, extra, spec):
            risk = RiskClass.DANGEROUS
            reasons.append(f"missing_flag:{sub.require_flag}")
    elif extra and not spec.values_ok:
        risk = RiskClass.DANGEROUS
        reasons.append("unexpected_argument")
    if not _within_bounds(spec, args):
        risk = RiskClass.DANGEROUS
        reasons.append("unbounded")
    return risk, reasons


def _flag_once(flag: str, flags: list[_Arg], values: list[_Arg], spec: T.NativeSpec) -> bool:
    """The flag appears exactly once, bare or =true, and no boolean word follows as a value."""
    used = [f for f in flags if _flag_key(f, spec) == flag]
    if len(used) != 1 or used[0].text not in (flag, f"{flag}=true"):
        return False
    return not any(v.text.casefold() in _BOOL_WORDS for v in values)


def _local_arg(text: str) -> bool:
    """Anything but a plain requirement token (name[extras] with a version) is local/unknown."""
    return _PLAIN_REQ_RE.fullmatch(text) is None or text.casefold().endswith(T.ARCHIVE_SUFFIXES)


def _within_bounds(spec: T.NativeSpec, args: list[_Arg]) -> bool:
    """Each bounded flag may appear once, with a numeric value up to its limit."""
    for flag, limit in spec.bounded:
        seen = [(i, a) for i, a in enumerate(args) if a.flag and a.text.split(":", 1)[0] == flag]
        if len(seen) > 1:
            return False
        for i, a in seen:
            raw = a.value_text or (
                args[i + 1].text if i + 1 < len(args) and not args[i + 1].flag else ""
            )
            if not (raw.isdigit() and int(raw) <= limit):
                return False
    return True
