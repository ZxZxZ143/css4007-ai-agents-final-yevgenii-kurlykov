"""Model tiers: rule-based start, model-requested and automatic escalation (ARCHITECTURE 13)."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from enum import StrEnum
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict

from deskpilot.model import ModelClient, TokenUsage
from deskpilot.policy.budgets import BudgetTracker
from deskpilot.settings import Settings
from deskpilot.trace import EventKind, TraceRecorder

ESCALATION_TOOL_NAME: Final = "request_stronger_model"
REASON_MAX_CHARS: Final = 200
FAILURES_BEFORE_ESCALATION: Final = 2

EscalationSource = Literal["model", "auto", "rule", "plan"]
DIFFICULTIES: Final = ("simple", "hard")
ROUTINE_STAGE_TOOLS: Final = frozenset(
    {
        "files.create_file",
        "files.create_folder",
        "files.move",
        "files.copy",
        "browser.navigate",
        "browser.tabs",
        "browser.new_tab",
        "web.search",
    }
)


class Tier(StrEnum):
    FAST = "fast"
    STRONG = "strong"


class TierChoice(BaseModel):
    model_config = ConfigDict(frozen=True)

    tier: Tier
    reason: str


# The code noun must be the direct object of a write/create/fix verb and must not be a
# file name (`function.txt`) or the modifier of a folder/file/letter.
_NOT_A_FILE = r"(?!\s+(?:папк|файл|письм|folder|file|director)|\.\w)"
_CODE_SIGNALS: Final = (
    ("code_fence", re.compile(r"```")),
    (
        "write_code_ru",
        re.compile(
            r"\b(?:напиши|написать|создай|создать|составь)\s+"
            r"(?:(?:мне|новый|новую|простой|простую|небольшой|небольшую|короткий|короткую)\s+)*"
            r"(?:код|скрипт\w*|функци\w+|программ\w+|класс\w*|регулярк\w+"
            r"|регулярное\s+выражение|regex)" + _NOT_A_FILE
        ),
    ),
    (
        "write_code_en",
        re.compile(
            r"\b(?:write|create|generate)\s+(?:(?:a|an|the|me|some)\s+)?"
            r"(?:(?:new|simple|small|short|python|powershell)\s+)?"
            r"(?:script|function|program|code|class|regex)\b" + _NOT_A_FILE
        ),
    ),
    (
        "fix_code_ru",
        re.compile(r"\b(?:отладь|исправь)\s+(?:\S+\s+){0,2}(?:код|баг\w*)" + _NOT_A_FILE),
    ),
    (
        "fix_code_en",
        re.compile(
            r"\b(?:fix|debug)\s+(?:(?:the|this|my|a)\s+)?"
            r"(?:bug|code|script|function|program|error|stack trace)\b" + _NOT_A_FILE
        ),
    ),
    (
        "refactor_en",
        re.compile(
            r"\brefactor\s+(?:(?:the|this|my)\s+)?(?:code|module|function|class|script|program)\b"
        ),
    ),
    ("unit_test_en", re.compile(r"\b(?:add|write|create)\s+(?:(?:a|some)\s+)?unit tests?\b")),
    (
        "source_file",
        re.compile(r"\b(?:write|create|напиши|создай)\s+(?:\S+\s+)?\S+\.(?:py|js|ts|cs|cpp|ps1)\b"),
    ),
)


def initial_tier(goal: str) -> TierChoice:
    """Conservative rule: strong only on clear code signals, everything else fast."""
    text = goal.casefold().replace("ё", "е")
    for name, pattern in _CODE_SIGNALS:
        if pattern.search(text):
            return TierChoice(tier=Tier.STRONG, reason=name)
    return TierChoice(tier=Tier.FAST, reason="default")


DETERMINISTIC_ERROR_KINDS: Final = frozenset(
    {"not_found", "unsupported", "invalid_args", "permission", "denied", "approval_denied"}
)


def escalation_tool() -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": ESCALATION_TOOL_NAME,
            "description": (
                "Ask for a stronger model when the task is too hard for you. "
                "Has no side effects; usable once per run."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "reason": {
                        "type": "string",
                        "maxLength": REASON_MAX_CHARS,
                        "description": "Why a stronger model is needed.",
                    }
                },
                "required": ["reason"],
                "additionalProperties": False,
            },
        },
    }


class TierController:
    """Per-run tier state with a temporary fast tier for routine stages."""

    def __init__(
        self,
        settings: Settings,
        budgets: BudgetTracker,
        *,
        trace: TraceRecorder | None = None,
        start: TierChoice | None = None,
    ) -> None:
        self._settings = settings
        self._budgets = budgets
        self._trace = trace
        self._tier = start.tier if start is not None else Tier.FAST
        self._escalated = False
        self._failures = 0
        self._no_strong = False
        self._strong_calls = 0
        self._stage_fast = False
        self._stage_locked = False
        self._source: EscalationSource | None = None
        if self._tier is Tier.STRONG and start is not None:
            self._source = "rule"
            self._emit({"tier": "strong", "source": "rule", "reason": start.reason})

    @property
    def tier(self) -> Tier:
        return self._tier

    @property
    def model_id(self) -> str:
        if self._tier is Tier.STRONG:
            return self._settings.strong_model_id
        return self._settings.model_id

    @property
    def escalated(self) -> bool:
        return self._escalated

    @property
    def source(self) -> EscalationSource | None:
        """Why the strong model was chosen (rule, plan, model, auto); None if it never was."""
        return self._source

    def _emit(self, payload: dict[str, Any]) -> None:
        if self._trace is not None:
            self._trace.emit(EventKind.MODEL_ESCALATED, payload)

    def request_escalation(
        self, reason: str, source: EscalationSource, difficulty: str | None = None
    ) -> bool:
        if self._stage_fast and source == "model" and not self._no_strong:
            self._stage_fast = False
            self._tier = Tier.STRONG
            self._source = source
            self._emit({"tier": "strong", "source": source, "reason": reason[:REASON_MAX_CHARS]})
            return True
        if self._escalated or self._no_strong or self._tier is Tier.STRONG:
            return False
        self._tier = Tier.STRONG
        self._escalated = True
        self._source = source
        payload = {"tier": "strong", "source": source, "reason": reason[:REASON_MAX_CHARS]}
        self._emit({**payload, "difficulty": difficulty} if difficulty else payload)
        return True

    def rate_plan(self, difficulty: str | None, reason: str) -> None:
        """The fast model's rating of the goal. Only model choice; a bad rating is ignored."""
        if difficulty not in DIFFICULTIES:
            return
        reason = reason[:REASON_MAX_CHARS]
        if difficulty == "hard" and self.request_escalation(reason, "plan", difficulty):
            return
        self._emit(
            {
                "tier": self._tier.value,
                "source": "plan",
                "difficulty": difficulty,
                "reason": reason,
                "escalated": False,
            }
        )

    def strong_unavailable(self) -> bool:
        """The strong model failed on its very first call: go back to fast, once."""
        if self._tier is not Tier.STRONG or self._strong_calls:
            return False
        self._tier = Tier.FAST
        self._no_strong = True
        self._emit({"tier": "fast", "fallback": True, "reason": "strong model unavailable"})
        return True

    def record_assessment(self, success: bool, error_kind: str | None = None) -> None:
        """Count failed assessments; deterministic errors are skipped."""
        if self._tier is not Tier.FAST:
            return
        if not success and error_kind in DETERMINISTIC_ERROR_KINDS:
            return
        self._failures = 0 if success else self._failures + 1
        if self._failures >= FAILURES_BEFORE_ESCALATION:
            self.request_escalation("two consecutive failed assessments", "auto")

    def assess_stage(self, tool: str, success: bool, verified: bool) -> None:
        """Switch only plan-escalated runs after verified, routine file operations."""
        if self._no_strong or self._source != "plan":
            return
        routine = tool in ROUTINE_STAGE_TOOLS
        if success and verified and routine and not self._stage_locked:
            if self._tier is Tier.STRONG:
                self._tier = Tier.FAST
                self._stage_fast = True
                self._emit({"tier": "fast", "source": "stage", "reason": "routine action"})
        elif not (success and verified and routine):
            self._stage_locked = self._stage_locked or not success
            if not self._stage_fast:
                return
            self._tier = Tier.STRONG
            self._stage_fast = False
            self._emit({"tier": "strong", "source": "stage", "reason": "reasoning or recovery"})

    def restore_for_decision(self, tool: str | None) -> bool:
        """Reconsider a non-routine fast proposal on strong, at most once per stage.

        A failed stage locks demotion for the rest of the run. If strong budget is
        exhausted, retain the existing fast fallback and do not re-ask.
        """
        synthesis = {"finish", "files.write", "files.append", "app.type_text"}
        if not self._stage_fast or (tool is not None and tool not in synthesis):
            return False
        if not self._budgets.check_model_call(strong=True).ok:
            self._stage_fast = False
            self._no_strong = True
            self._emit({"tier": "fast", "fallback": True, "reason": "strong budget exhausted"})
            return False
        self._stage_fast = False
        self._tier = Tier.STRONG
        self._emit({"tier": "strong", "source": "stage", "reason": "reconsider decision"})
        return True

    def select_for_call(self) -> Tier:
        if self._tier is Tier.STRONG and not self._budgets.check_model_call(strong=True).ok:
            self._tier = Tier.FAST
            self._stage_fast = False
            if not self._no_strong:
                self._no_strong = True
                self._emit({"tier": "fast", "fallback": True, "reason": "strong budget exhausted"})
        return self._tier

    def charge(self, usage: TokenUsage | None = None) -> None:
        if self._tier is Tier.STRONG:
            self._strong_calls += 1
        self._budgets.charge_model_call(usage, strong=self._tier is Tier.STRONG)

    def model_tools(self, base_tools: Sequence[Any]) -> list[Any]:
        tools = list(base_tools)
        if (
            self._tier is Tier.FAST
            and (not self._escalated or self._stage_fast)
            and not self._no_strong
        ):
            tools.append(escalation_tool())
        return tools


class ModelPool:
    """One cached client per model id."""

    def __init__(self, factory: Callable[[str], ModelClient]) -> None:
        self._factory = factory
        self._clients: dict[str, ModelClient] = {}

    def get(self, model_id: str) -> ModelClient:
        if model_id not in self._clients:
            self._clients[model_id] = self._factory(model_id)
        return self._clients[model_id]
