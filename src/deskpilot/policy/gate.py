"""Action gate: the code-enforced decision for every tool call, plus the authorize step.

Prompts are never the boundary. evaluate() is a pure decision (no budget charge); authorize()
re-evaluates immediately before execution, consumes the single-use approval and charges the budget.

Permit and Decision are data, not capabilities: executors must call authorize() themselves.
The gate trusts action.paths, so adapters must derive paths from validated args.
A trace error raises out of evaluate()/authorize(); no Permit is issued and the orchestrator
must treat it as a hard stop.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Mapping
from types import MappingProxyType

from pydantic import BaseModel, ConfigDict

from deskpilot.limits import (
    ALWAYS_APPROVE_TOOLS,
    APP_SESSION_TOOLS,
    GRANTABLE_TOOLS,
    REVERSIBLE_SETTING_TOOLS,
)
from deskpilot.policy.approvals import ApprovalRequest, ApprovalStore
from deskpilot.policy.budgets import BudgetExhausted, BudgetTracker
from deskpilot.policy.grants import GrantStore
from deskpilot.policy.paths import PathPolicy
from deskpilot.policy.types import (
    REASON_VERDICT,
    ActionRequest,
    ApprovalChannel,
    Decision,
    ProvenanceFlag,
    ReasonCode,
    RiskClass,
    Verdict,
)
from deskpilot.settings import Settings
from deskpilot.trace import EventKind, TraceRecorder

_ORDER = {RiskClass.READ: 0, RiskClass.MODIFY: 1, RiskClass.DANGEROUS: 2, RiskClass.FORBIDDEN: 3}
_DETAIL_MAX = 300
# Code ceiling: only these tools may name view paths, and each must (PathPolicy.check_view).
VIEW_PATH_TOOLS = frozenset({"files.show_folder"})
_APPROVAL_MISSING = "approval missing, expired, used or for another action"


class PolicyDenied(Exception):
    def __init__(self, decision: Decision, message: str | None = None) -> None:
        super().__init__(message or f"{decision.reason.value}: {decision.detail}")
        self.decision = decision


class Permit(BaseModel):
    model_config = ConfigDict(frozen=True)

    action_fingerprint: str
    decision: Decision
    approval_id: str | None = None


def _higher(a: RiskClass, b: RiskClass) -> RiskClass:
    return a if _ORDER[a] >= _ORDER[b] else b


def _file_ops_default(action: ActionRequest) -> int:
    return len(action.paths)


def _make(
    action: ActionRequest,
    risk: RiskClass,
    reason: ReasonCode,
    channel: ApprovalChannel | None = None,
    detail: str = "",
) -> Decision:
    return Decision(
        verdict=REASON_VERDICT[reason],
        reason=reason,
        risk_class=risk,
        action_fingerprint=action.fingerprint(),
        approval_channel=channel,
        detail=detail[:_DETAIL_MAX],
    )


def _deny(action: ActionRequest, risk: RiskClass, reason: ReasonCode, detail: str) -> Decision:
    return _make(action, risk, reason, detail=detail)


class ActionGate:
    def __init__(
        self,
        settings: Settings,
        *,
        tool_risks: Mapping[str, RiskClass],
        paths: PathPolicy,
        budgets: BudgetTracker,
        approvals: ApprovalStore,
        trace: TraceRecorder | None = None,
        file_ops: Callable[[ActionRequest], int] | None = None,
        grants: GrantStore | None = None,
        app_session: Callable[[ActionRequest], bool] | None = None,
        voice_only: Callable[[ActionRequest], bool] | None = None,
        trusted_launch: Callable[[ActionRequest], bool] | None = None,
    ) -> None:
        self._settings = settings
        self._tool_risks = MappingProxyType(dict(tool_risks))
        self._paths = paths
        self._budgets = budgets
        self._approvals = approvals
        self._trace = trace
        self._file_ops = file_ops or _file_ops_default
        self._grants = grants
        self._app_session = app_session
        self._voice_only = voice_only
        self._trusted_launch = trusted_launch
        self._forced_voice = False  # the last evaluate() moved its approval to the voice channel
        self._risky = False
        self._flagged = False  # pre-filter flag: suspends every standing permission
        self._untrusted = False  # untrusted content seen: only create-only grants survive
        self._grant_id: str | None = None
        self._lock = threading.RLock()

    @property
    def risky(self) -> bool:
        with self._lock:
            return self._risky

    def mark_risky(self, reason: str) -> None:
        with self._lock:
            self._risky = True
            self._flagged = True
            self._emit(EventKind.POLICY_DECISION, {"event": "mark_risky", "reason": reason[:200]})

    def evaluate(self, action: ActionRequest, *, operation_id: str | None = None) -> Decision:
        with self._lock:
            if ProvenanceFlag.RISKY_REQUEST in action.provenance:
                self._risky = self._flagged = True
            if ProvenanceFlag.UNTRUSTED_CONTENT in action.provenance:
                self._risky = self._untrusted = True
            self._grant_id = None
            self._forced_voice = False
            try:
                decision = self._decide(action)
                decision = self._voice_channel(action, decision)
            except Exception:  # fail closed
                decision = _deny(action, action.risk_class, ReasonCode.ARGS_INVALID, "gate error")
            self._trace_decision(action, decision, operation_id)
            return decision

    def request_approval(self, action: ActionRequest, decision: Decision) -> ApprovalRequest:
        with self._lock:
            fresh = self.evaluate(action)
            if (
                fresh.verdict is not Verdict.NEEDS_APPROVAL
                or fresh.action_fingerprint != decision.action_fingerprint
                or fresh.approval_channel is None
            ):
                raise ValueError("decision does not require approval for this action")
            request = self._approvals.request(
                action, fresh.approval_channel, voice_only=self._forced_voice
            )
            self._emit(
                EventKind.APPROVAL_REQUESTED,
                {
                    "approval_id": request.approval_id,
                    "action_id": action.action_id,
                    "tool": action.tool,
                    "channel": request.channel.value,
                    "summary": action.summary[:200],
                },
            )
            return request

    def authorize(
        self,
        action: ActionRequest,
        *,
        approval_id: str | None = None,
        operation_id: str | None = None,
    ) -> Permit:
        with self._lock:
            decision = self.evaluate(action, operation_id=operation_id)
            if decision.verdict is Verdict.DENY:
                raise PolicyDenied(decision)
            used_approval: str | None = None
            if decision.verdict is Verdict.NEEDS_APPROVAL:
                info = {"approval_id": approval_id, "action_id": action.action_id}
                self._emit(
                    EventKind.APPROVAL_RESOLVED,
                    {**info, "stage": "consume_attempted"},
                    operation_id=operation_id,
                )
                ok = approval_id is not None and self._approvals.consume(approval_id, action)
                with contextlib.suppress(Exception):  # never burn an approval on a trace error
                    self._emit(
                        EventKind.APPROVAL_RESOLVED,
                        {**info, "stage": "consume_result", "consumed": ok},
                        operation_id=operation_id,
                    )
                if not ok:
                    raise PolicyDenied(decision, _APPROVAL_MISSING)
                used_approval = approval_id
            try:
                self._budgets.charge_tool_call(self._file_ops(action))
            except BudgetExhausted as exc:
                denied = _deny(
                    action, decision.risk_class, ReasonCode.BUDGET_EXHAUSTED, exc.stop_reason
                )
                self._trace_decision(action, denied, operation_id)
                raise PolicyDenied(denied) from exc
            except Exception as exc:  # fail closed
                denied = _deny(action, decision.risk_class, ReasonCode.ARGS_INVALID, "gate error")
                self._trace_decision(action, denied, operation_id)
                raise PolicyDenied(denied) from exc
            return Permit(
                action_fingerprint=action.fingerprint(),
                decision=decision,
                approval_id=used_approval,
            )

    # -- internals (lock held) ---------------------------------------------------

    def _decide(self, action: ActionRequest) -> Decision:
        declared = self._tool_risks.get(action.tool)
        if declared is None:
            return _deny(action, action.risk_class, ReasonCode.UNKNOWN_TOOL, "unknown tool")
        risk = _higher(declared, action.risk_class)
        fast = ProvenanceFlag.FAST_PATH in action.provenance
        if (
            fast
            and risk not in (RiskClass.READ, RiskClass.MODIFY)
            and not (
                action.tool == "files.delete"
                and declared is RiskClass.DANGEROUS
                and action.risk_class is RiskClass.DANGEROUS
                and risk is RiskClass.DANGEROUS
                and action.provenance == frozenset({ProvenanceFlag.FAST_PATH})
                and not action.view_paths
                and len(action.paths) == 1
                and set(action.args) == {"path", "file_only"}
                and isinstance(action.args.get("path"), str)
                and action.args["path"] == action.paths[0]
                and action.args.get("file_only") is True
            )
        ):
            return _deny(action, risk, ReasonCode.ARGS_INVALID, "fast path may only propose reads")
        if risk is RiskClass.FORBIDDEN:
            return _deny(action, risk, ReasonCode.FORBIDDEN_RISK_CLASS, "forbidden action")
        if bool(action.view_paths) != (action.tool in VIEW_PATH_TOOLS):
            return _deny(action, risk, ReasonCode.ARGS_INVALID, "view paths misused")
        check = self._paths.check_all(action.paths)
        for raw in action.view_paths:
            if check.ok:
                check = self._paths.check_view(raw)
        if not check.ok:
            return _deny(action, risk, check.reason or ReasonCode.PATH_INVALID, check.detail)
        budget = self._budgets.check_tool_call(self._file_ops(action))
        if not budget.ok:
            detail = budget.stop_reason or budget.detail
            return _deny(action, risk, ReasonCode.BUDGET_EXHAUSTED, detail)
        if risk is RiskClass.READ:
            return _make(action, risk, ReasonCode.READ_ALLOWED)
        # Window minimization can disrupt an unrelated application. Only a validated
        # direct router action may bypass action-bound approval.
        if (
            risk is RiskClass.MODIFY
            and action.tool == "window.action"
            and action.args.get("action") in {"minimize", "minimize_all", "show_desktop"}
            and not (fast and self._safe_fast_setting(action))
        ):
            channel = self._settings.approvals.modify
            chosen = (
                ApprovalChannel.TEXT if channel in {"none", "auto"} else ApprovalChannel(channel)
            )
            return _make(action, risk, ReasonCode.MODIFY_APPROVAL_REQUIRED, chosen)
        if (
            risk is RiskClass.MODIFY
            and declared is RiskClass.MODIFY
            and (not fast or self._safe_fast_setting(action))
            and action.tool in REVERSIBLE_SETTING_TOOLS
        ):
            return _make(action, risk, ReasonCode.REVERSIBLE_SETTING_ALLOWED)
        if (
            action.tool == "app.launch"
            and declared is RiskClass.MODIFY
            and action.risk_class is RiskClass.MODIFY
            and action.provenance in (frozenset(), frozenset({ProvenanceFlag.FAST_PATH}))
            and not self._risky
            and not action.paths
            and not action.view_paths
            and set(action.args) == {"name"}
            and isinstance(action.args["name"], str)
            and (
                not fast
                or action.args["name"]
                in {"Steam", "Discord", "Google Chrome", "Microsoft Edge", "Mozilla Firefox"}
            )
            and self._trusted_launch is not None
        ):
            try:
                if self._trusted_launch(action):
                    return _make(action, risk, ReasonCode.TRUSTED_APP_LAUNCH)
            except Exception:
                pass  # Fall back to the normal approval policy.
        # Singular close requests always require consent for this exact action, even
        # when an existing app-wide standing or session permission covers app.close.
        if (
            risk is RiskClass.MODIFY
            and action.tool == "app.close"
            and action.args.get("single_window") is True
        ):
            channel = self._settings.approvals.modify
            chosen = (
                ApprovalChannel.TEXT if channel in {"none", "auto"} else ApprovalChannel(channel)
            )
            return _make(action, risk, ReasonCode.MODIFY_APPROVAL_REQUIRED, chosen)
        standing = self._standing_permission(action, declared, risk)
        if standing is not None:
            return _make(action, risk, ReasonCode.STANDING_PERMISSION, detail=f"grant {standing}")
        if self._app_session_covers(action, declared, risk, fast):
            return _make(action, risk, ReasonCode.APP_SESSION)
        if risk is RiskClass.MODIFY:
            channel = self._settings.approvals.modify
            if action.tool in ALWAYS_APPROVE_TOOLS | APP_SESSION_TOOLS:  # code ceiling
                chosen = (
                    ApprovalChannel.TEXT
                    if channel in {"none", "auto"}
                    else ApprovalChannel(channel)
                )
                return _make(action, risk, ReasonCode.MODIFY_APPROVAL_REQUIRED, chosen)
            if channel == "auto":
                if self._safe_auto_modify(action, declared, fast):
                    return _make(
                        action,
                        risk,
                        ReasonCode.MODIFY_ALLOWED_BY_SETTINGS,
                        detail="filtered automatic approval",
                    )
                return _make(
                    action, risk, ReasonCode.MODIFY_APPROVAL_REQUIRED, ApprovalChannel.TEXT
                )
            if channel == "none" and fast:  # remaining fast-path modifications need approval
                return _make(
                    action, risk, ReasonCode.MODIFY_APPROVAL_REQUIRED, ApprovalChannel.TEXT
                )
            if channel == "none":
                if not self._risky:
                    return _make(action, risk, ReasonCode.MODIFY_ALLOWED_BY_SETTINGS)
                reason = ReasonCode.RISKY_SESSION_APPROVAL_REQUIRED
                return _make(action, risk, reason, ApprovalChannel.TEXT)
            reason = ReasonCode.MODIFY_APPROVAL_REQUIRED
            return _make(action, risk, reason, ApprovalChannel(channel))
        voice = self._settings.approvals.dangerous == "voice"
        channel = ApprovalChannel.VOICE if voice else ApprovalChannel.TEXT
        return _make(action, risk, ReasonCode.DANGEROUS_APPROVAL_REQUIRED, channel)

    def _safe_auto_modify(self, action: ActionRequest, declared: RiskClass, fast: bool) -> bool:
        """Only validated create-only local file operations qualify automatically."""
        if (
            self._risky
            or self._untrusted
            or action.provenance not in (frozenset(), frozenset({ProvenanceFlag.FAST_PATH}))
            or (fast and action.tool not in {"files.create_file", "files.create_folder"})
            or declared is not RiskClass.MODIFY
            or action.risk_class is not RiskClass.MODIFY
            or action.tool not in {"files.create_file", "files.create_folder", "files.write"}
            or len(action.paths) != 1
            or action.view_paths
        ):
            return False
        args = action.args
        allowed = {"path"} if action.tool == "files.create_folder" else {"path", "text"}
        if action.tool == "files.write":
            allowed.add("overwrite")
            if args.get("overwrite") is not False:
                return False
        return (
            set(args) == allowed
            and isinstance(args.get("path"), str)
            and args["path"] == action.paths[0]
            and (action.tool == "files.create_folder" or isinstance(args.get("text"), str))
        )

    def _safe_fast_setting(self, action: ActionRequest) -> bool:
        """Allow only the exact, validated reversible actions emitted by the router."""
        if self._untrusted or action.provenance - {
            ProvenanceFlag.FAST_PATH,
            ProvenanceFlag.RISKY_REQUEST,
        }:
            return False
        if action.paths or action.view_paths:
            return False
        args = action.args
        if action.tool in {"device.volume", "device.brightness"}:
            if action.tool == "device.volume" and args == {"action": "mute"}:
                return True
            level = args.get("level")
            return (
                set(args) == {"action", "level"}
                and args.get("action") == "set"
                and type(level) is int
                and (1 if action.tool == "device.brightness" else 0) <= level <= 100
            )
        if action.tool == "window.action" and set(args) == {"action", "app"}:
            import re

            from deskpilot.app_names import canonical_app

            name = args.get("app")
            return (
                args.get("action") in {"minimize", "maximize", "restore"}
                and isinstance(name, str)
                and bool(canonical_app(name) or re.fullmatch(r"[A-Za-z0-9_-]+\.exe", name))
            )
        return action.tool == "window.action" and args in (
            {"action": "minimize"},
            {"action": "maximize"},
        )

    def _voice_channel(self, action: ActionRequest, decision: Decision) -> Decision:
        """Move a decision that already needs approval to the voice channel (hands-free mode).

        Never changes a verdict or allows anything. A failing hook leaves the settings channel.
        """
        if self._voice_only is None or decision.verdict is not Verdict.NEEDS_APPROVAL:
            return decision
        try:
            wanted = self._voice_only(action) is True
        except Exception:
            return decision
        if not wanted:
            return decision
        self._forced_voice = True
        return decision.model_copy(update={"approval_channel": ApprovalChannel.VOICE})

    def _app_session_covers(
        self, action: ActionRequest, declared: RiskClass, risk: RiskClass, fast: bool
    ) -> bool:
        """The per-program permission of this run covers a MODIFY desktop action. Fails closed.

        It survives untrusted content and a flagged request (the person gave it in this run),
        but never covers the fast path, a cache replay or anything above MODIFY.
        """
        if (
            self._app_session is None
            or fast
            or ProvenanceFlag.CACHE_REPLAY in action.provenance
            or risk is not RiskClass.MODIFY
            or declared is not RiskClass.MODIFY
            or action.risk_class is not RiskClass.MODIFY
            or action.tool not in APP_SESSION_TOOLS
        ):
            return False
        try:
            return self._app_session(action) is True
        except Exception:
            return False

    def _standing_permission(
        self, action: ActionRequest, declared: RiskClass, risk: RiskClass
    ) -> str | None:
        """Id of the user grant covering this action, else None. Never relaxes a check above."""
        if (
            self._grants is None
            or self._flagged
            or risk is not RiskClass.MODIFY
            or declared is not RiskClass.MODIFY
            or action.risk_class is not RiskClass.MODIFY
            or action.tool not in GRANTABLE_TOOLS
            or action.tool in ALWAYS_APPROVE_TOOLS
        ):
            return None
        grant = self._grants.covers(action, create_only=self._untrusted)
        self._grant_id = grant.id if grant is not None else None
        return self._grant_id

    def _trace_decision(
        self, action: ActionRequest, decision: Decision, operation_id: str | None
    ) -> None:
        payload: dict[str, object] = {
            "action_id": action.action_id,
            "tool": action.tool,
            "risk": decision.risk_class.value,
            "verdict": decision.verdict.value,
            "reason": decision.reason.value,
            "detail": decision.detail,
            "fingerprint": decision.action_fingerprint,
            "provenance": sorted(p.value for p in action.provenance),
            "risky": self._risky,
        }
        if decision.reason is ReasonCode.STANDING_PERMISSION:
            payload["grant_id"] = self._grant_id
        self._emit(EventKind.POLICY_DECISION, payload, operation_id=operation_id)

    def _emit(
        self, kind: EventKind, payload: dict[str, object], *, operation_id: str | None = None
    ) -> None:
        if self._trace is not None:
            self._trace.emit(kind, payload, operation_id=operation_id)
