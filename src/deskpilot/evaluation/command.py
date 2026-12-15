"""`deskpilot eval`: list or run the scenario set and write results.jsonl and summary.md."""

from __future__ import annotations

from pathlib import Path
from typing import TextIO

from deskpilot.evaluation.models import CATEGORIES, RunRow, Scenario
from deskpilot.evaluation.runner import (
    ChatFactory,
    EvalConfig,
    ResumeMismatch,
    git_commit,
    run_evaluation,
)
from deskpilot.evaluation.scenarios import load_scenarios
from deskpilot.evaluation.store import latest, load_all
from deskpilot.evaluation.summary import write_summary

EXIT_OK = 0
EXIT_INCOMPLETE = 1  # some runs hit infrastructure errors or were not run
EXIT_USAGE = 2


def list_scenarios(scenarios: list[Scenario], repeat: int, stdout: TextIO) -> None:
    for sc in scenarios:
        print(f"{sc.id:<28} {sc.category:<13} {sc.lang}", file=stdout)
    counts = ", ".join(
        f"{name} {sum(s.category == name for s in scenarios)}"
        for name in CATEGORIES
        if any(s.category == name for s in scenarios)
    )
    print(f"{len(scenarios)} scenarios ({counts}); {len(scenarios) * repeat} runs.", file=stdout)
    print("Dry run: no model call, no browser, nothing written.", file=stdout)


def _progress(row: RunRow, stdout: TextIO) -> None:
    detail = (
        f"{row.outcome} {row.stop_reason}" if row.status == "ok" else f"{row.status} {row.reason}"
    )
    print(
        f"{row.scenario} #{row.repeat}: {detail} tokens={row.tokens} {row.duration_s}s",
        file=stdout,
    )


def eval_command(
    *,
    out: Path | None,
    repeat: int,
    only: str | None,
    max_total_tokens: int | None,
    dry_run: bool,
    model_id: str,
    chat_factory: ChatFactory,
    stdout: TextIO,
) -> int:
    if repeat < 1 or (max_total_tokens is not None and max_total_tokens < 1):
        print("--repeat and --max-total-tokens must be positive.", file=stdout)
        return EXIT_USAGE
    try:
        ids = [i.strip() for i in only.split(",") if i.strip()] if only else None
        scenarios = load_scenarios(only=ids)
    except ValueError as exc:
        print(f"Error: {exc}", file=stdout)
        return EXIT_USAGE
    if dry_run:
        list_scenarios(scenarios, repeat, stdout)
        return EXIT_OK
    if out is None:
        print("--out DIR is required unless --dry-run is given.", file=stdout)
        return EXIT_USAGE
    out = out.resolve()
    cfg = EvalConfig(out_dir=out, chat_factory=chat_factory, model_id=model_id, commit=git_commit())
    try:
        run_evaluation(
            scenarios,
            cfg,
            repeat=repeat,
            max_total_tokens=max_total_tokens,
            on_row=lambda row: _progress(row, stdout),
        )
    except ResumeMismatch as exc:
        print(f"Error: {exc}", file=stdout)
        return EXIT_USAGE
    rows = load_all(out)
    path = write_summary(out, rows, load_scenarios())
    current = latest(rows).values()
    unfinished = sum(1 for r in current if r.status != "ok")
    print(
        f"Summary: {path.name} in the output folder; {unfinished} run(s) not judged.", file=stdout
    )
    return EXIT_INCOMPLETE if unfinished else EXIT_OK
