"""Validate the request, render both files and write them without overwriting anything."""

from __future__ import annotations

import keyword
import re
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import deskpilot.adapters
from deskpilot.scaffold import templates as t

SDK_DOC: Final = "docs/ADAPTER_SDK.md"
MAX_TOOLS: Final = 8
_NAME_RE: Final = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")
_MAX_IDENT: Final = 16
_LINE_LIMIT: Final = 100
_RESERVED_NAMES: Final = frozenset(
    {
        "adapter",
        "adapters",
        "agent",
        "deskpilot",
        "gate",
        "policy",
        "test",
        "tests",
        "tool",
        "tools",
    }
)
_REFUSED_RISKS: Final = {
    "dangerous": (
        "a dangerous tool needs a hand-written design: mandatory approval, no standing "
        "permission and a policy review"
    ),
    "forbidden": "forbidden is a verdict of the gate, never a class a tool can declare",
}
_RISKS: Final = ("read", "modify")


class ScaffoldError(Exception):
    """The request is invalid; nothing was written."""


@dataclass(frozen=True)
class ScaffoldResult:
    files: tuple[Path, ...]
    written: bool
    instructions: str


def known_tools() -> frozenset[str]:
    """Tool names registered by the real `build_deps` (the source of truth)."""
    from deskpilot.agent import build_deps
    from deskpilot.settings import Settings

    with tempfile.TemporaryDirectory() as tmp:
        deps = build_deps(
            Settings(),
            "",
            chat_factory=lambda _model_id: None,  # type: ignore[arg-type,return-value]
            trace_path=Path(tmp) / "trace.jsonl",
        )
        deps.trace.close()
        return frozenset(deps.registry.names())


def _repo_root() -> Path:
    root = Path(__file__).resolve().parents[3]
    if not (root / "pyproject.toml").is_file() or not (root / "src/deskpilot/adapters").is_dir():
        raise ScaffoldError("this is not a source checkout: pass --dir with the project folder")
    return root


def _identifier(value: str, what: str) -> None:
    if not _NAME_RE.match(value) or not 2 <= len(value) <= _MAX_IDENT:
        raise ScaffoldError(
            f"bad {what} {value!r}: use 2-{_MAX_IDENT} chars of a-z, 0-9 and single "
            "underscores, starting with a letter"
        )
    if keyword.iskeyword(value) or keyword.issoftkeyword(value):
        raise ScaffoldError(f"bad {what} {value!r}: it is a Python keyword")


def _pascal(value: str) -> str:
    return "".join(part.capitalize() for part in value.split("_"))


def _validate(
    name: str,
    verbs: Sequence[str],
    risk: str,
    modules: frozenset[str],
    tools_lookup: Callable[[], frozenset[str]],
) -> None:
    if risk in _REFUSED_RISKS:
        raise ScaffoldError(
            f"risk {risk!r} cannot be generated: {_REFUSED_RISKS[risk]}. See {SDK_DOC}, "
            "section 'Risk classes'"
        )
    if risk not in _RISKS:
        raise ScaffoldError(f"bad risk {risk!r}: use one of {', '.join(_RISKS)}")
    _identifier(name, "name")
    if name in _RESERVED_NAMES or name in modules:
        raise ScaffoldError(f"the name {name!r} is reserved or already an adapter module")
    if not 1 <= len(verbs) <= MAX_TOOLS or len(set(verbs)) != len(verbs):
        raise ScaffoldError(f"give 1-{MAX_TOOLS} different --tool names")
    for verb in verbs:
        _identifier(verb, "tool name")
    tools = tools_lookup()  # builds the real registry: only after the cheap checks
    if name in {tool.split(".")[0] for tool in tools}:
        raise ScaffoldError(f"the name {name!r} is already used as a tool prefix")


def _adapter_source(name: str, verbs: Sequence[str], risk: str) -> str:
    Name = _pascal(name)
    modify = risk == "modify"
    common = {"name": name, "Name": Name}
    head = t.ADAPTER_HEAD.substitute(
        common,
        risk=risk,
        protocol_methods="".join(t.PROTOCOL_METHOD.substitute(verb=v) for v in verbs),
        mock_methods="".join(t.MOCK_METHOD.substitute(verb=v) for v in verbs),
        real_methods="\n".join(t.REAL_METHOD.substitute(common, verb=v) for v in verbs),
    )
    parts = [head.rstrip()]
    for verb in verbs:
        parts.append(
            t.VERB_BLOCK.substitute(
                common,
                verb=verb,
                Verb=_pascal(verb),
                result_fields=t.MODIFY_FIELDS if modify else t.READ_FIELDS,
                result_call=t.MODIFY_CALL if modify else t.READ_CALL,
                verify_expr="result.changed" if modify else "len(result.items) <= MAX_ITEMS",
                verify_ok="change reported" if modify else "items are bounded",
                verify_bad="nothing changed" if modify else "too many items",
            ).strip()
        )
    calls = "".join(
        t.REGISTER_CALL.substitute(
            common,
            verb=verb,
            Verb=_pascal(verb),
            RISK=risk.upper(),
            action="change something using" if modify else "look up",
            approval_line='                "Needs approval. "\n' if modify else "",
        )
        for verb in verbs
    )
    parts.append(t.REGISTER.substitute(common, register_calls=calls).strip())
    return "\n\n\n".join(parts) + "\n"


def _import(module: str, names: Sequence[str]) -> str:
    line = f"from {module} import {', '.join(names)}"
    if len(line) <= _LINE_LIMIT:
        return line
    return f"from {module} import (\n" + "".join(f"    {n},\n" for n in names) + ")"


def _tools_const(name: str, verbs: Sequence[str]) -> str:
    names = [f'"{name}.{v}"' for v in verbs]
    line = "{" + ", ".join(names) + "}"
    if len(f"TOOLS = {line}") <= _LINE_LIMIT:
        return line
    return "{\n" + "".join(f"    {n},\n" for n in names) + "}"


def _test_source(name: str, verbs: Sequence[str], risk: str) -> str:
    Name = _pascal(name)
    own = f"deskpilot.adapters.{name}"
    imports = {
        "deskpilot.adapters": ["ToolContext", "ToolOutcome", "ToolRegistry"],
        "deskpilot.adapters.conformance": ["check_adapter"],
        own: ["MAX_TEXT_CHARS", f"Mock{Name}Layer", f"register_{name}_tools"],
        "deskpilot.policy": [
            "ActionGate",
            "ApprovalRequest",
            "ApprovalStore",
            "BudgetTracker",
            "PathPolicy",
            "RiskClass",
            "Verdict",
        ],
        "deskpilot.settings": ["Settings"],
    }
    block = "\n".join(_import(module, imports[module]) for module in sorted(imports))
    verb_test = t.VERB_TEST_MODIFY if risk == "modify" else t.VERB_TEST_READ
    return t.TEST_FILE.substitute(
        name=name,
        Name=Name,
        RISK=risk.upper(),
        imports=block,
        tools=_tools_const(name, verbs),
        verb_tests="".join(verb_test.substitute(name=name, verb=v) for v in verbs),
        samples="\n".join(f'        "{name}.{v}": [{{"text": "hello"}}],' for v in verbs),
    )


def _instructions(name: str, risk: str, written: bool) -> str:
    action = "Created" if written else "Dry run, would create"
    return "\n".join(
        [
            f"{action} the files above. The adapter is INACTIVE until you register it.",
            "",
            "Register it in src/deskpilot/agent/deps.py (build_deps):",
            f"  1. add the import:  from deskpilot.adapters.{name} import register_{name}_tools",
            "  2. add the call before `if extra_tools is not None:`:",
            f"       register_{name}_tools(registry)",
            "",
            "Checklist before you register:",
            f"  [ ] risk class: {risk}. Is that the highest risk of every tool? "
            "Anything that deletes, sends or installs is not 'modify' by default.",
            "  [ ] paths: a tool that touches files must declare them in ToolSpec.paths",
            "  [ ] secrets: read keys only from .env, never from tool arguments or results",
            "  [ ] approval text: summary() is built by code from validated arguments",
            "  [ ] tests: replace the mock, implement the real layer, keep the conformance test",
            f"Read {SDK_DOC} for the rules.",
        ]
    )


def _inside(path: Path, root: Path) -> bool:
    return path.resolve().is_relative_to(root.resolve())


def create(
    name: str,
    verbs: Sequence[str] = (),
    risk: str = "read",
    *,
    root: Path | None = None,
    dry_run: bool = False,
    tools_lookup: Callable[[], frozenset[str]] = known_tools,
) -> ScaffoldResult:
    """Generate `adapters/<name>.py` and `tests/test_adapters_<name>.py` below `root`."""
    if root is not None and not root.is_dir():
        raise ScaffoldError(f"--dir is not a folder: {root}")
    base = root if root is not None else _repo_root()
    verb_list = tuple(verbs) or (("status",) if risk == "read" else ("apply",))
    adapters_dir = base / "src" / "deskpilot" / "adapters"
    tests_dir = base / "tests"
    installed = Path(deskpilot.adapters.__file__).parent
    modules = frozenset(
        p.stem for d in (adapters_dir, installed) if d.is_dir() for p in d.glob("*.py")
    )
    _validate(name, verb_list, risk, modules, tools_lookup)
    targets = (adapters_dir / f"{name}.py", tests_dir / f"test_adapters_{name}.py")
    for target in targets:
        if not _inside(target, base):
            raise ScaffoldError(f"refusing to write outside {base}")
        if target.exists():
            raise ScaffoldError(f"{target} already exists; nothing was written")
    sources = (_adapter_source(name, verb_list, risk), _test_source(name, verb_list, risk))
    if not dry_run:
        _write(targets, sources)
    return ScaffoldResult(targets, not dry_run, _instructions(name, risk, not dry_run))


def _write(targets: Sequence[Path], sources: Sequence[str]) -> None:
    done: list[Path] = []
    try:
        for target, source in zip(targets, sources, strict=True):
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("x", encoding="utf-8", newline="\n") as handle:
                done.append(target)
                handle.write(source)
    except OSError as exc:
        for path in done:
            path.unlink(missing_ok=True)
        raise ScaffoldError(f"could not write the files: {exc.strerror or exc}") from exc
