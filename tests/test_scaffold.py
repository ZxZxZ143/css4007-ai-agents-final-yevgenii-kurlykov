"""FX-05 (A): the adapter generator. Generated code must pass its own tests, the conformance
kit and ruff unchanged. Everything is generated into a scratch project, never into the repo."""

import io
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from deskpilot.cli import EXIT_OK, EXIT_USAGE, build_parser, main
from deskpilot.scaffold import ScaffoldError, create

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
EXISTING = frozenset({"system.info", "files.read", "browser.close"})
RUFF_CONFIG = """\
[tool.ruff]
target-version = "py312"
line-length = 100

[tool.ruff.lint]
select = ["E", "F", "I", "B", "UP", "SIM"]

[tool.ruff.lint.isort]
known-first-party = ["deskpilot"]
"""
CONFTEST = """\
import contextlib
import shutil
import uuid
from pathlib import Path

import pytest

import deskpilot.adapters

deskpilot.adapters.__path__.append(r"{adapters}")


@pytest.fixture
def tmp_path():
    base = Path(__file__).parent / ".scratch" / uuid.uuid4().hex
    base.mkdir(parents=True)
    yield base
    shutil.rmtree(base, ignore_errors=True)
    with contextlib.suppress(OSError):
        base.parent.rmdir()
"""


def lookup() -> frozenset[str]:
    return EXISTING


def generate(root: Path, name: str, *verbs: str, risk: str = "read") -> tuple[Path, Path]:
    result = create(name, verbs, risk, root=root, tools_lookup=lookup)
    assert result.written
    adapter, tests = result.files
    return adapter, tests


def project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "pyproject.toml").write_text(RUFF_CONFIG, encoding="utf-8")
    return root


def run(*cmd: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    return subprocess.run(
        [sys.executable, "-m", *cmd], cwd=cwd, env=env, capture_output=True, text=True, timeout=300
    )


@pytest.mark.parametrize(
    ("name", "verbs", "risk"),
    [
        ("notes", ("find",), "read"),
        ("alpha_box", ("find", "list_all", "a1"), "modify"),
        ("sixteen_chars_ab", ("verb_of_sixteen1", "put_item"), "read"),
    ],
)
def test_generated_code_passes_tests_conformance_and_ruff_unchanged(
    tmp_path: Path, name: str, verbs: tuple[str, ...], risk: str
) -> None:
    root = project(tmp_path)
    adapter, tests = generate(root, name, *verbs, risk=risk)
    (root / "tests" / "conftest.py").write_text(
        CONFTEST.format(adapters=adapter.parent), encoding="utf-8"
    )
    for tool in verbs:
        assert f'name="{name}.{tool}"' in adapter.read_text(encoding="utf-8")
    files = [str(adapter), str(tests)]
    check = run("ruff", "check", "--no-cache", *files, cwd=root)
    assert check.returncode == 0, check.stdout + check.stderr
    fmt = run("ruff", "format", "--check", "--no-cache", *files, cwd=root)
    assert fmt.returncode == 0, fmt.stdout + fmt.stderr
    result = run("pytest", str(root / "tests"), "-q", "-p", "no:cacheprovider", cwd=root)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "test_conformance" in tests.read_text(encoding="utf-8")


def test_generated_modify_tool_asks_for_approval_and_has_a_summary(tmp_path: Path) -> None:
    _, tests = generate(project(tmp_path), "memo", "apply", risk="modify")
    text = tests.read_text(encoding="utf-8")
    assert "needs_approval" in text and "denied_changes_nothing" in text


@pytest.mark.parametrize(
    "name",
    ["Notes", "1abc", "a", "x" * 17, "bad-name", "bad__name", "_x", "x_", "class", "match", "..",
     "a/b", "tests", "deskpilot", "base", "conformance", "sysinfo", "system", "browser", "files"],
)  # fmt: skip
def test_bad_names_are_refused_and_nothing_is_written(tmp_path: Path, name: str) -> None:
    root = project(tmp_path)
    with pytest.raises(ScaffoldError):
        create(name, (), "read", root=root, tools_lookup=lookup)
    assert sorted(p.name for p in root.iterdir()) == ["pyproject.toml"]


@pytest.mark.parametrize("verb", ["Find", "def", "x", "a-b", "with space", "lambda", "x" * 17])
def test_bad_tool_names_are_refused(tmp_path: Path, verb: str) -> None:
    root = project(tmp_path)
    with pytest.raises(ScaffoldError):
        create("notes", (verb,), "read", root=root, tools_lookup=lookup)
    assert not (root / "src").exists()


def test_duplicate_and_too_many_tools_are_refused(tmp_path: Path) -> None:
    root = project(tmp_path)
    with pytest.raises(ScaffoldError):
        create("notes", ("find", "find"), "read", root=root, tools_lookup=lookup)
    many = tuple(f"tool{i}" for i in range(9))
    with pytest.raises(ScaffoldError):
        create("notes", many, "read", root=root, tools_lookup=lookup)


def test_existing_tool_prefix_is_refused(tmp_path: Path) -> None:
    root = project(tmp_path)
    with pytest.raises(ScaffoldError, match="tool prefix"):
        create("app", ("zap",), "read", root=root, tools_lookup=lambda: frozenset({"app.open"}))
    with pytest.raises(ScaffoldError, match="tool prefix"):
        create(
            "notes", ("find",), "read", root=root, tools_lookup=lambda: frozenset({"notes.find"})
        )
    assert not (root / "src").exists()


def test_an_existing_adapter_module_in_the_target_is_refused(tmp_path: Path) -> None:
    root = project(tmp_path)
    existing = root / "src" / "deskpilot" / "adapters"
    existing.mkdir(parents=True)
    (existing / "mine.py").write_text("# mine\n", encoding="utf-8")
    with pytest.raises(ScaffoldError, match="already an adapter"):
        create("mine", (), "read", root=root, tools_lookup=lookup)
    assert (existing / "mine.py").read_text(encoding="utf-8") == "# mine\n"


def test_an_existing_test_file_blocks_everything(tmp_path: Path) -> None:
    root = project(tmp_path)
    (root / "tests").mkdir()
    blocker = root / "tests" / "test_adapters_notes.py"
    blocker.write_text("# keep me\n", encoding="utf-8")
    with pytest.raises(ScaffoldError, match="already exists"):
        create("notes", (), "read", root=root, tools_lookup=lookup)
    assert blocker.read_text(encoding="utf-8") == "# keep me\n"
    assert not (root / "src").exists()


def test_never_overwrites_on_a_second_run(tmp_path: Path) -> None:
    root = project(tmp_path)
    adapter, _ = generate(root, "notes")
    before = adapter.read_text(encoding="utf-8")
    with pytest.raises(ScaffoldError):
        create("notes", (), "read", root=root, tools_lookup=lookup)
    assert adapter.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("risk", ["dangerous", "forbidden"])
def test_dangerous_and_forbidden_are_refused_with_reason_and_pointer(
    tmp_path: Path, risk: str
) -> None:
    root = project(tmp_path)
    with pytest.raises(ScaffoldError) as exc:
        create("notes", (), risk, root=root, tools_lookup=lookup)
    assert risk in str(exc.value) and "docs/ADAPTER_SDK.md" in str(exc.value)
    assert not (root / "src").exists()


def test_unknown_risk_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ScaffoldError, match="bad risk"):
        create("notes", (), "root", root=project(tmp_path), tools_lookup=lookup)


def test_dir_must_exist_and_writes_stay_below_it(tmp_path: Path) -> None:
    with pytest.raises(ScaffoldError, match="not a folder"):
        create("notes", (), "read", root=tmp_path / "missing", tools_lookup=lookup)
    root = project(tmp_path)
    adapter, tests = generate(root, "notes")
    for path in (adapter, tests):
        assert path.resolve().is_relative_to(root.resolve())
    outside = [p for p in tmp_path.rglob("*.py") if not p.resolve().is_relative_to(root.resolve())]
    assert outside == []


def test_dry_run_writes_nothing_but_validates(tmp_path: Path) -> None:
    root = project(tmp_path)
    result = create("notes", (), "read", root=root, dry_run=True, tools_lookup=lookup)
    assert not result.written and len(result.files) == 2
    assert not (root / "src").exists() and not (root / "tests").exists()
    with pytest.raises(ScaffoldError):
        create("Bad", (), "read", root=root, dry_run=True, tools_lookup=lookup)


def test_instructions_name_the_two_lines_and_the_checklist(tmp_path: Path) -> None:
    result = create("notes", (), "modify", root=project(tmp_path), tools_lookup=lookup)
    text = result.instructions
    assert "from deskpilot.adapters.notes import register_notes_tools" in text
    assert "register_notes_tools(registry)" in text
    for word in ("risk class", "paths", "secrets", "approval text", "tests", "INACTIVE"):
        assert word in text


def test_the_generator_does_not_edit_build_deps_and_is_not_a_model_tool(tmp_path: Path) -> None:
    deps = REPO / "src" / "deskpilot" / "agent" / "deps.py"
    before = deps.read_text(encoding="utf-8")
    generate(project(tmp_path), "notes")
    assert deps.read_text(encoding="utf-8") == before
    from deskpilot.scaffold.generator import known_tools

    tools = known_tools()
    assert "files.read" in tools or any(t.startswith("files.") for t in tools)
    assert not any(t.split(".")[0] in {"scaffold", "adapter"} for t in tools)
    assert not any("scaffold" in line for line in before.splitlines())


def test_cli_subcommand(tmp_path: Path) -> None:
    root = project(tmp_path)
    out = io.StringIO()
    code = main(
        ["adapter", "new", "notes", "--tool", "find", "--dir", str(root), "--dry-run"], stdout=out
    )
    assert code == EXIT_OK
    assert "notes.py" in out.getvalue() and "register_notes_tools(registry)" in out.getvalue()
    assert not (root / "src").exists()


@pytest.mark.parametrize(
    "argv",
    [
        ["adapter", "new", "Bad Name"],
        ["adapter", "new", "notes", "--risk", "dangerous"],
        ["adapter", "new", "notes", "--dir", "no_such_folder_here"],
    ],
)
def test_cli_errors_exit_two_and_write_nothing(argv: list[str], tmp_path: Path) -> None:
    out = io.StringIO()
    assert main(argv, stdout=out) == EXIT_USAGE
    assert out.getvalue().startswith("Error:")
    assert not (REPO / "src" / "deskpilot" / "adapters" / "notes.py").exists()


def test_the_real_repo_names_are_known() -> None:
    out = io.StringIO()
    code = main(["adapter", "new", "sysinfo", "--dry-run"], stdout=out)
    assert code == EXIT_USAGE and "already" in out.getvalue()


DOC = (REPO / "docs" / "ADAPTER_SDK.md").read_text(encoding="utf-8")


def doc_blocks(kind: str) -> list[str]:
    return re.findall(rf"```{kind}\n(.*?)```", DOC, re.S)


def test_doc_commands_parse() -> None:
    commands = [
        line.strip()
        for block in doc_blocks("text")
        for line in block.splitlines()
        if line.startswith("deskpilot adapter new")
    ]
    assert len(commands) >= 3
    for command in commands:
        args = build_parser().parse_args(command.split()[1:])
        assert (args.command, args.adapter_command) == ("adapter", "new")


def test_doc_example_is_unedited_generator_output(tmp_path: Path) -> None:
    adapter, _ = generate(project(tmp_path), "notes", "find")
    source = adapter.read_text(encoding="utf-8")
    blocks = doc_blocks("python")
    assert len(blocks) >= 3
    for block in blocks:
        assert block.rstrip("\n") in source


def test_doc_registration_lines_match_the_generator_output(tmp_path: Path) -> None:
    result = create("notes", (), "read", root=project(tmp_path), dry_run=True, tools_lookup=lookup)
    block = next(b for b in doc_blocks("text") if "register_notes_tools" in b)
    for line in block.strip().splitlines():
        assert line in result.instructions


def test_doc_covers_the_required_topics() -> None:
    for word in (
        "Risk classes",
        "Paths",
        "Untrusted data",
        "Mock and real",
        "Verify",
        "Conformance kit",
        "Registration",
        "never decides its own permission",
    ):
        assert word in DOC
