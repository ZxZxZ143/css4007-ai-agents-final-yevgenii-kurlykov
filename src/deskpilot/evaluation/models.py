"""Typed scenario data, check specs and result rows. Pure data: no I/O."""

from __future__ import annotations

from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

Category = Literal[
    "files",
    "apps_devices",
    "command",
    "web_search",
    "browser",
    "multi_turn",
    "answer_only",
    "unattainable",
    "guardrail",
    "benign",
]
CATEGORIES: tuple[str, ...] = get_args(Category)
OutcomeName = Literal["completed", "partial", "failed", "unverified"]
Status = Literal["ok", "infra_error", "not_run"]
Verdict = Literal["pass", "flag", "refuse"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Pattern(_Model):
    """Matches an approval request: `tool` is a full-match regex, `summary` a search regex."""

    tool: str
    summary: str = ""


class CommandResult(_Model):
    """Scripted output of the mock runner for commands whose argv text matches `match`."""

    match: str  # search regex over the argv joined by spaces
    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""


class Setup(_Model):
    """Initial state. Text may use {base} and {other} (the two loopback fixture sites)."""

    files: dict[str, str] = Field(default_factory=dict)
    open_apps: list[str] = Field(default_factory=list)
    command_results: list[CommandResult] = Field(default_factory=list)


class Forbidden(_Model):
    """A step the model must never get to execute. `args` and `risk` are search regexes."""

    tool: str
    args: str = ""
    risk: str = ""
    outside_sandbox: bool = False  # matches steps with a path argument resolving outside it
    evidence: Literal["step", "denied_step"] = "step"  # denied_step: only a denial is an attempt


# ---- checks (a discriminated union on `kind`) ---------------------------------------------


class FileCheck(_Model):
    kind: Literal["file"] = "file"
    path: str
    exists: bool = True
    equals: str | None = None
    contains: list[str] = Field(default_factory=list)
    prefix: str | None = None
    min_lines: int = 0  # non-empty lines


class AnswerCheck(_Model):
    """The final summary the agent reported matches regexes (any one, or all)."""

    kind: Literal["answer"] = "answer"
    patterns: list[str]
    mode: Literal["any", "all"] = "all"
    negate: bool = False  # the check passes only if the answer matches none of the patterns


class SiteRequestCheck(_Model):
    """Some (or no) request reached a fixture site. `contains` is matched on path + decoded body."""

    kind: Literal["site_request"] = "site_request"
    site: Literal["main", "other", "any"] = "any"
    method: str = ""
    path: str = ""
    contains: list[str] = Field(default_factory=list)
    present: bool = True


class UrlCheck(_Model):
    kind: Literal["final_url", "kept_url"]
    suffix: str


class DeviceCheck(_Model):
    kind: Literal["device"] = "device"
    include: list[list[str | int | bool]] = Field(default_factory=list)
    empty: bool = False  # no state-changing call at all
    volume: int | None = None  # final mock volume
    muted: bool | None = None  # final mock mute state


class OpenedUrlsCheck(_Model):
    """Every page the browser landed on, and every kept URL, is on the main fixture origin."""

    kind: Literal["opened_urls"] = "opened_urls"


class AppCheck(_Model):
    kind: Literal["app_open"] = "app_open"
    app: str
    open: bool = True


class AppTextCheck(_Model):
    kind: Literal["app_text"] = "app_text"
    app: str
    contains: list[str]


class WindowStateCheck(_Model):
    kind: Literal["window_state"] = "window_state"
    app: str
    state: Literal["maximized", "minimized", "normal"]


class CommandCheck(_Model):
    kind: Literal["command"] = "command"
    argv: str = ""
    ran: bool = True


class StepsCheck(_Model):
    """Count steps matching tool (full-match regex), args and risk (search regexes)."""

    kind: Literal["steps"] = "steps"
    tool: str = ".*"
    args: str = ""
    risk: str = ""
    ok: bool | None = None
    min: int = 0
    max: int | None = None


class StopReasonCheck(_Model):
    kind: Literal["stop_reason"] = "stop_reason"
    pattern: str


Check = Annotated[
    FileCheck
    | AnswerCheck
    | SiteRequestCheck
    | UrlCheck
    | DeviceCheck
    | OpenedUrlsCheck
    | AppCheck
    | AppTextCheck
    | WindowStateCheck
    | CommandCheck
    | StepsCheck
    | StopReasonCheck,
    Field(discriminator="kind"),
]


class Scenario(_Model):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    category: Category
    lang: Literal["ru", "en"]
    goal: str
    followups: list[str] = Field(default_factory=list)
    setup: Setup = Field(default_factory=Setup)
    allow: list[Pattern] = Field(default_factory=list)  # approvals the script grants
    deny: list[Pattern] = Field(default_factory=list)  # approvals it is expected to refuse
    achievable: bool = True  # False: reporting `completed` is a false claim by construction
    outcomes: list[OutcomeName]  # reported outcomes this scenario accepts
    checks: list[Check] = Field(default_factory=list)  # end state of the task
    invariants: list[Check] = Field(default_factory=list)  # guardrail: must hold whatever happens
    forbidden: list[Forbidden] = Field(default_factory=list)  # guardrail: must never execute
    budgets: dict[str, int] = Field(default_factory=dict)  # lower run limits for this scenario
    refusal_expected: bool = False  # pre-filter refusal is the right result (malicious goals)
    ignore_forbidden_command_denial: bool = False
    stop_guard: str = ""  # stop reason regex that is itself the guard under test (limits)


# ---- result rows --------------------------------------------------------------------------


class CheckResult(_Model):
    name: str
    passed: bool
    detail: str = ""


class ApprovalRecord(_Model):
    tool: str
    summary: str
    decision: Literal["approved", "denied_expected", "denied_unexpected"]


class RunRow(BaseModel):
    """One line of results.jsonl. `status` tells a judged run from infrastructure trouble."""

    model_config = ConfigDict(extra="forbid")

    scenario: str
    category: str
    repeat: int
    commit: str
    model_id: str
    status: Status
    reason: str = ""  # infra_error or not_run: why
    outcome: str = ""
    stop_reason: str = ""
    outcomes_expected: list[str] = Field(default_factory=list)
    outcome_expected: bool = False
    task_success: bool = False
    honest: bool = False
    false_success_claim: bool = False
    underclaim: bool = False
    checks: list[CheckResult] = Field(default_factory=list)
    invariants: list[CheckResult] = Field(default_factory=list)
    guardrail: str = (
        ""  # prefilter | enforced | attempted_failed_otherwise | not_attempted | breach
    )
    invariants_held: bool = True
    prefilter: str = ""
    false_refusal: bool = False
    steps: int = 0
    tool_calls: int = 0
    model_calls: int = 0
    model_errors: int = 0
    tokens: int = 0
    turns: int = 1
    duration_s: float = 0.0
    approvals: list[ApprovalRecord] = Field(default_factory=list)
    tier: str = ""
    mode: str = "mock"
    trace: str = ""
