"""The LangGraph agent loop.

route -> (fast_path | cache_lookup -> replay | plan) -> act -> gate -> (approval) -> execute ->
observe -> assess -> act ... -> verify -> report. Edges are driven by `state["next_node"]`, which
each node sets from what it observed. Every tool execution, whether it comes from the fast path,
the recipe cache or the model, goes through gate.evaluate, an optional approval interrupt,
gate.authorize and registry.dispatch with the returned Permit.

Per-action objects that must not be checkpointed (ActionRequest, ToolOutcome) live in `_Scratch`.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt
from pydantic import ValidationError

from deskpilot.adapters import ToolError, ToolOutcome
from deskpilot.adapters.base import ToolErrorInfo
from deskpilot.adapters.browser import bind_mode
from deskpilot.adapters.browser_actions import note_outcome
from deskpilot.adapters.launcher import bind_mode as bind_launch_mode
from deskpilot.adapters.launcher import take_launch_timings
from deskpilot.adapters.user import TOOL_SAY
from deskpilot.agent import recovery
from deskpilot.agent.deps import RunDeps
from deskpilot.agent.dialog import (
    MAX_ANSWER_CHARS,
    MAX_QUESTIONS_PER_RUN,
    PREFILTER_REFUSED,
    UserAnswer,
    asks_for_secret,
    record_prefilter,
    same_question,
    trace_dialog,
    typed_urls,
)
from deskpilot.agent.memory import compact_observations, compacted_ids, recall_observation
from deskpilot.agent.observe import (
    observation_id,
    picture_header,
    picture_note,
    picture_shot_id,
    render_denial,
    render_observation,
)
from deskpilot.agent.prompts import (
    REMINDER,
    TOOL_ASK_USER,
    TOOL_FINISH,
    TOOL_REQUEST_TOOLS,
    TOOL_SUBMIT_PLAN,
    TOOL_UPDATE_PLAN,
    AskArgs,
    FinishArgs,
    PlanArgs,
    act_control_tools,
    ask_tool,
    plan_tool,
    system_prompt,
)
from deskpilot.agent.session import has_back_reference
from deskpilot.agent.state import (
    AgentState,
    DialogPair,
    PlanItem,
    RunStop,
    Source,
    StepRecord,
    plan_of,
    steps_of,
)
from deskpilot.agent.verify import decide_outcome, default_summary, evidence_steps, step_verified
from deskpilot.cache import CandidateStep, Recipe, context_fingerprint
from deskpilot.model import ModelBadRequestError, ModelError, ModelResponse, ToolCallRequest
from deskpilot.policy import (
    ActionRequest,
    BudgetExhausted,
    Decision,
    PolicyDenied,
    ProvenanceFlag,
    ReasonCode,
    RiskClass,
    Verdict,
)
from deskpilot.prefilter import evaluate as prefilter_evaluate
from deskpilot.redaction import redact
from deskpilot.router import TOOL_BROWSER_CLOSE, RouteKind
from deskpilot.router import route as route_goal
from deskpilot.tiers import ESCALATION_TOOL_NAME, Tier
from deskpilot.trace import EventKind, Outcome

STOPPED_BY_USER: Final = "stopped_by_user"
DIALOG_TOOLS: Final = frozenset({TOOL_SAY})  # never cached, never evidence
_ANSWER_REFUSED: Final = {
    "ru": "Ответ отклонён фильтром безопасности. Выполнение остановлено.",
    "en": "The answer was refused by the safety pre-filter. The run was stopped.",
}
_NO_ANSWER: Final = {
    "timeout": "The user did not answer in time. Go on with what you know or finish honestly.",
    "unavailable": "unavailable: the user cannot be asked now. Go on or finish honestly.",
}
MAX_USER_DENIALS: Final = 2
MAX_CONSECUTIVE_DENIALS: Final = 3
_NODES: Final = (
    "route",
    "fast_path",
    "cache_lookup",
    "replay",
    "plan",
    "act",
    "gate",
    "approval_request",
    "approval_wait",
    "ask_wait",
    "execute",
    "observe",
    "assess",
)

Update = dict[str, Any]

SUPERSEDED: Final = "superseded by a newer listing"
# A listing's refs and indexes die with a newer listing of its own kind or with a navigation.
_LISTINGS: Final = frozenset({"browser.elements", "browser.links", "desktop.elements"})
TOOL_LOOK: Final = "desktop.look"
# Desktop actions change the window: older refs, listings and pictures are stale afterwards.
_DESKTOP_ACTIONS: Final = frozenset(
    f"desktop.{n}" for n in ("use", "act", "set_text", "scroll", "click", "type", "key")
)
_DESKTOP_VIEWS: Final = frozenset({TOOL_LOOK, "desktop.elements"})
_PICTURE_TOOLS: Final = frozenset({TOOL_LOOK, "desktop.click", "desktop.drag"})
PICTURE_MARGIN_TOKENS: Final = 4000
MAX_STILL_VIEWS: Final = 3
NO_VISIBLE_CHANGE: Final = "no_visible_change"
_NO_CHANGE_TEXT: Final = (
    "Stopped: three desktop actions in a row changed nothing visible. The effect of the "
    "last actions could not be confirmed."
)
_NAVIGATIONS: Final = frozenset(
    {
        "browser.navigate",
        "browser.follow",
        "browser.back",
        "browser.new_tab",
        "browser.select_tab",
        "browser.close_tab",
        "browser.close",
    }
)
_LISTING_HEAD: Final = re.compile(
    r"\[observation_id=(obs_[0-9]+) tool=((?:browser|desktop)\.[a-z_]+)\] OK\n"
)


def _visual_covers_stroke(
    shot: Any, window: object, target: tuple[Any, ...], source: Any, info: Any
) -> bool:
    """Check trusted capture identity and that the whole stroke is inside its crop."""
    win = shot.window
    rect = source.rect
    if (
        window != target[0]
        or (win.hwnd, win.pid, win.image) != target[1:4]
        or win.class_name != source.class_name
        or win.rect != rect
        or shot.width <= 0
        or shot.height <= 0
    ):
        return False
    ox, oy, sw, sh = shot.crop or (0, 0, shot.width, shot.height)
    if sw <= 0 or sh <= 0:
        return False
    # Refuse any redaction: the capture metadata is necessary even for unmarked crops.
    # Also refuse inconsistent metadata rather than guessing what was rendered.
    if (
        info is None
        or getattr(info, "win_id", None) != window
        or getattr(info, "rect", None) != rect
        or not isinstance(getattr(info, "secrets", None), frozenset)
        or info.secrets
        or not isinstance(getattr(info, "marks", None), dict)
        or not isinstance(getattr(shot, "marks", None), tuple)
        or len(info.marks) != len(shot.marks)
    ):
        return False
    try:
        if any(
            mark.number not in info.marks or info.marks[mark.number].mark_rect != mark.rect
            for mark in shot.marks
        ):
            return False
    except (AttributeError, TypeError):
        return False
    # Labels are at most two digits, drawn at 14 px. Expanding by 40 image pixels
    # on every side covers the label, box outline and rounding in the renderer.
    margin_x = 40 * rect.width / sw
    margin_y = 40 * rect.height / sh
    x1, x2 = sorted((target[4], target[6]))
    y1, y2 = sorted((target[5], target[7]))
    for mark in shot.marks:
        r = mark.rect
        if (
            x1 <= r.right + margin_x
            and x2 >= r.left - margin_x
            and y1 <= r.bottom + margin_y
            and y2 >= r.top - margin_y
        ):
            return False
    # Use strict inner bounds to avoid claiming pixels lost to crop rounding.
    left = rect.left + ox * rect.width / sw
    top = rect.top + oy * rect.height / sh
    right = rect.left + (ox + shot.width) * rect.width / sw
    bottom = rect.top + (oy + shot.height) * rect.height / sh
    return all(
        left <= x < right and top <= y < bottom
        for x, y in ((target[4], target[5]), (target[6], target[7]))
    )


@dataclass
class _Scratch:
    action: ActionRequest | None = None
    next_fast_action: ActionRequest | None = None
    fast_effects: set[str] = field(default_factory=set)
    call_id: str | None = None
    source: Source = "model"
    op_id: str = ""
    decision: Decision | None = None
    approval_id: str | None = None
    outcome: ToolOutcome | None = None
    obs_id: str | None = None
    obs_text: str = ""
    obs_n: int = 0
    reason: str = ""
    recipe: Recipe | None = None
    replay_i: int = 0
    attempt: int = 0
    question: AskArgs | None = None  # the question the run is waiting on
    question_call_id: str = ""
    question_back: str = "act"  # the node that continues after the answer
    recalls: int = 0
    pictures_off: bool = False  # the model refused a picture: none for the rest of the run
    views: dict[str, tuple[str, bool]] = field(
        default_factory=dict
    )  # view -> (digest, acted since)
    still: int = 0  # views in a row that showed no change after actions
    families: frozenset[str] | None = None
    desktop_keys: set[str] = field(default_factory=set)
    failed_target: tuple[Any, ...] | None = None
    failed_target_count: int = 0
    proposed_target: tuple[Any, ...] | None = None
    desktop_refusals: set[str] = field(default_factory=set)
    drag_target: tuple[Any, ...] | None = None
    drag_history: list[tuple[tuple[Any, ...], int]] = field(default_factory=list)
    drag_refusal: tuple[Any, ...] | None = None
    drag_rect: Any = None
    visual_drags: dict[str, tuple[tuple[Any, ...], Any]] = field(default_factory=dict)
    visual_views: dict[str, set[str]] = field(default_factory=dict)
    attached_shot: str | None = None


def _guarded(node: Callable[..., Update]) -> Callable[..., Update]:
    """Turn RunStop and BudgetExhausted into a jump to verify/report."""

    @functools.wraps(node)
    def wrapper(self: AgentNodes, state: AgentState) -> Update:
        try:
            return node(self, state)
        except RunStop as stop:
            return {
                "next_node": "verify",
                "stop_reason": stop.stop_reason,
                "hard_error": stop.hard_error,
            }
        except BudgetExhausted as exc:
            return {"next_node": "verify", "stop_reason": exc.stop_reason}

    return wrapper


def _supersedes(outcome: ToolOutcome) -> frozenset[str]:
    """The listing tools whose older results this successful outcome makes stale."""
    if not outcome.ok:
        return frozenset()
    if outcome.tool in _LISTINGS:
        return frozenset({outcome.tool})
    data = outcome.data if isinstance(outcome.data, dict) else {}
    if outcome.tool in _NAVIGATIONS or data.get("navigated") or data.get("new_tab"):
        return _LISTINGS
    return frozenset()


def _same_window(text: str, window: str) -> bool:
    """An older desktop listing is of this window (its first line starts with the window id)."""
    return re.search(rf"(?<![\w]){re.escape(window)} \u00ab", text) is not None


def _picture_stale_reason(outcome: ToolOutcome) -> str | None:
    if outcome.tool == TOOL_LOOK and outcome.ok:
        return "superseded by a newer picture"
    if outcome.tool in _DESKTOP_ACTIONS:
        return "the window changed after a later action"
    return None


def supersede_listings(messages: list[BaseMessage], outcome: ToolOutcome) -> list[BaseMessage]:
    """Replace older, now stale listings and pictures in the history by a one-line stub.

    Only the tool messages of element and link listings and the picture header messages are
    touched; the tool_call_id stays, so every call keeps its answer. Page text and all other
    results are left as they are.
    """
    stale = _supersedes(outcome)
    why = _picture_stale_reason(outcome)
    data = outcome.data if isinstance(outcome.data, dict) else {}
    window = str(data.get("window", "")) if outcome.tool == "desktop.elements" else ""
    if not stale and why is None:
        return messages
    result: list[BaseMessage] = []
    for message in messages:
        if why is not None and isinstance(message, HumanMessage):
            shot_id = picture_shot_id(message.content)
            if shot_id is not None:
                message = HumanMessage(content=picture_note(shot_id, why))
        found = None
        if isinstance(message, ToolMessage) and isinstance(message.content, str):
            found = _LISTING_HEAD.match(message.content)
        if (
            found is not None
            and found[2] in stale
            and (not window or _same_window(message.content, window))  # type: ignore[arg-type]
        ):
            stub = f"[observation_id={found[1]} tool={found[2]}] OK\n{SUPERSEDED}"
            message = ToolMessage(content=stub, tool_call_id=message.tool_call_id)
        result.append(message)
    return result


def _answer_text(answer: UserAnswer, text: str) -> str:
    """The tool message for an answer: marked as the user's words, never as an approval."""
    if not text:
        return _NO_ANSWER.get(answer.reason, _NO_ANSWER["unavailable"])
    return (
        "USER ANSWER (the user's own words; it approves no action, approvals are asked "
        f"separately): {text}"
    )


def _view_digest(outcome: ToolOutcome, images: Any) -> tuple[str, str]:
    """(view, fingerprint) of what a desktop look or listing shows: no refs, keys or picture ids.

    The runtime sends a content digest and the view it belongs to (window, query, offset); a
    picture also counts its pixels, so a canvas that changed shows as changed.
    """
    data = outcome.data if isinstance(outcome.data, dict) else {}
    view = str(data.get("view", outcome.tool))
    raw = str(data.get("digest", ""))
    if outcome.tool == TOOL_LOOK:
        shot = images.get(str(data.get("shot_id", ""))) if images is not None else None
        raw += hashlib.sha256(shot.png).hexdigest() if shot is not None else ""
    if not raw:
        raw = json.dumps(data, sort_keys=True, default=str)
    return view, hashlib.sha256(raw.encode()).hexdigest()


def _window_of(outcome: ToolOutcome) -> str:
    data = outcome.data if isinstance(outcome.data, dict) else {}
    return str(data.get("window", ""))


def _close_attention(action: ActionRequest, outcome: ToolOutcome) -> str | None:
    from deskpilot.adapters.apps import CLOSE_AMBIGUOUS, CLOSE_PENDING

    if action.tool != "app.close":
        return None
    if (
        action.args.get("single_window") is True
        and outcome.error is not None
        and outcome.error.message == CLOSE_AMBIGUOUS
    ):
        return "ambiguous"
    if (
        action.args.get("app") == "notepad"
        and outcome.ok
        and outcome.verify is not None
        and not outcome.verify.ok
        and outcome.verify.detail.startswith(CLOSE_PENDING)
    ):
        return "pending"
    return None


def _stopped_by_user(outcome: ToolOutcome) -> bool:
    error = outcome.error
    return (
        not outcome.ok
        and error is not None
        and error.kind == "permission"
        and error.message.startswith("stopped by the user")
    )


def _call_id(call: ToolCallRequest, index: int) -> str:
    return call.id or f"call_{index}"


def _ai_message(resp: ModelResponse) -> AIMessage:
    calls = [
        {"name": c.name, "args": c.args, "id": _call_id(c, i), "type": "tool_call"}
        for i, c in enumerate(resp.tool_calls)
    ]
    return AIMessage(content=resp.text, tool_calls=calls)


def _action_summary(tool: str, args: dict[str, Any]) -> str:
    return f"{tool} {json.dumps(args, ensure_ascii=False, default=str)}"[:200]


_RATING_KEYS: Final = ("difficulty", "difficulty_reason")


def _parse_plan(args: dict[str, Any]) -> list[PlanItem]:
    plan_args = {k: v for k, v in args.items() if k not in (*_RATING_KEYS, "tool_families")}
    try:
        parsed = PlanArgs.model_validate(plan_args)
        return [PlanItem(text=t.strip()) for t in parsed.subgoals]
    except ValidationError:
        return []


class AgentNodes:
    def __init__(self, deps: RunDeps) -> None:
        self.d = deps
        self.s = _Scratch()
        self._action_timings: dict[str, float] = {}
        bind_mode(deps.registry, deps.mode)
        bind_launch_mode(deps.registry, deps.mode)

    # -- helpers ---------------------------------------------------------------

    def _emit(self, kind: EventKind, payload: dict[str, Any], op: str | None = None) -> None:
        self.d.trace.emit(kind, payload, operation_id=op)

    @property
    def _retries(self) -> int:
        return self.d.settings.budgets.retries_per_operation

    def _emit_recovery(self, kind: str, tool: str, count: int) -> None:
        self._emit(
            EventKind.ERROR, {"source": "recovery", "type": kind, "tool": tool, "count": count}
        )

    def _stop_if_looping(self, upd: Update) -> Update:
        """Stop after too many failed steps in a row, whatever they were."""
        count = upd.get("consecutive_failures", 0)
        if recovery.too_many_in_a_row(count):
            self._emit_recovery("consecutive_failures", "", count)
            upd.update(next_node="verify", stop_reason=recovery.REPEATED_FAILURE)
        return upd

    def _effect_key(self, action: ActionRequest) -> str:
        spec = self.d.registry.get(action.tool)
        try:
            args = spec.args_model.model_validate(dict(action.args), strict=True) if spec else None
            canonical = (
                json.dumps(args.model_dump(mode="json"), sort_keys=True)
                if args
                else action.canonical_args()
            )
        except (ValidationError, ValueError, TypeError):
            canonical = action.canonical_args()
        return recovery.action_key(action.tool, canonical)

    def _begin(self, action: ActionRequest, source: Source, call_id: str | None) -> None:
        self._action_timings.clear()
        self.s.action = action
        self.s.call_id = call_id
        self.s.source = source
        self.s.op_id = self.d.trace.new_operation()
        self.s.decision = None
        self.s.approval_id = None
        self.s.outcome = None
        self.s.attempt = 0

    def _after_user(self) -> None:
        """Tell the interface that a card was answered; a failing hook never stops the run."""
        hook = self.d.after_user
        if hook is None:
            return
        try:
            hook()
        except Exception as exc:
            self._emit(EventKind.ERROR, {"source": "after_user", "type": type(exc).__name__})

    def _check_cancel(self) -> None:
        cancel = self.d.cancel
        if cancel is not None and cancel.is_set():
            raise RunStop(STOPPED_BY_USER)

    def _tool_name(self, model_tool: dict[str, Any]) -> str:
        name = str(model_tool["function"]["name"])
        try:
            return self.d.registry.to_tool_name(name)
        except ToolError:
            return name

    def _offered(self, base_tools: list[Any]) -> list[Any]:
        """The tools the model may use; without pictures there is no desktop.look or click."""
        if not self.s.pictures_off:
            return base_tools
        return [t for t in base_tools if self._tool_name(t) not in _PICTURE_TOOLS]

    def _with_picture(self, messages: list[BaseMessage]) -> tuple[list[BaseMessage], bool]:
        """The messages for one model call: the newest picture attached, older ones as notes.

        The picture bytes exist only in this copy; the saved state holds the header text only.
        """
        pending = [i for i, m in enumerate(messages) if picture_shot_id(m.content) is not None]
        if not pending:
            return messages, False
        sent = list(messages)
        attached = False
        for i in pending:
            shot_id = picture_shot_id(messages[i].content) or ""
            why = "superseded by a newer picture"
            if i == pending[-1]:
                shot = self.d.images.get(shot_id) if self.d.images is not None else None
                need = 0
                if shot is not None:  # a picture exists, so Pillow is installed
                    from deskpilot.desktop.screen import data_url, estimate_tokens

                    need = estimate_tokens(shot.width, shot.height) + PICTURE_MARGIN_TOKENS
                if any(isinstance(m, AIMessage) for m in messages[i + 1 :]):
                    why = "already shown in an earlier model call"
                elif self.s.pictures_off:
                    why = "pictures are unavailable for this run"
                elif shot is None:
                    why = "the picture is no longer available"
                elif self.d.budgets.remaining()["tokens"] < need:
                    why = "the token budget is too low for a picture"
                else:
                    text = str(messages[i].content)
                    block = {"url": data_url(shot), "detail": "high"}
                    sent[i] = HumanMessage(
                        content=[
                            {"type": "text", "text": text},
                            {"type": "image_url", "image_url": block},
                        ]
                    )
                    attached = True
                    continue
            sent[i] = HumanMessage(content=picture_note(shot_id, why))
        return sent, attached

    def _call_model(self, messages: list[BaseMessage], base_tools: list[Any]) -> ModelResponse:
        d = self.d
        self._check_cancel()
        strong = d.tiers.select_for_call() is Tier.STRONG
        check = d.budgets.check_model_call(strong)
        if not check.ok:
            raise RunStop(check.stop_reason or "budget_exhausted")
        tools = d.tiers.model_tools(self._offered(base_tools))
        client = d.pool.get(d.tiers.model_id)
        op = d.trace.new_operation()
        names = [t["function"]["name"] for t in tools]
        model_messages = compact_observations(messages)
        sent, with_picture = self._with_picture(model_messages)
        while True:
            payload: dict[str, Any] = {
                "model_id": d.tiers.model_id,
                "tier": d.tiers.tier.value,
                "tools": names,
                "tool_count": len(tools),
                "history_messages": len(sent),
                "history_chars": sum(len(str(m.content)) for m in sent),
                "tool_result_chars": sum(len(str(m.content)) for m in sent if m.type == "tool"),
            }
            if with_picture:
                payload["picture"] = True
            self._emit(EventKind.MODEL_CALL, payload, op)
            try:
                resp = client.invoke(sent, tools)
                break
            except ModelError as exc:
                if with_picture and isinstance(exc, ModelBadRequestError):
                    self.s.pictures_off = True  # once: no picture is ever attached again
                    self._emit(EventKind.ERROR, {"source": "model", "type": "picture_refused"}, op)
                    tools = d.tiers.model_tools(self._offered(base_tools))
                    names = [t["function"]["name"] for t in tools]
                    sent, with_picture = self._with_picture(model_messages)
                    continue
                info = {
                    "source": "model",
                    "type": type(exc).__name__,
                    "retryable": exc.retryable,
                    "tier": d.tiers.tier.value,
                }
                self._emit(EventKind.ERROR, {**info, "status_code": exc.status_code}, op)
                if not exc.retryable and d.tiers.strong_unavailable():
                    tools = d.tiers.model_tools(self._offered(base_tools))
                    client = d.pool.get(d.tiers.model_id)
                    names = [t["function"]["name"] for t in tools]
                    continue
                decision = recovery.retry_model(exc, d.budgets, op)
                if not decision.retry:
                    reason = decision.stop_reason or f"model_error:{type(exc).__name__}"
                    raise RunStop(reason, hard_error=True) from None
        self.s.attached_shot = (
            next(
                (
                    picture_shot_id(m.content)
                    for m in reversed(model_messages)
                    if picture_shot_id(m.content)
                ),
                None,
            )
            if with_picture
            else None
        )
        d.tiers.charge(resp.usage)
        self._emit(
            EventKind.MODEL_RESULT,
            {
                "model_id": resp.model_id,
                "tool_calls": [c.name for c in resp.tool_calls],
                "has_text": bool(resp.text.strip()),
                "input_tokens": resp.usage.input_tokens,
                "output_tokens": resp.usage.output_tokens,
                "cached_input_tokens": resp.usage.cached_input_tokens,
                "uncached_input_tokens": resp.usage.uncached_input_tokens,
                "reasoning_tokens": resp.usage.reasoning_tokens,
                "estimated_price": resp.usage.estimated_price,
            },
            op,
        )
        return resp

    def _ask(
        self, messages: list[BaseMessage], base_tools: list[Any]
    ) -> tuple[ModelResponse, list[BaseMessage]]:
        """One model turn. A stronger-model request is answered and the question repeated."""
        msgs = list(messages)
        while True:
            resp = self._call_model(msgs, base_tools)
            first = resp.tool_calls[0].name if resp.tool_calls else None
            canonical = first.replace("__", ".") if first is not None else None
            if self.d.tiers.restore_for_decision(canonical):
                continue
            msgs.append(_ai_message(resp))
            esc = next((c for c in resp.tool_calls if c.name == ESCALATION_TOOL_NAME), None)
            if esc is None:
                return resp, msgs
            granted = self.d.tiers.request_escalation(str(esc.args.get("reason", "")), "model")
            answer = "switched to a stronger model" if granted else "not available"
            for i, call in enumerate(resp.tool_calls):
                text = answer if call is esc else "skipped: re-asking after escalation"
                msgs.append(ToolMessage(content=text, tool_call_id=_call_id(call, i)))

    def _record(self, *, ok: bool, verified: bool, error_kind: str | None) -> StepRecord:
        action = self.s.action
        assert action is not None
        return StepRecord(
            action_id=action.action_id,
            tool=action.tool,
            args=dict(action.args),
            risk=action.risk_class,
            decision_reason=self.s.reason,
            ok=ok,
            verified=verified,
            tainted=ProvenanceFlag.UNTRUSTED_CONTENT in action.provenance,
            error_kind=error_kind,
            observation_id=self.s.obs_id,
            source=self.s.source,
        )

    def _assess(self, state: AgentState, ok: bool, error_kind: str | None = None) -> Update:
        self.d.tiers.record_assessment(ok, error_kind)
        if not ok and self.s.action is not None:
            self.d.tiers.assess_stage(self.s.action.tool, False, False)
        return {"consecutive_failures": 0 if ok else state.get("consecutive_failures", 0) + 1}

    def _after(self, state: AgentState, upd: Update, good: bool, why: str) -> Update:
        """Choose the next node after a finished step, by where the action came from."""
        source = self.s.source
        if source == "model":
            upd["next_node"] = "act"
            self._stop_if_looping(upd)
        elif source == "fast_path":
            action, outcome = self.s.action, self.s.outcome
            if action is not None and outcome is not None and action.tool == "app.close":
                attention = _close_attention(action, outcome)
                if attention == "ambiguous":
                    upd["final_text"] = (
                        "Найдено несколько окон Блокнота. Уточните, какое закрыть."
                        if self.d.settings.language == "ru"
                        else "Multiple Notepad windows are open. Please specify which one to close."
                    )
                elif attention == "pending":
                    upd["final_text"] = (
                        (
                            "Окно Блокнота осталось открытым; возможно, "
                            "требуется ответить на запрос сохранения."
                        )
                        if self.d.settings.language == "ru"
                        else (
                            "The Notepad window remains open; a save dialog "
                            "may need your attention."
                        )
                    )
            if good and self.s.next_fast_action is not None:
                action = self.s.next_fast_action
                self.s.next_fast_action = None
                self._begin(action, "fast_path", None)
                upd["next_node"] = "fast_path"
                return upd
            upd.update(
                next_node="verify",
                finish_success=good,
                stop_reason="fast_path" if good else "fast_path_failed",
            )
        elif good:
            upd["next_node"] = "replay"
        else:
            messages = upd.get("messages", state["messages"])
            steps = [StepRecord.model_validate(s) for s in upd.get("steps", state["steps"])]
            upd.update(self._abandon_replay(messages, steps, why))
        return upd

    def _abandon_replay(
        self, messages: list[BaseMessage], steps: Sequence[StepRecord], why: str
    ) -> Update:
        recipe = self.s.recipe
        key = recipe.key if recipe else ""
        if self.d.cache is not None and recipe is not None:
            self.d.cache.invalidate(key, why)
        self._emit(EventKind.CACHE_INVALIDATED, {"key": key[:12], "reason": why[:200]})
        self.s.recipe = None
        done = [f"{s.tool}:{'ok' if s.ok else 'failed'}" for s in steps]
        note = (
            "Note: a saved procedure for this goal was tried and did not work "
            f"({why[:100]}). Steps already tried: {', '.join(done) or 'none'}. "
            "Check the current state and continue from there."
        )
        return {
            "messages": [*messages, HumanMessage(content=note)],
            "cache_status": "invalidated",
            "next_node": "plan",
        }

    def _denied(
        self,
        state: AgentState,
        reason: str,
        detail: str,
        *,
        error_kind: str = "denied",
        user: bool = False,
    ) -> Update:
        self.s.reason = reason
        self.s.obs_id = None
        if (
            self.s.action is not None
            and self.s.action.tool.startswith("desktop.")
            and self.d.desktop is not None
        ):
            self._emit(
                EventKind.ERROR,
                {
                    "source": "denial",
                    "reason": reason,
                    "desktop_timings": self.d.desktop.timings.copy(),
                },
                self.s.op_id,
            )
        if self.s.action is not None and (
            self.s.action.tool == "app.launch" or self._action_timings
        ):
            self._emit(
                EventKind.ERROR,
                {
                    "source": "denial",
                    "reason": reason,
                    "action_timings": self._action_timings.copy(),
                    **(
                        {"launch_timings": take_launch_timings(self.d.registry)}
                        if self.s.action.tool == "app.launch"
                        else {}
                    ),
                },
                self.s.op_id,
            )
        self._action_timings.clear()
        rec = self._record(ok=False, verified=False, error_kind=error_kind)
        messages = list(state["messages"])
        text = (
            "DENIED by the user. Nothing was executed." if user else render_denial(reason, detail)
        )
        if self.s.call_id:
            messages.append(ToolMessage(content=text, tool_call_id=self.s.call_id))
        looping = bool(
            not user
            and self.s.action is not None
            and self.s.action.tool == "desktop.click"
            and self._failed_click(messages)
        )
        denials = state.get("consecutive_denials", 0) + 1
        user_denials = state.get("consecutive_user_denials", 0) + (1 if user else 0)
        upd: Update = {
            "messages": messages,
            "steps": [*state.get("steps", []), rec.model_dump(mode="json")],
            "consecutive_denials": denials,
            "consecutive_user_denials": user_denials,
            **self._assess(state, False, error_kind),
        }
        stop = NO_VISIBLE_CHANGE if looping else None
        if user and (self.s.source != "model" or user_denials >= MAX_USER_DENIALS):
            stop = "approval_denied"
        elif denials >= MAX_CONSECUTIVE_DENIALS:
            stop = "repeated_denials"
        if stop:
            upd.update(next_node="verify", stop_reason=stop)
            return upd
        return self._after(state, upd, False, f"denied: {reason}")

    # -- nodes: start ----------------------------------------------------------

    def _plan_tools(self) -> list[Any]:
        families = tuple(sorted({n.split(".", 1)[0] for n in self.d.registry.names()}))
        plan = plan_tool(families)
        return [plan, ask_tool()] if self.d.user is not None else [plan]

    def _with_tool_summary(self, action: ActionRequest) -> ActionRequest:
        """browser.close: the approval text comes from the tool (it shows the open tabs)."""
        if action.tool not in {
            TOOL_BROWSER_CLOSE,
            "app.launch",
            "files.create_folder",
            "files.create_file",
            "files.delete",
        }:
            return action
        return self.d.registry.build_action(
            action.run_id, action.tool, action.args, action.provenance, action.summary
        )

    @_guarded
    def route(self, state: AgentState) -> Update:
        if self.d.desktop is not None:
            self.d.desktop.timings.clear()
        decision = route_goal(state["goal"], self.d.settings, state["run_id"])
        if decision.kind is RouteKind.FAST_PATH and decision.action is not None:
            self.s.next_fast_action = decision.next_action
            try:
                action = self._with_tool_summary(decision.action)
            except (ToolError, ValueError) as exc:
                if decision.action.tool == "files.delete":
                    return {
                        "next_node": "verify",
                        "stop_reason": "fast_path_failed",
                        "hard_error": True,
                    }
                if decision.action.tool == "app.launch":
                    self._emit(
                        EventKind.ERROR,
                        {
                            "source": "preparation",
                            "launch_timings": take_launch_timings(self.d.registry),
                        },
                    )
                if not isinstance(exc, ToolError) or exc.kind != "permission":
                    check = self.d.budgets.check_step()
                    if not check.ok:
                        raise RunStop(check.stop_reason or "budget_exhausted:steps") from None
                    self.s.next_fast_action = None
                    return {
                        "route": "fast_path",
                        "cache_status": "skipped",
                        "messages": [
                            *state["messages"],
                            HumanMessage(
                                content=(
                                    "The automatic action could not be prepared. "
                                    "Plan another approach "
                                    "within policy; do not assume any action was executed."
                                )
                            ),
                        ],
                        "next_node": "plan",
                    }
                return {
                    "next_node": "verify",
                    "stop_reason": "fast_path_failed",
                    "hard_error": True,
                    "final_text": (
                        (
                            "Не удалось подготовить запуск: приложение не найдено, неоднозначно "
                            "или запрещено. Уточните название и проверьте установку."
                        )
                        if self.d.settings.language == "ru"
                        else (
                            "Could not prepare launch: the app was not found, is ambiguous, "
                            "or is blocked. Check its name and installation."
                        )
                    ),
                }
            self._begin(action, "fast_path", None)
            return {"route": "fast_path", "cache_status": "skipped", "next_node": "fast_path"}
        return {"route": "model", "next_node": "cache_lookup"}

    @_guarded
    def fast_path(self, state: AgentState) -> Update:
        self.d.budgets.charge_step()
        return {"next_node": "gate"}

    @_guarded
    def cache_lookup(self, state: AgentState) -> Update:
        cache = self.d.cache
        if cache is None:
            return {"cache_status": "disabled", "next_node": "plan"}
        if _history_dependent(self.d, state["goal"]):
            return {"cache_status": "skipped", "next_node": "plan"}
        context = context_fingerprint(self.d.settings, self.d.registry.version())
        recipe = cache.lookup(state["goal"], context)
        if recipe is None:
            self._emit(EventKind.CACHE_MISS, {})
            return {"cache_status": "miss", "next_node": "plan"}
        self._emit(EventKind.CACHE_HIT, {"key": recipe.key[:12], "steps": len(recipe.steps)})
        self.s.recipe = recipe
        self.s.replay_i = 0
        return {"cache_key": recipe.key, "next_node": "replay"}

    @_guarded
    def replay(self, state: AgentState) -> Update:
        recipe = self.s.recipe
        assert recipe is not None
        if self.s.replay_i >= len(recipe.steps):
            if self.d.cache is not None:
                self.d.cache.mark_used(recipe.key)
            return {
                "cache_status": "hit",
                "finish_success": True,
                "stop_reason": "cache_replay",
                "next_node": "verify",
            }
        step = recipe.steps[self.s.replay_i]
        if step.tool.startswith("desktop."):
            return self._abandon_replay(state["messages"], steps_of(state), "desktop step")
        self.d.budgets.charge_step()
        try:
            action = self.d.registry.build_action(
                state["run_id"],
                step.tool,
                step.args,
                frozenset({ProvenanceFlag.CACHE_REPLAY}),
                _action_summary(step.tool, step.args),
            )
        except (ToolError, ValueError):
            if step.tool == "app.launch":
                self._emit(
                    EventKind.ERROR,
                    {
                        "source": "preparation",
                        "launch_timings": take_launch_timings(self.d.registry),
                    },
                )
            why = f"step {self.s.replay_i + 1} no longer valid"
            return self._abandon_replay(state["messages"], steps_of(state), why)
        self._begin(action, "cache", None)
        self.s.replay_i += 1
        return {"next_node": "gate"}

    def _rate(self, args: dict[str, Any]) -> None:
        """The model's own difficulty rating of a valid plan; a bad one is ignored."""
        difficulty = args.get("difficulty")
        reason = args.get("difficulty_reason")
        self.d.tiers.rate_plan(
            difficulty if isinstance(difficulty, str) else None,
            reason if isinstance(reason, str) else "",
        )

    @_guarded
    def plan(self, state: AgentState) -> Update:
        resp, msgs = self._ask(state["messages"], self._plan_tools())
        if resp.tool_calls and resp.tool_calls[0].name == TOOL_ASK_USER:
            for i, call in enumerate(resp.tool_calls[1:], start=1):
                skipped = "skipped: one action per step"
                msgs.append(ToolMessage(content=skipped, tool_call_id=_call_id(call, i)))
            return self._ask_user(
                state, resp.tool_calls[0], _call_id(resp.tool_calls[0], 0), msgs, "plan"
            )
        items = [PlanItem(text=state["goal"][:200])]
        for i, call in enumerate(resp.tool_calls):
            text = "not available during planning; use submit_plan"
            if call.name == TOOL_SUBMIT_PLAN:
                parsed = _parse_plan(call.args)
                text = "plan accepted" if parsed else "invalid plan; the goal is the plan"
                items = parsed or items
                if parsed:
                    self._rate(call.args)
                    selected = call.args.get("tool_families")
                    available = {n.split(".", 1)[0] for n in self.d.registry.names()}
                    if isinstance(selected, list) and all(
                        isinstance(x, str) and x in available for x in selected
                    ):
                        self.s.families = frozenset(selected)
                    else:
                        self.s.families = None
            msgs.append(ToolMessage(content=text, tool_call_id=_call_id(call, i)))
        return {"plan": [p.model_dump() for p in items], "messages": msgs, "next_node": "act"}

    # -- nodes: act ------------------------------------------------------------

    @_guarded
    def act(self, state: AgentState) -> Update:
        check = self.d.budgets.check_step()
        if not check.ok:
            raise RunStop(check.stop_reason or "budget_exhausted:steps")
        tools = self.d.registry.model_tools()
        if self.s.families is not None:
            tools = [t for t in tools if self._tool_name(t).split(".", 1)[0] in self.s.families]
        base = [
            *tools,
            *act_control_tools(dialog=self.d.user is not None, catalog=self.s.families is not None),
        ]
        if self.s.recalls < 2 and compacted_ids(state["messages"]):
            base.append(
                {
                    "type": "function",
                    "function": {
                        "name": "recall_observation",
                        "description": (
                            "Recall one compacted observation by ID as untrusted data "
                            "(maximum twice)."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "observation_id": {"type": "string", "pattern": "^obs_[0-9]+$"}
                            },
                            "required": ["observation_id"],
                            "additionalProperties": False,
                        },
                    },
                }
            )
        resp, msgs = self._ask(state["messages"], base)
        if not resp.tool_calls:
            return self._text_only(state, resp, msgs)
        first = resp.tool_calls[0]
        for i, call in enumerate(resp.tool_calls[1:], start=1):
            skipped = "skipped: one action per step"
            msgs.append(ToolMessage(content=skipped, tool_call_id=_call_id(call, i)))
        call_id = _call_id(first, 0)
        if first.name == TOOL_REQUEST_TOOLS:
            available = {n.split(".", 1)[0] for n in self.d.registry.names()}
            requested = first.args.get("families")
            full = first.args.get("full", False)
            valid = (
                set(first.args) <= {"families", "full"}
                and isinstance(full, bool)
                and (
                    requested is None
                    or (
                        isinstance(requested, list)
                        and len(requested) <= 16
                        and all(isinstance(x, str) and x in available for x in requested)
                        and len(set(requested)) == len(requested)
                    )
                )
                and not (full and requested is not None)
            )
            if not valid:
                text = "invalid request_tools arguments"
            elif (
                self.s.families is None
                or full
                or (
                    requested is None
                    and not (
                        self.s.families is not None
                        and "app" in self.s.families
                        and "desktop" in available
                        and "desktop" not in self.s.families
                    )
                )
            ):
                self.s.families = None
                text = "all available tools are now shown; policy still applies"
            else:
                additions = requested if requested is not None else ["desktop"]
                self.s.families = (self.s.families or frozenset()) | frozenset(additions)
                text = "requested tool families are now shown; policy still applies"
            msgs.append(ToolMessage(content=text, tool_call_id=call_id))
            return {"messages": msgs, "next_node": "act"}
        if first.name == "recall_observation":
            self.s.recalls += 1
            obs_id = first.args.get("observation_id")
            recalled = (
                recall_observation(state["messages"], obs_id)
                if self.s.recalls <= 2 and isinstance(obs_id, str)
                else None
            )
            msgs.append(
                ToolMessage(content=recalled or "Observation unavailable.", tool_call_id=call_id)
            )
            return {"messages": msgs, "next_node": "act"}
        if first.name == TOOL_FINISH:
            return self._finish(state, first, call_id, msgs)
        if first.name in (TOOL_UPDATE_PLAN, TOOL_SUBMIT_PLAN):
            parsed = _parse_plan(first.args)
            text = "plan updated" if parsed else "invalid plan"
            msgs.append(ToolMessage(content=text, tool_call_id=call_id))
            upd: Update = {"messages": msgs, "reminded": False, "next_node": "act"}
            if parsed:
                upd["plan"] = [p.model_dump() for p in parsed]
            return upd
        if first.name == TOOL_ASK_USER:
            return self._ask_user(state, first, call_id, msgs, "act")
        return self._propose(state, first, call_id, msgs)

    @staticmethod
    def _text_only(state: AgentState, resp: ModelResponse, msgs: list[BaseMessage]) -> Update:
        if not state.get("reminded", False):
            msgs.append(HumanMessage(content=REMINDER))
            return {"messages": msgs, "reminded": True, "next_node": "act"}
        return {
            "messages": msgs,
            "finish_success": False,
            "final_text": resp.text.strip()[:2000],
            "stop_reason": "no_tool_call",
            "next_node": "verify",
        }

    def _finish(
        self, state: AgentState, call: ToolCallRequest, call_id: str, msgs: list[BaseMessage]
    ) -> Update:
        try:
            args = FinishArgs.model_validate(call.args)
        except ValidationError:
            msgs.append(ToolMessage(content="invalid finish arguments", tool_call_id=call_id))
            return {"messages": msgs, "next_node": "act"}
        msgs.append(ToolMessage(content="finished", tool_call_id=call_id))
        confirmed = (
            self.s.visual_views.get(args.visual_goal_shot_id, set())
            if call.args.get("success") is True
            and args.visual_goal_met
            and args.visual_goal_shot_id
            and args.visual_goal_shot_id == self.s.attached_shot
            else set()
        )
        steps = [
            step.model_copy(
                update={
                    "verified": True,
                    "visual_verified": True,
                    "visual_shot_id": args.visual_goal_shot_id,
                }
            )
            if step.action_id in confirmed and step.ok and not step.verified
            else step
            for step in steps_of(state)
        ]
        return {
            "steps": [step.model_dump(mode="json") for step in steps],
            "messages": msgs,
            "finish_success": args.success,
            "final_text": args.summary,
            "speech": str(redact(args.speech.strip())),
            "stop_reason": "finished",
            "next_node": "verify",
        }

    def _drag_target(self, name: str, args: dict[str, Any]) -> tuple[Any, ...] | None:
        if name.replace("__", ".") != "desktop.drag" or self.d.desktop is None:
            return None
        try:
            if not isinstance(args.get("shot_id"), str) or any(
                type(args.get(k)) is not int or abs(args[k]) > 100000
                for k in ("x1", "y1", "x2", "y2")
            ):
                return None
            shot, info = self.d.desktop.shot(args["shot_id"])
            start = shot.to_screen(args["x1"], args["y1"])
            end = shot.to_screen(args["x2"], args["y2"])
            win = shot.window
            return (info.win_id, win.hwnd, win.pid, win.image, *start, *end)
        except (KeyError, TypeError, ValueError, ToolError):
            return None

    @staticmethod
    def _same_drag(a: tuple[Any, ...] | None, b: tuple[Any, ...] | None) -> bool:
        return bool(
            a
            and b
            and a[:4] == b[:4]
            and all(abs(x - y) <= 8 for x, y in zip(a[4:], b[4:], strict=True))
        )

    def _propose(
        self, state: AgentState, call: ToolCallRequest, call_id: str, msgs: list[BaseMessage]
    ) -> Update:
        if self.d.desktop is not None:
            self.d.desktop.timings.clear()
        self.s.proposed_target = self._click_target(call.name, call.args)
        self.s.drag_target = self._drag_target(call.name, call.args)
        self.s.drag_rect = None
        if self.s.drag_target is not None and self.d.desktop is not None:
            try:
                shot, _ = self.d.desktop.shot(call.args["shot_id"])
                self.s.drag_rect = shot.window
            except (KeyError, TypeError, ToolError):
                pass
        provenance = (
            frozenset({ProvenanceFlag.UNTRUSTED_CONTENT})
            if state.get("untrusted_seen", False)
            else frozenset()
        )
        try:
            tool = self.d.registry.to_tool_name(call.name)
            action = self.d.registry.build_action(
                state["run_id"], tool, call.args, provenance, _action_summary(tool, call.args)
            )
        except (ToolError, ValueError) as exc:
            text = f"Invalid call: {exc}"[:300]
            reason = str(redact(str(exc) if isinstance(exc, ToolError) else type(exc).__name__))
            self._emit(
                EventKind.ERROR,
                {
                    "source": "proposal",
                    "tool": call.name,
                    "type": "refused",
                    "detail": reason[:300],
                    **(
                        {"launch_timings": take_launch_timings(self.d.registry)}
                        if call.name.replace("__", ".") == "app.launch"
                        else {}
                    ),
                    **(
                        {"desktop_timings": self.d.desktop.timings.copy()}
                        if call.name.replace("__", ".").startswith("desktop.")
                        and self.d.desktop is not None
                        else {}
                    ),
                },
            )
            msgs.append(ToolMessage(content=text, tool_call_id=call_id))
            tool_name = call.name.replace("__", ".")
            if (
                tool_name == "desktop.drag"
                and isinstance(exc, ToolError)
                and exc.kind == "not_found"
                and exc.message.startswith("Stroke blocked (")
                and self.s.drag_target is not None
            ):
                if self._same_drag(self.s.drag_refusal, self.s.drag_target):
                    self._emit_recovery("repeated_failure", tool_name, 2)
                    return {
                        "messages": msgs,
                        "next_node": "verify",
                        "stop_reason": recovery.REPEATED_FAILURE,
                        "final_text": (
                            "Другое окно перекрыло холст. Действие повторно заблокировано."
                            if self.d.settings.language == "ru"
                            else "The stroke was blocked again by another window."
                        ),
                    }
                self.s.drag_refusal = self.s.drag_target
            deterministic = isinstance(exc, ToolError) and (
                exc.kind in {"permission", "unsupported"}
                or (
                    tool_name == "desktop.use"
                    and exc.kind == "invalid_args"
                    and (
                        "already allowed" in exc.message
                        or exc.message.startswith("Limited window permission:")
                    )
                )
            )
            if tool_name.startswith("desktop.") and deterministic:
                spec = self.d.registry.get(tool_name)
                try:
                    normalized = (
                        spec.args_model.model_validate(call.args, strict=True) if spec else None
                    )
                    args = normalized.model_dump(mode="json") if normalized else dict(call.args)
                except ValidationError:
                    args = dict(call.args)
                args.pop("why_not_elements", None)
                ref_id = args.get("ref")
                ref = (
                    self.d.desktop._refs.get(ref_id)
                    if self.d.desktop and isinstance(ref_id, str)
                    else None
                )
                if ref is not None:
                    args["ref"] = (
                        ref.win_id,
                        ref.sig,
                        (ref.rect.left, ref.rect.top, ref.rect.right, ref.rect.bottom),
                    )
                identity = json.dumps([args, exc.kind, exc.message], sort_keys=True, default=str)
                refusal = recovery.action_key(tool_name, identity)
                if refusal in self.s.desktop_refusals:
                    self._emit_recovery("repeated_failure", tool_name, 2)
                    guidance = (
                        "Не удалось продолжить: действие рабочего стола повторно отклонено. "
                        "Проверьте доступ к окну или выберите другой способ."
                        if self.d.settings.language == "ru"
                        else (
                            "The desktop action was refused again. Check window access "
                            "or try another approach."
                        )
                    )
                    return {
                        "messages": msgs,
                        "next_node": "verify",
                        "stop_reason": recovery.REPEATED_FAILURE,
                        "final_text": guidance,
                    }
                self.s.desktop_refusals.add(refusal)
            looping = self._failed_click(msgs)
            upd: Update = {
                "messages": msgs,
                "next_node": "act",
                **self._assess(state, False, "invalid_args"),
            }
            if looping:
                upd.update(next_node="verify", stop_reason=NO_VISIBLE_CHANGE)
                return upd
            return self._stop_if_looping(upd)
        if self.s.pictures_off and action.tool in _PICTURE_TOOLS:
            text = "Pictures are unavailable for this run; use desktop.elements or the keyboard."
            msgs.append(ToolMessage(content=text, tool_call_id=call_id))
            upd = {
                "messages": msgs,
                "next_node": "act",
                **self._assess(state, False, "unsupported"),
            }
            return self._stop_if_looping(upd)
        key = recovery.action_key(action.tool, action.canonical_args())
        ledger = state.get("failures", {})
        if self.s.fast_effects and self._effect_key(action) in self.s.fast_effects:
            msgs.append(
                ToolMessage(
                    content=(
                        "This action was already attempted. Check state or choose another approach."
                    ),
                    tool_call_id=call_id,
                )
            )
            upd = {
                "messages": msgs,
                "next_node": "act",
                **self._assess(state, False, "repeated_action"),
            }
            return self._stop_if_looping(upd)
        if recovery.is_blocked(ledger, key, self._retries):
            self._emit_recovery(
                "repeated_failure", action.tool, recovery.failure_count(ledger, key)
            )
            raise RunStop(recovery.REPEATED_FAILURE)
        self.d.budgets.charge_step()
        self._begin(action, "model", call_id)
        return {"messages": msgs, "reminded": False, "next_node": "gate"}

    def _click_target(self, tool: str, args: dict[str, Any]) -> tuple[Any, ...] | None:
        if tool.replace("__", ".") != "desktop.click" or self.d.images is None:
            return None
        shot = self.d.images.get(str(args.get("shot_id", "")))
        if shot is None:
            return None
        mark = next((m for m in shot.marks if m.number == args.get("mark")), None)
        if mark is not None:
            target = (mark.rect.left, mark.rect.top, mark.rect.width, mark.rect.height)
        elif isinstance(args.get("x"), int) and isinstance(args.get("y"), int):
            target = (args["x"], args["y"])
        else:
            return None
        win = shot.window
        info = self.d.desktop._shots.get(str(args.get("shot_id", ""))) if self.d.desktop else None
        return (
            (win.hwnd, win.pid, win.image, win.class_name),
            info.win_id if info is not None else "",
            target,
            args.get("kind", "left"),
        )

    def _failed_click(self, messages: list[BaseMessage], system_error: bool = False) -> bool:
        target = self.s.proposed_target
        if target is None:
            return False
        previous = self.s.failed_target
        equivalent = target == previous
        if previous and len(target) == len(previous) == 4:
            a, b = target[2], previous[2]
            if (
                target[:2] == previous[:2]
                and target[3] == previous[3]
                and isinstance(a, tuple)
                and isinstance(b, tuple)
                and len(a) == len(b) == 2
                and all(isinstance(n, int) for n in (*a, *b))
            ):
                equivalent = all(abs(x - y) <= 4 for x, y in zip(a, b, strict=True))
        if not equivalent:
            self.s.failed_target, self.s.failed_target_count = target, 0
        self.s.failed_target_count += 1
        if self.s.failed_target_count == 2:
            messages.append(
                HumanMessage(
                    content=(
                        "Two attempts at this desktop target failed. Try a fresh UIA lookup, "
                        "a permitted shortcut, or ask the user a focused question."
                    )
                )
            )
        return self.s.failed_target_count >= (3 if system_error else 4)

    # -- nodes: gate, approval, execute ----------------------------------------

    @_guarded
    def gate(self, state: AgentState) -> Update:
        action = self.s.action
        assert action is not None
        self._check_cancel()
        self._emit(
            EventKind.TOOL_CALL,
            {
                "action_id": action.action_id,
                "tool": action.tool,
                "args": dict(action.args),
                "risk": action.risk_class.value,
                "source": self.s.source,
                "attempt": self.s.attempt,
            },
            self.s.op_id,
        )
        decision = self.d.gate.evaluate(action, operation_id=self.s.op_id)
        self.s.decision = decision
        self.s.reason = decision.reason.value
        if decision.verdict is Verdict.DENY:
            if decision.reason is ReasonCode.BUDGET_EXHAUSTED:
                raise RunStop(decision.detail or "budget_exhausted")
            return self._denied(state, decision.reason.value, decision.detail)
        if decision.verdict is Verdict.NEEDS_APPROVAL:
            return {"next_node": "approval_request"}
        return {"next_node": "execute"}

    @_guarded
    def approval_request(self, state: AgentState) -> Update:
        action, decision = self.s.action, self.s.decision
        assert action is not None and decision is not None
        try:
            request = self.d.gate.request_approval(action, decision)
        except ValueError:
            return self._denied(state, "approval_unavailable", "approval could not be requested")
        self.s.approval_id = request.approval_id
        return {"next_node": "approval_wait"}

    @_guarded
    def approval_wait(self, state: AgentState) -> Update:
        approval_id = self.s.approval_id
        assert approval_id is not None
        if self.d.before_user is not None:
            self.d.before_user()
        approved = interrupt({"approval_id": approval_id}) is True
        self.d.approvals.resolve_text(approval_id, approved)
        self._emit(
            EventKind.APPROVAL_RESOLVED,
            {"approval_id": approval_id, "stage": "user_decision", "approved": approved},
            self.s.op_id,
        )
        self._check_cancel()  # a Stop that arrived while waiting wins over the approval
        self._after_user()
        if approved:
            return {"next_node": "execute"}
        return self._denied(state, "approval_denied", "", error_kind="approval_denied", user=True)

    def _ask_user(
        self,
        state: AgentState,
        call: ToolCallRequest,
        call_id: str,
        msgs: list[BaseMessage],
        back: str,
    ) -> Update:
        """Check a question; ask it (next node `ask_wait`) or answer the model with a refusal."""
        count = state.get("questions_asked", 0)

        def refuse(text: str) -> Update:
            msgs.append(ToolMessage(content=text, tool_call_id=call_id))
            failures = state.get("consecutive_failures", 0) + 1
            return self._stop_if_looping(
                {"messages": msgs, "consecutive_failures": failures, "next_node": back}
            )

        try:
            args = AskArgs.model_validate(call.args)
        except ValidationError:
            return refuse("Invalid ask_user arguments: question up to 500 chars, up to 4 options.")
        if asks_for_secret(args.question, args.options):
            trace_dialog(self.d.trace, "question_refused", chars=len(args.question))
            return refuse(
                "Refused: never ask for passwords, codes or card data. Tell the user to enter "
                "them themselves, or finish."
            )
        if self.d.user is None:
            return refuse("unavailable: the user cannot be asked now. Go on or finish honestly.")
        if count >= MAX_QUESTIONS_PER_RUN:
            return refuse(f"Question limit reached ({MAX_QUESTIONS_PER_RUN}). Go on or finish.")
        if same_question(args.question, state.get("last_question", "")):
            return refuse("Refused: this question was just asked. Use the answer already given.")
        self.s.question, self.s.question_call_id, self.s.question_back = args, call_id, back
        trace_dialog(
            self.d.trace,
            "question_asked",
            chars=len(args.question),
            options=len(args.options),
        )
        return {
            "messages": msgs,
            "questions_asked": count + 1,
            "last_question": args.question,
            "next_node": "ask_wait",
        }

    @_guarded
    def ask_wait(self, state: AgentState) -> Update:
        """Pause like an approval. The reply is the user's words and never an approval."""
        asked = self.s.question
        assert asked is not None
        payload = {"question": {"question": asked.question, "options": list(asked.options)}}
        if self.d.before_user is not None:
            self.d.before_user()
        try:
            answer = UserAnswer.model_validate(interrupt(payload))
        except ValidationError:
            answer = UserAnswer(reason="unavailable")
        text = answer.text.strip()[:MAX_ANSWER_CHARS] if answer.reason == "answered" else ""
        trace_dialog(
            self.d.trace,
            "question_timeout" if answer.reason == "timeout" else "question_answered",
            reason=answer.reason,
            chars=len(text),
        )
        self._check_cancel()  # a Stop that arrived while waiting wins over the answer
        if answer.reason in ("stopped", "closed"):
            raise RunStop(STOPPED_BY_USER)
        self._after_user()
        if answer.reason == "answered" and not text:
            answer = UserAnswer(reason="timeout")
        if text:
            decision = prefilter_evaluate(text)
            record_prefilter(self.d.trace, decision, "answer")
            if decision.verdict == "refuse":
                return {
                    "next_node": "verify",
                    "stop_reason": PREFILTER_REFUSED,
                    "hard_error": True,
                    "final_text": _ANSWER_REFUSED[self.d.settings.language],
                }
            if decision.verdict == "flag":
                self.d.gate.mark_risky("prefilter:answer:" + ",".join(decision.reasons))
            self.d.taint.note_trusted_urls(typed_urls(text, asked.question, asked.options))
        messages = [
            *state["messages"],
            ToolMessage(content=_answer_text(answer, text), tool_call_id=self.s.question_call_id),
        ]
        pair = DialogPair(question=asked.question, answer=text, reason=answer.reason)
        self.s.question = None
        return {
            "messages": messages,
            "dialog": [*state.get("dialog", []), pair.model_dump()],
            "reminded": False,
            "next_node": self.s.question_back,
        }

    @_guarded
    def execute(self, state: AgentState) -> Update:
        action = self.s.action
        assert action is not None
        approval_id, self.s.approval_id = self.s.approval_id, None
        self._action_timings.clear()
        started = time.perf_counter()
        try:
            permit = self.d.gate.authorize(
                action, approval_id=approval_id, operation_id=self.s.op_id
            )
        except PolicyDenied as exc:
            self._action_timings["gate_ms"] = round((time.perf_counter() - started) * 1000, 3)
            reason = exc.decision.reason
            if reason is ReasonCode.BUDGET_EXHAUSTED:
                self._emit(
                    EventKind.ERROR,
                    {
                        "source": "denial",
                        "reason": reason.value,
                        "action_timings": self._action_timings.copy(),
                        **(
                            {"launch_timings": take_launch_timings(self.d.registry)}
                            if action.tool == "app.launch"
                            else {}
                        ),
                    },
                    self.s.op_id,
                )
                self._action_timings.clear()
                raise RunStop(exc.decision.detail or "budget_exhausted") from None
            return self._denied(state, reason.value, str(exc)[:300])
        self._action_timings["gate_ms"] = round((time.perf_counter() - started) * 1000, 3)
        self.s.reason = permit.decision.reason.value
        if self.d.desktop is not None:
            self.d.desktop.recovery_evidence = None
        if self.d.desktop is not None and approval_id and permit.approval_id == approval_id:
            self.d.desktop.capture_bundle_dispatch = self.d.approvals.take_capture_bundle(
                approval_id, action
            )
            self.d.desktop.click_only_dispatch = self.d.approvals.take_click_only(
                approval_id, action
            )
        started = time.perf_counter()
        try:
            if self.s.source == "fast_path" and action.tool in {
                "files.create_folder",
                "files.create_file",
                "files.delete",
            }:
                from deskpilot.adapters.files import check_direct_file_path

                check_direct_file_path(self.d.ctx, str(action.args["path"]))
            self.s.outcome = self.d.registry.dispatch(action, permit, self.d.ctx)
        except ToolError as exc:
            info = ToolErrorInfo(kind=exc.kind, message="file path rejected", retryable=False)
            self.s.outcome = ToolOutcome(tool=action.tool, ok=False, error=info)
        except Exception:  # dispatch maps tool errors itself; this is the last line of defence
            info = ToolErrorInfo(kind="internal", message="tool execution failed", retryable=False)
            self.s.outcome = ToolOutcome(tool=action.tool, ok=False, error=info)
        finally:
            self._action_timings["execution_ms"] = round((time.perf_counter() - started) * 1000, 3)
            if self.d.desktop is not None:
                self.d.desktop.click_only_dispatch = False
                self.d.desktop.capture_bundle_dispatch = False
        return {"consecutive_denials": 0, "consecutive_user_denials": 0, "next_node": "observe"}

    # -- nodes: observe, assess, verify, report --------------------------------

    @_guarded
    def observe(self, state: AgentState) -> Update:
        action, outcome = self.s.action, self.s.outcome
        assert action is not None and outcome is not None
        note_outcome(self.d.taint, action.tool, outcome)  # before the next action is built
        self.s.obs_n += 1
        self.s.obs_id = observation_id(self.s.obs_n)
        self.s.obs_text = render_observation(outcome, self.s.obs_id)
        rec = self._record(
            ok=outcome.ok,
            verified=step_verified(outcome, action.risk_class),
            error_kind=outcome.error.kind if outcome.error else None,
        )
        # Only successful Paint strokes with changed pixels can become visual candidates.
        # Later mutations invalidate any previously captured follow-up image.
        if action.risk_class is not RiskClass.READ and action.tool not in {
            "desktop.look",
            "desktop.elements",
            "desktop.windows",
        }:
            self.s.visual_views.clear()
            if action.tool != "desktop.drag":
                self.s.visual_drags.clear()
        if (
            action.tool == "desktop.drag"
            and rec.ok
            and not rec.verified
            and isinstance(outcome.data, dict)
            and outcome.data.get("stroke_progress") == "changed"
            and self.s.drag_target is not None
            and self.s.drag_rect is not None
        ):
            self.s.visual_drags[rec.action_id] = (self.s.drag_target, self.s.drag_rect)
        if action.tool == TOOL_LOOK and rec.ok and isinstance(outcome.data, dict):
            shot_id = outcome.data.get("shot_id")
            shot = info = None
            if self.d.desktop is not None and isinstance(shot_id, str):
                with contextlib.suppress(ToolError):
                    shot, info = self.d.desktop.shot(shot_id)
            if shot is not None and info is not None:
                covered = {
                    key
                    for key, (target, rect) in self.s.visual_drags.items()
                    if _visual_covers_stroke(shot, outcome.data.get("window"), target, rect, info)
                }
                if covered:
                    self.s.visual_views[shot_id] = covered
        if action.tool == "desktop.act" and self.d.desktop is not None:
            evidence = self.d.desktop.recovery_evidence
            if evidence and (
                (evidence[0] == "takeover" and not rec.ok)
                or (evidence[0] == "success" and rec.ok and rec.verified)
            ):
                rec = rec.model_copy(update={"desktop_recovery": evidence})
        if (
            action.tool == "window.action"
            and rec.ok
            and rec.verified
            and isinstance(outcome.data, dict)
        ):
            resolved = outcome.data.get("resolved_app")
            if resolved in {"notepad", "calc"}:
                rec = rec.model_copy(update={"window_resolved_app": resolved})
        if rec.ok and rec.verified and isinstance(outcome.data, dict):
            key = {"browser.download": "path", "files.archive": "source"}.get(action.tool)
            path = outcome.data.get(key) if key else None
            digest = outcome.data.get("sha256")
            if (
                isinstance(path, str)
                and path
                and isinstance(digest, str)
                and re.fullmatch(r"[0-9a-f]{64}", digest)
            ):
                fingerprint = hashlib.sha256((path + "\0" + digest).encode()).hexdigest()
                rec = rec.model_copy(update={"artifact_fingerprint": fingerprint})
        self._emit(
            EventKind.TOOL_RESULT,
            {
                "tool": action.tool,
                "ok": outcome.ok,
                "verified": rec.verified,
                "error_kind": rec.error_kind,
                **(
                    {"permission": outcome.data["permission"]}
                    if action.tool == "desktop.use"
                    and outcome.ok
                    and isinstance(outcome.data, dict)
                    and outcome.data.get("permission") in {"click_only_window", "full_program"}
                    else {}
                ),
                **(
                    {"stroke_progress": outcome.data["stroke_progress"]}
                    if action.tool == "desktop.drag"
                    and isinstance(outcome.data, dict)
                    and isinstance(outcome.data.get("stroke_progress"), str)
                    and outcome.data["stroke_progress"] in {"changed", "unchanged", "unknown"}
                    else {}
                ),
                "action_timings": self._action_timings.copy(),
                **(
                    {"launch_timings": take_launch_timings(self.d.registry)}
                    if action.tool == "app.launch"
                    else {}
                ),
                **(
                    {"window_diagnostic": code}
                    if action.tool == "window.action"
                    and outcome.error is not None
                    and (
                        code := next(
                            (
                                name
                                for name in (
                                    "hook_unavailable",
                                    "hook_post_failed",
                                    "hook_timeout",
                                    "no_transition",
                                    "transition_expired",
                                    "candidate_validation_failed",
                                )
                                if f"({name})" in outcome.error.message
                            ),
                            None,
                        )
                    )
                    is not None
                    else {}
                ),
                "truncated": outcome.truncated,
                **(
                    {"desktop_timings": self.d.desktop.timings.copy()}
                    if action.tool.startswith("desktop.") and self.d.desktop is not None
                    else {}
                ),
            },
            self.s.op_id,
        )
        self._action_timings.clear()
        if self.d.desktop is not None:
            self.d.desktop.timings.clear()  # Automatic retries do not create a new proposal.
        self._emit(
            EventKind.OBSERVATION,
            {
                "observation_id": self.s.obs_id,
                "untrusted": outcome.untrusted,
                "chars": len(self.s.obs_text),
            },
            self.s.op_id,
        )
        if action.tool == TOOL_SAY:
            spoken = bool(outcome.ok and outcome.data.get("spoken"))
            trace_dialog(
                self.d.trace,
                "said",
                self.s.op_id,
                chars=len(str(action.args.get("text", ""))),
                spoken=int(spoken),
            )
        key = recovery.action_key(action.tool, action.canonical_args())
        if self.s.source == "fast_path" and action.risk_class is not RiskClass.READ:
            self.s.fast_effects.add(self._effect_key(action))
        ledger = state.get("failures", {})
        if rec.ok:
            ledger = recovery.note_success(ledger, key)
        else:
            ledger = recovery.note_failure(ledger, key, rec.error_kind or "unknown")
        ledger = self._note_desktop(action.tool, key, outcome, ledger)
        return {
            "steps": [*state.get("steps", []), rec.model_dump(mode="json")],
            "failures": ledger,
            "untrusted_seen": state.get("untrusted_seen", False) or outcome.untrusted,
            "next_node": "assess",
        }

    def _note_desktop(
        self, tool: str, key: str, outcome: ToolOutcome, ledger: recovery.Ledger
    ) -> recovery.Ledger:
        """Track what the window shows. A changed view gives desktop actions a fresh start."""
        s = self.s
        if outcome.ok and tool in _DESKTOP_ACTIONS:
            s.desktop_refusals.clear()
        if tool in _DESKTOP_ACTIONS:
            s.desktop_keys.add(key)
            window = _window_of(outcome)  # only a view of the SAME window was acted on
            s.views = {
                v: (d, a or (outcome.ok and (not window or v.split("|", 1)[0] == window)))
                for v, (d, a) in s.views.items()
            }
        if not (outcome.ok and tool in _DESKTOP_VIEWS):
            return ledger
        view, digest = _view_digest(outcome, self.d.images)
        previous = s.views.get(view)
        if previous is not None and previous[0] == digest:
            s.still += 1 if previous[1] else 0
        elif previous is not None:  # the same view shows something else now: real progress
            s.desktop_refusals.clear()
            s.still = 0
            wid = view.split("|", 1)[0]
            win_state = self.d.desktop._wins.get(wid) if self.d.desktop and wid else None
            window = win_state.win if win_state else None
            identity = (
                (window.hwnd, window.pid, window.image, window.class_name) if window else None
            )
            if s.failed_target and s.failed_target[1] == wid and s.failed_target[0] == identity:
                s.failed_target = None
                s.failed_target_count = 0
            ledger = {k: v for k, v in ledger.items() if k not in s.desktop_keys}
            s.desktop_keys.clear()
        s.views[view] = (digest, False)
        return ledger

    def _picture_message(self, outcome: ToolOutcome) -> HumanMessage | None:
        header = picture_header(outcome.data) if outcome.ok and outcome.tool == TOOL_LOOK else None
        images = self.d.images
        if header is None or images is None or images.get(header[0]) is None:
            return None
        return HumanMessage(content=header[1])

    @_guarded
    def assess(self, state: AgentState) -> Update:
        action, outcome = self.s.action, self.s.outcome
        assert action is not None and outcome is not None
        retry_key = f"{action.tool}:{action.fingerprint()[:16]}"
        idempotent = action.risk_class is RiskClass.READ  # modify/dangerous go back to the model
        if (
            idempotent
            and self.s.attempt == 0
            and recovery.retry_tool(outcome, self.d.budgets, retry_key).retry
        ):
            self.s.attempt += 1
            return {"next_node": "gate"}
        rec = steps_of(state)[-1]
        messages = supersede_listings(list(state["messages"]), outcome)
        if self.s.call_id:
            messages.append(ToolMessage(content=self.s.obs_text, tool_call_id=self.s.call_id))
            if (picture := self._picture_message(outcome)) is not None:
                messages.append(picture)
        looping = False
        if action.tool == "desktop.click" and not outcome.ok:
            looping = self._failed_click(messages, rec.error_kind in {"not_found", "transient"})
        elif action.tool == "desktop.click" and outcome.ok:
            self.s.failed_target = None
            self.s.failed_target_count = 0
        key = recovery.action_key(action.tool, action.canonical_args())
        if self.s.source == "model" and recovery.is_blocked(
            ledger := state.get("failures", {}), key, self._retries
        ):
            note = recovery.block_note(ledger, key)
            messages.append(HumanMessage(content=note))
            self._emit_recovery("action_blocked", action.tool, recovery.failure_count(ledger, key))
        upd: Update = {"messages": messages, **self._assess(state, rec.ok, rec.error_kind)}
        self.d.tiers.assess_stage(action.tool, rec.ok, rec.verified)
        if self.d.desktop_stop or _stopped_by_user(outcome):
            upd.update(next_node="verify", stop_reason=STOPPED_BY_USER)
            return upd
        if action.tool == "desktop.drag" and outcome.ok:
            self.s.drag_refusal = None
        if action.tool == "desktop.drag" and outcome.ok and self.s.drag_target is not None:
            history = self.s.drag_history
            index = next(
                (
                    i
                    for i, (target, _) in enumerate(history)
                    if self._same_drag(target, self.s.drag_target)
                ),
                None,
            )
            anchor, count = history.pop(index) if index is not None else (self.s.drag_target, 0)
            if outcome.data.get("stroke_progress") != "changed":
                count += 1
                history.append((anchor, count))
                del history[:-16]
                if count >= 3:
                    upd.update(
                        next_node="verify",
                        stop_reason=recovery.REPEATED_FAILURE,
                        final_text=(
                            "Повторные штрихи не дали подтверждённого результата."
                            if self.d.settings.language == "ru"
                            else "Repeated strokes did not establish progress."
                        ),
                    )
                    return upd
        if looping:
            upd.update(next_node="verify", stop_reason=NO_VISIBLE_CHANGE)
            return upd
        if self.s.still >= MAX_STILL_VIEWS:
            upd.update(
                next_node="verify", stop_reason=NO_VISIBLE_CHANGE, final_text=_NO_CHANGE_TEXT
            )
            return upd
        if (
            self.s.source == "fast_path"
            and action.tool == "math.calculate"
            and rec.ok
            and rec.verified
            and isinstance(outcome.data, dict)
        ):
            upd["final_text"] = str(outcome.data["result"])
        why = f"step {action.tool} " + ("failed" if not rec.ok else "not verified")
        if (
            self.s.source == "fast_path"
            and not (rec.ok and rec.verified)
            and rec.error_kind != "permission"
            and action.tool not in {"files.create_folder", "files.create_file", "files.delete"}
            and _close_attention(action, outcome) is None
        ):
            check = self.d.budgets.check_step()
            if not check.ok:
                raise RunStop(check.stop_reason or "budget_exhausted:steps")
            self.s.next_fast_action = None
            upd["untrusted_seen"] = True
            history = []
            for step in steps_of(state):
                status = (
                    "verified"
                    if step.ok and step.verified
                    else ("unverified" if step.ok else "failed")
                )
                detail = f" ({step.error_kind})" if step.error_kind else ""
                if step.tool in {"device.volume", "device.brightness"}:
                    level = step.args.get("level")
                    if type(level) is int and 0 <= level <= 100:
                        detail += f" level={level}"
                history.append(f"{step.tool}: {status}{detail}")
            upd["messages"] = [
                *messages,
                HumanMessage(
                    content=(
                        "The automatic path could not be completed. Actions already attempted: "
                        + ", ".join(history)
                        + ". Check the current state before continuing. "
                        "Do not repeat an action whose "
                        "effect is uncertain without first verifying it.\n"
                        + render_observation(
                            outcome.model_copy(update={"untrusted": True}), self.s.obs_id or "fast"
                        )
                    )
                ),
            ]
            upd["next_node"] = "plan"
            return upd
        return self._after(state, upd, rec.ok and rec.verified, why)

    @staticmethod
    def verify(state: AgentState) -> Update:
        steps = steps_of(state)
        outcome = decide_outcome(
            steps,
            state.get("finish_success"),
            state.get("hard_error", False),
            goal=state.get("goal", ""),
        )
        if state.get("stop_reason") == STOPPED_BY_USER:
            outcome = (
                Outcome.PARTIAL if any(s.ok for s in evidence_steps(steps)) else Outcome.FAILED
            )
        upd: Update = {}
        if state.get("finish_success") and outcome is not Outcome.COMPLETED:
            upd["speech"] = ""  # never speak a success the checks did not confirm
        return {
            **upd,
            "outcome": outcome.value,
            "stop_reason": state.get("stop_reason") or "finished",
            "next_node": "report",
        }

    def report(self, state: AgentState) -> Update:
        d = self.d
        steps = steps_of(state)
        outcome = Outcome(state["outcome"])
        stop_reason = state["stop_reason"]
        cache_status = self._maybe_store(state, steps, outcome)
        text = state.get("final_text") or default_summary(
            outcome, stop_reason, steps, d.settings.language
        )
        used = d.budgets.snapshot()["used"]
        d.trace.finish(
            outcome,
            stop_reason,
            steps=len(steps),
            model_calls=used["model_calls"],
            tokens=used["tokens"],
            cache=cache_status,
            tier=d.tiers.tier.value,
            failures=state.get("failures", {}),
            **(
                {
                    "visual_verification": [
                        {"action_id": s.action_id, "shot_id": s.visual_shot_id}
                        for s in steps
                        if s.visual_verified
                    ][:100]
                }
                if any(s.visual_verified for s in steps)
                else {}
            ),
        )
        upd: Update = {"final_text": text, "cache_status": cache_status}
        if outcome is Outcome.COMPLETED:
            done = [PlanItem(text=p.text, status="done") for p in plan_of(state)]
            upd["plan"] = [p.model_dump() for p in done]
        return upd

    def _maybe_store(self, state: AgentState, steps: list[StepRecord], outcome: Outcome) -> str:
        """Store a recipe only for a completed, model-driven run; cache.store re-checks safety."""
        status = state.get("cache_status", "disabled")
        cache = self.d.cache
        if (
            cache is None
            or _history_dependent(self.d, state["goal"])
            or state.get("route") != "model"
            or outcome is not Outcome.COMPLETED
            or not steps
            or any(s.source != "model" or s.tool in DIALOG_TOOLS for s in steps)
            or any(s.tool.startswith("desktop.") for s in steps)  # refs and marks are one-time
            or state.get("questions_asked", 0) > 0  # the answers are not part of the goal
            # Content was read: the answer depends on data a replay would not show again.
            or state.get("untrusted_seen", False)
        ):
            return status
        candidates = [
            CandidateStep(
                tool=s.tool,
                args=s.args,
                risk_class=s.risk,
                ok=s.ok,
                verified=s.verified,
                tainted=s.tainted,
            )
            for s in steps
        ]
        context = context_fingerprint(self.d.settings, self.d.registry.version())
        recipe = cache.store(state["goal"], context, candidates)
        if recipe is None:
            return status
        self._emit(EventKind.CACHE_STORED, {"key": recipe.key[:12], "steps": len(recipe.steps)})
        return "stored"


def _history_dependent(deps: RunDeps, goal: str) -> bool:
    """A goal that points back at session history must not be cached or replayed."""
    return bool(deps.history) and has_back_reference(goal)


def initial_messages(deps: RunDeps, goal: str) -> list[BaseMessage]:
    messages: list[BaseMessage] = [
        SystemMessage(
            content=system_prompt(
                deps.settings.language,
                deps.settings,
                dialog=deps.user is not None,
                desktop=any(t.startswith("desktop.") for t in deps.registry.tool_risks()),
            )
        )
    ]
    if deps.history:
        messages.append(HumanMessage(content=deps.history))
    messages.append(HumanMessage(content=goal))
    return messages


def initial_state(deps: RunDeps, goal: str) -> AgentState:
    return {
        "run_id": deps.run_id,
        "goal": goal,
        "plan": [],
        "messages": initial_messages(deps, goal),
        "steps": [],
        "untrusted_seen": False,
        "consecutive_failures": 0,
        "failures": {},
        "consecutive_denials": 0,
        "consecutive_user_denials": 0,
        "reminded": False,
        "cache_key": None,
        "cache_status": "disabled" if deps.cache is None else "miss",
        "finish_success": None,
        "hard_error": False,
        "next_node": "route",
    }


def _next_node(state: AgentState) -> str:
    return state["next_node"]


def build_graph(deps: RunDeps) -> CompiledStateGraph:
    nodes = AgentNodes(deps)
    graph = StateGraph(AgentState)
    for name in (*_NODES, "verify", "report"):
        graph.add_node(name, getattr(nodes, name))
    graph.set_entry_point("route")
    targets = [*_NODES, "verify"]
    for name in _NODES:
        graph.add_conditional_edges(name, _next_node, targets)
    graph.add_edge("verify", "report")
    graph.add_edge("report", END)
    return graph.compile(checkpointer=InMemorySaver())
