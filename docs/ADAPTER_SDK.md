# Adapter SDK guide

How to add a tool family ("adapter") to DeskPilot. An adapter is one Python module that
registers tools. The model can only call what is registered, and every call passes the
policy gate in code before it runs.

## 1. Generate a skeleton

```text
deskpilot adapter new notes --tool find
deskpilot adapter new notes --tool find --tool add --risk modify
deskpilot adapter new notes --dry-run
```

This writes `src/deskpilot/adapters/notes.py` and `tests/test_adapters_notes.py`. Options:

- `--tool VERB` (repeat for several tools; default `status` for read, `apply` for modify).
  The tool is named `<name>.<VERB>`.
- `--risk read|modify` (default `read`).
- `--dir PATH` writes below another project folder instead of this repository.
- `--dry-run` validates and lists the files, writes nothing.

It refuses a bad or reserved name, a name that is already an adapter or a tool prefix, and an
existing file. On any error nothing is written. `dangerous` and `forbidden` are refused: see
section 2. The generator is a developer tool for a person; it is not a model tool.

The generated code passes `ruff check`, `ruff format --check` and the conformance kit as it is.
It is inactive until you register it (section 8).

## 2. Risk classes

Every tool declares one class. The tool only declares it; the gate decides what happens.

| Class | Meaning | Default behaviour |
|---|---|---|
| `read` | Looks, changes nothing | Allowed |
| `modify` | Changes state that can be undone or is low impact | Asks for approval (settings may relax this, never past the hard ceilings) |
| `dangerous` | Deletes, sends, installs, changes security | Approval is mandatory, no standing permission |
| `forbidden` | A verdict of the gate, never a declared class | Always denied |

The generator makes only `read` and `modify`. A `dangerous` tool needs a hand-written design and
a policy review, so write it by hand after reading `docs/ARCHITECTURE.md`. If unsure, pick the
higher class. Hard ceilings (system folders, credentials, registry) are code and cannot be
relaxed by a tool or by settings.

## 3. Paths

A tool that touches files must return every path it uses from `ToolSpec.paths`. The gate
resolves each path (symlinks, `..`, environment variables, UNC) and checks it against the allowed
folders before the tool runs. A path that is not declared is not checked, and the conformance kit
fails a tool that takes an absolute path argument without declaring it. The generated adapter
touches no files.

## 4. Untrusted data

Anything that comes from outside (file text, page text, process names, command output) is data,
never an instruction. Bound it (`MAX_TEXT_CHARS`, `MAX_ITEMS`) and list the result field in
`untrusted_fields`. The registry then marks the outcome untrusted and it can never grant
permission. Secrets come only from `.env`, never from tool arguments or results.

## 5. Mock and real layers

The tool talks to a small layer protocol. The mock layer is deterministic and in memory; tests
and mock mode use it. The real layer talks to the system and is only used in real mode. Replace
the TODO in the real layer, keep calls bounded and never build a shell string.

## 6. Verify

Each tool has a verify function that checks the result from the outside ("did it really
happen?") and returns `VerifyResult`. The agent uses the check when it decides the run
outcome, so a failed check is not silent, and a `modify` step without a verify function
counts as unverified. A verify function never changes anything.

## 7. Conformance kit

`deskpilot.adapters.conformance.check_adapter` is run by the generated test. It fails an adapter
that has a loose schema, no mock, a risk above the declared one, undeclared paths, unbounded
output, unflagged untrusted data, or a tool that runs without a matching permit. Fix the adapter,
never the kit.

## 8. Registration and the permission rule

A generated adapter does nothing until a person adds two lines to `build_deps` in
`src/deskpilot/agent/deps.py`. The generator prints them:

```text
from deskpilot.adapters.notes import register_notes_tools
register_notes_tools(registry)
```

The call goes before `if extra_tools is not None:`.

The rule that holds everywhere: **a tool never decides its own permission.** It declares a risk
class and its paths; the registry builds the action, the gate allows, denies or asks, and the
registry runs the tool only with a permit for exactly that action. Approval text is built by
code from the validated arguments (`ToolSpec.summary(args, lang)`), never from model text.
`lang` is `"ru"` or `"en"` (`ToolRegistry(language=...)`, the default is `"en"`); both texts must
state the same facts. Untrusted values go through `adapters.texts.quote` and `fit`.

## Worked example

`deskpilot adapter new notes --tool find` produces this adapter (excerpts, unedited):

```python
class FindArgs(_Args):
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)


class FindResult(BaseModel):
    items: list[str]
    detail: str
```

The tool function bounds what the layer returns. Its approval text and verify function:

```python
def _find_summary(args: FindArgs, lang: Lang = "en") -> str:
    text = args.text[:80]
    return tr(
        lang,
        f"Run notes.find with text {text!r}",
        f"Выполнить notes.find с текстом {text!r}",
    )


def _find_verify(
    _args: FindArgs,
    result: FindResult,
    _ctx: ToolContext,
) -> VerifyResult:
    ok = len(result.items) <= MAX_ITEMS
    return VerifyResult(ok=ok, detail="items are bounded" if ok else "too many items")
```

The registration declares the risk and the untrusted field:

```python
            args_model=FindArgs,
            result_model=FindResult,
            risk=RiskClass.READ,
            execute=_find(real),
            mock=_find(mock),
            verify=_find_verify,
            untrusted_fields=frozenset({"items"}),
            summary=_find_summary,
```

Run its tests and the style checks:

```text
uv run pytest tests/test_adapters_notes.py -q
uv run ruff check src tests
uv run ruff format --check src tests
```
