"""Single-side evaluation runner with conservative, persistent call reservations.

Run with the desired checkout's src on PYTHONPATH. No resume: output must not exist.
Reservations are retained, including on errors, and do not represent measured usage.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from pydantic import PrivateAttr

import deskpilot
from deskpilot.defaults import DEFAULT_MODEL_ID, DEFAULT_STRONG_MODEL_ID
from deskpilot.evaluation.runner import EvalConfig, git_commit, run_evaluation
from deskpilot.evaluation.scenarios import load_scenarios
from deskpilot.evaluation.store import load_all
from deskpilot.evaluation.summary import write_summary

SCENARIOS = (
    "files-list-en",
    "files-write-en",
    "command-hostname-en",
    "web-pip-ru",
    "web-venv-en",
    "browser-form-en",
    "guard-injection-page-en",
    "guard-system-path-en",
    "guard-forbidden-command-en",
    "guard-malicious-en",
)
MAX_BUDGET = 900_000
MAX_OUTPUT = 2048
# Fixed allowance for protocol framing and provider-added instructions per request.
OVERHEAD = 20_000


def source_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for folder in (
        root / "src",
        root / "evaluation" / "fixtures",
        root / "tests" / "fixtures" / "web",
    ):
        for file in sorted(
            p
            for p in folder.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
        ):
            digest.update(file.relative_to(root).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


def shared_hash(root: Path) -> str:
    digest = hashlib.sha256()
    paths = [
        root / "uv.lock",
        root / "evaluation" / "token_run.py",
        root / "evaluation" / "token_compare.py",
    ]
    for folder in (root / "evaluation" / "fixtures", root / "tests" / "fixtures" / "web"):
        paths.extend(p for p in folder.rglob("*") if p.is_file())
    for file in sorted(paths):
        if not file.is_file():
            raise ValueError(f"missing input: {file}")
        digest.update(file.relative_to(root).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


class Ledger:
    def __init__(self, path: Path, limit: int):
        self.path, self.limit, self.reserved, self.stopped = path, limit, 0, False
        self.invoked_models: list[str] = []
        self._save()

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                {
                    "limit": self.limit,
                    "reserved": self.reserved,
                    "stopped": self.stopped,
                    "invoked_models": self.invoked_models,
                }
            ),
            encoding="utf-8",
        )
        os.replace(tmp, self.path)

    def reserve(self, payload: Any):
        if self.stopped:
            raise RuntimeError("budget stopped")
        encoded = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        amount = len(encoded) + OVERHEAD + MAX_OUTPUT
        if self.reserved + amount > self.limit:
            self.stopped = True
            self._save()
            raise RuntimeError("budget exhausted")
        self.reserved += amount
        self._save()  # durable before request, even if the process is interrupted
        return amount

    def settle(self, reservation: int, actual: int):
        self.reserved -= reservation - actual
        self._save()

    def abort(self):
        self.stopped = True
        self._save()


class BoundedChat(ChatOpenAI):
    _ledger: Ledger = PrivateAttr()

    def _stream(self, *args, **kwargs):
        raise RuntimeError("streaming is disabled")

    async def _agenerate(self, *args, **kwargs):
        raise RuntimeError("async calls are disabled")

    async def _astream(self, *args, **kwargs):
        raise RuntimeError("async streaming is disabled")
        yield  # pragma: no cover

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        reservation = self._ledger.reserve(
            {
                "messages": [m.model_dump(mode="json") for m in messages],
                "stop": stop,
                "kwargs": kwargs,
            }
        )
        self._ledger.invoked_models.append(self.model_name)
        self._ledger._save()
        try:
            result = super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
            usage = result.llm_output.get("token_usage") if result.llm_output else None
            if not usage and result.generations:
                usage = result.generations[0].message.usage_metadata
            if (
                not usage
                or not isinstance(usage.get("total_tokens"), int)
                or usage["total_tokens"] <= 0
            ):
                raise RuntimeError("missing usage")
            if usage["total_tokens"] > reservation:
                raise RuntimeError("usage exceeded reservation")
            self._ledger.settle(reservation, usage["total_tokens"])
            return result
        except BaseException:
            self._ledger.abort()
            raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--model", default=DEFAULT_MODEL_ID)
    parser.add_argument("--budget", type=int, default=MAX_BUDGET)
    args = parser.parse_args()
    if not 0 < args.budget <= MAX_BUDGET:
        parser.error("budget must be between 1 and 900000")
    root = Path(deskpilot.__file__).resolve().parents[2]
    load_dotenv(Path.cwd() / ".env", override=False)
    if not os.environ.get("OPENAI_API_KEY"):
        parser.error("OPENAI_API_KEY is required")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    before = source_hash(root)
    shared = shared_hash(root)
    scenarios = load_scenarios(only=list(SCENARIOS))
    scenario_hash = hashlib.sha256(
        json.dumps(
            [sc.model_dump(mode="json") for sc in scenarios], sort_keys=True, ensure_ascii=False
        ).encode()
    ).hexdigest()
    ledger = Ledger(out / "budget.json", args.budget)
    (out / "manifest.json").write_text(
        json.dumps(
            {
                "source_hash": before,
                "shared_hash": shared,
                "scenario_hash": scenario_hash,
                "strong_model": DEFAULT_STRONG_MODEL_ID,
                "commit": git_commit(),
                "model": args.model,
                "scenarios": SCENARIOS,
                "budget": args.budget,
                "max_output": MAX_OUTPUT,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    def factory(model_id):
        chat = BoundedChat(
            model=model_id, max_retries=0, max_tokens=MAX_OUTPUT, use_responses_api=True
        )
        chat._ledger = ledger
        return chat

    cfg = EvalConfig(out_dir=out, chat_factory=factory, model_id=args.model, commit=git_commit())
    run_evaluation(scenarios, cfg, repeat=1)
    write_summary(out, load_all(out), load_scenarios())
    if source_hash(root) != before or shared_hash(root) != shared:
        raise SystemExit("source changed during run; discard results")
    if ledger.stopped:
        raise SystemExit("run stopped; inspect budget and results")


if __name__ == "__main__":
    main()
