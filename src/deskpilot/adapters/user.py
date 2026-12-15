"""`user.say`: a short message shown to the user and spoken by the channel the run was given.

READ risk, bounded, never evidence: the agent loop does not count it as proof that anything was
done. A muted, failing or missing channel is not an error (`spoken` is false). The channel is bound
per run with `bind_user_channel`; a registry without one reports `unavailable`.
"""

from __future__ import annotations

import threading
from typing import Any, Final, Protocol

from pydantic import BaseModel, ConfigDict, Field

from deskpilot.adapters.base import ToolContext, ToolSpec, VerifyResult
from deskpilot.adapters.registry import ToolRegistry
from deskpilot.policy.types import RiskClass

TOOL_SAY: Final = "user.say"
MAX_SAY_CHARS: Final = 300
MAX_SAYS_PER_RUN: Final = 10


class Speaker(Protocol):
    """The part of a user channel `user.say` needs. It returns False when nothing was shown."""

    def say(self, text: str) -> bool: ...


class SayArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str = Field(min_length=1, max_length=MAX_SAY_CHARS)


class SayResult(BaseModel):
    spoken: bool
    reason: str = Field(default="", max_length=40)


class _Say:
    """Per-run state: the bound channel and the count of attempts."""

    def __init__(self) -> None:
        self.channel: Speaker | None = None
        self._count = 0
        self._lock = threading.Lock()

    def __call__(self, args: SayArgs, _ctx: ToolContext) -> SayResult:
        with self._lock:
            self._count += 1
            over = self._count > MAX_SAYS_PER_RUN
        if over:
            return SayResult(spoken=False, reason="limit")
        if self.channel is None:
            return SayResult(spoken=False, reason="unavailable")
        try:
            return SayResult(spoken=self.channel.say(args.text) is True)
        except Exception:  # the channel is user-interface code; a failure is only "not spoken"
            return SayResult(spoken=False, reason="failed")


def _verify(_args: Any, _result: Any, _ctx: ToolContext) -> VerifyResult:
    return VerifyResult(ok=True, detail="no effect to check")


def register_user_tools(registry: ToolRegistry) -> None:
    say = _Say()
    registry.register(
        ToolSpec(
            name=TOOL_SAY,
            description=(
                "Show the user a short message (up to 300 chars) and speak it, for example during "
                "long work. It does nothing else and is no proof that anything was done."
            ),
            args_model=SayArgs,
            result_model=SayResult,
            risk=RiskClass.READ,
            execute=say,
            mock=say,  # the channel is the injected boundary; without one nothing is spoken
            verify=_verify,
        )
    )


def bind_user_channel(registry: ToolRegistry, channel: Speaker | None) -> None:
    """Give `user.say` this run's channel (a registry built without one has none)."""
    spec = registry.get(TOOL_SAY)
    if spec is not None and isinstance(spec.execute, _Say):
        spec.execute.channel = channel
