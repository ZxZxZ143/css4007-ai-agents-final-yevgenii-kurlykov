"""Messages between the desktop UI and the agent session (transport-agnostic JSON).

Events go from Python to the UI, commands go from the UI to Python. The UI holds no policy
logic: it only shows events and sends commands. Text fields that may carry model or web
output (`text`, `report`, `summary`) are untrusted and must be rendered as plain text.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    TypeAdapter,
    model_validator,
)

from deskpilot.limits import MAX_GRANTS

GOAL_MAX = 2000
TEXT_MAX = 4000
PARTIAL_MAX = 300
QUESTION_MAX = 500
OPTIONS_MAX = 4
OPTION_MAX = 80
ANSWER_MAX = 1000

GRANT_TEXT_MAX = 1500  # one rule text: a verb and a folder of up to 1024 characters
GRANT_ITEMS_MAX = MAX_GRANTS  # a card shows every rule the store could take, never a part
REFUSED_MAX = 12

Option = Annotated[str, Field(max_length=OPTION_MAX)]


class _Msg(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# ---- events: Python -> UI ----


class Ready(_Msg):
    type: Literal["ready"] = "ready"
    version: str
    mode: Literal["mock", "real"]
    language: Literal["ru", "en"]


class RunStarted(_Msg):
    type: Literal["run_started"] = "run_started"
    run_id: str
    goal: str = Field(max_length=GOAL_MAX)


class Progress(_Msg):
    type: Literal["progress"] = "progress"
    run_id: str
    step: int = Field(ge=0)
    tool: str
    status: Literal["started", "ok", "error", "denied", "thinking"]
    text: str = Field(default="", max_length=300)


class ApprovalAsk(_Msg):
    type: Literal["approval_request"] = "approval_request"
    approval_id: str
    run_id: str
    tool: str
    summary: str = Field(max_length=TEXT_MAX)
    expires_at: str  # ISO 8601, timezone-aware
    channel: Literal["text", "voice"] = "text"
    prompt: str = Field(default="", max_length=200)  # voice only: the on-screen challenge text
    grant_offer: str = Field(default="", max_length=GRANT_TEXT_MAX)  # "always allow" rule, if any
    voice_only: bool = False  # hands-free: only the spoken code approves, the page has no button
    click_only_offer: bool = False


class CaptureBundleSelected(_Msg):
    type: Literal["capture_bundle_selected"] = "capture_bundle_selected"
    approval_id: str = Field(min_length=1)


class ClickOnlySelected(_Msg):
    type: Literal["click_only_selected"] = "click_only_selected"
    approval_id: str


class ApprovalDone(_Msg):
    type: Literal["approval_resolved"] = "approval_resolved"
    approval_id: str
    approved: bool
    reason: Literal["user", "timeout", "stopped", "closed"]


class ApprovalFallback(_Msg):
    """A spoken answer did not approve: the request now waits for the text buttons."""

    type: Literal["approval_fallback"] = "approval_fallback"
    approval_id: str
    expires_at: str
    message: str = Field(max_length=300)


class ApprovalRetry(_Msg):
    """A voice-only request heard something unclear: same action, a new code to say."""

    type: Literal["approval_retry"] = "approval_retry"
    approval_id: str
    expires_at: str
    prompt: str = Field(max_length=200)  # the on-screen challenge text with the new code
    message: str = Field(default="", max_length=300)


class QuestionAsk(_Msg):
    """The agent asks the user a question. Untrusted text: show it as plain text."""

    type: Literal["question_request"] = "question_request"
    question_id: str
    run_id: str
    question: str = Field(max_length=QUESTION_MAX)
    options: tuple[Option, ...] = Field(default=(), max_length=OPTIONS_MAX)
    expires_at: str  # ISO 8601, timezone-aware


class QuestionDone(_Msg):
    type: Literal["question_resolved"] = "question_resolved"
    question_id: str
    reason: Literal["answered", "timeout", "stopped", "closed"]


class Say(_Msg):
    """A message from the agent to the user (untrusted text)."""

    type: Literal["say"] = "say"
    run_id: str
    text: str = Field(max_length=TEXT_MAX)


class Speaking(_Msg):
    type: Literal["speaking"] = "speaking"
    active: bool


class RunOutcome(_Msg):
    type: Literal["outcome"] = "outcome"
    run_id: str
    outcome: Literal["completed", "partial", "failed", "unverified"]
    stop_reason: str
    report: str = Field(max_length=TEXT_MAX)
    speech: str = Field(default="", max_length=TEXT_MAX)  # the short spoken answer, if any
    steps: int = Field(ge=0)
    kept_urls: tuple[str, ...] = ()


class GrantConfirm(_Msg):
    """The user's own phrase would save standing permissions: show every rule, ask once."""

    type: Literal["grant_confirm"] = "grant_confirm"
    confirm_id: str
    run_id: str
    rules: tuple[Annotated[str, Field(max_length=GRANT_TEXT_MAX)], ...] = Field(
        max_length=GRANT_ITEMS_MAX
    )
    refused: tuple[Annotated[str, Field(max_length=120)], ...] = Field(
        default=(), max_length=REFUSED_MAX
    )
    has_remainder: bool = False
    expires_at: str


class GrantDone(_Msg):
    type: Literal["grant_resolved"] = "grant_resolved"
    confirm_id: str
    reason: Literal["saved", "cancelled", "timeout", "stopped", "closed"]
    count: int = Field(default=0, ge=0)  # rules saved


class NewDialog(_Msg):
    """The session really started a new dialog: only now may the page clear its history."""

    type: Literal["new_dialog"] = "new_dialog"


class UiError(_Msg):
    type: Literal["error"] = "error"
    message: str = Field(max_length=500)
    ends_run: bool = False  # True only when the run really ended: the page resets its run state


class VoiceReady(_Msg):
    type: Literal["voice_ready"] = "voice_ready"
    auto_submit: bool


class WakeState(_Msg):
    """Whether the island listens for the wake phrase. `enabled` is the saved setting."""

    type: Literal["wake_state"] = "wake_state"
    state: Literal["off", "loading", "waiting", "listening", "error", "unavailable"]
    enabled: bool
    phrase: str = Field(default="", max_length=100)
    message: str = Field(default="", max_length=200)


class VoiceState(_Msg):
    type: Literal["voice_state"] = "voice_state"
    state: Literal["loading", "listening", "transcribing", "idle"]
    purpose: Literal["goal", "approval"] = "goal"
    message: str = Field(default="", max_length=200)


class VoicePartial(_Msg):
    """Live text while listening: untrusted, bounded and throttled by the controller."""

    type: Literal["voice_partial"] = "voice_partial"
    text: str = Field(max_length=PARTIAL_MAX)


class VoiceFinal(_Msg):
    """The final transcript (untrusted text). `submitted`: it was sent as a goal already."""

    type: Literal["voice_final"] = "voice_final"
    purpose: Literal["goal", "approval"]
    text: str = Field(max_length=GOAL_MAX)
    submitted: bool = False


MODEL_ID_PATTERN = r"^[A-Za-z0-9._:/\-]{1,100}$"


class SettingsValues(_Msg):
    """The editable settings. Python validates them again with the real Settings model.

    Allowed roots, the sandbox and every budget except the command timeout are not here: the
    UI cannot send them (extra fields are rejected).
    """

    language: str = Field(max_length=8)
    model_id: str = Field(pattern=MODEL_ID_PATTERN)
    strong_model_id: str = Field(pattern=MODEL_ID_PATTERN)
    approvals_modify: str = Field(max_length=8)
    approvals_dangerous: str = Field(max_length=8)
    hotkey: str = Field(min_length=1, max_length=40)
    stop_hotkey: str = Field(min_length=1, max_length=40)
    command_timeout_s: StrictInt
    wake_enabled: StrictBool
    wake_phrase: str = Field(max_length=100)
    speech_enabled: StrictBool
    voice_auto_submit: StrictBool = True


class GrantRow(_Msg):
    """One standing permission as shown in the settings window: its id and a text built by code."""

    id: str = Field(max_length=40)
    text: str = Field(max_length=1500)


class SettingsState(_Msg):
    type: Literal["settings_state"] = "settings_state"
    values: SettingsValues
    allowed_roots: tuple[str, ...] = Field(max_length=50)  # read-only in v1
    sandbox_dir: str | None
    timeout_max_s: int
    grants: tuple[GrantRow, ...] = Field(default=(), max_length=MAX_GRANTS)
    voice_note: str = Field(default="", max_length=300)  # what hands-free listening still needs
    saved: bool = False


class GrantsState(_Msg):
    """Only the list of standing permissions changed: the page leaves the form untouched."""

    type: Literal["grants_state"] = "grants_state"
    grants: tuple[GrantRow, ...] = Field(max_length=MAX_GRANTS)


class SettingsError(_Msg):
    type: Literal["settings_error"] = "settings_error"
    message: str = Field(max_length=500)


UiEvent = Annotated[
    Ready
    | RunStarted
    | Progress
    | ApprovalAsk
    | ClickOnlySelected
    | CaptureBundleSelected
    | ApprovalDone
    | ApprovalFallback
    | ApprovalRetry
    | GrantConfirm
    | GrantDone
    | QuestionAsk
    | QuestionDone
    | Say
    | Speaking
    | VoiceReady
    | WakeState
    | VoiceState
    | VoicePartial
    | VoiceFinal
    | RunOutcome
    | UiError
    | NewDialog
    | SettingsState
    | GrantsState
    | SettingsError,
    Field(discriminator="type"),
]

# ---- commands: UI -> Python ----


class SubmitGoal(_Msg):
    type: Literal["submit_goal"] = "submit_goal"
    text: str = Field(min_length=1, max_length=GOAL_MAX)


class Approve(_Msg):
    type: Literal["approve"] = "approve"
    approval_id: str = Field(min_length=1)


class SelectCaptureBundle(_Msg):
    type: Literal["select_capture_bundle"] = "select_capture_bundle"
    approval_id: str = Field(min_length=1)


class SelectClickOnly(_Msg):
    type: Literal["select_click_only"] = "select_click_only"
    approval_id: str = Field(min_length=1)


class Deny(_Msg):
    type: Literal["deny"] = "deny"
    approval_id: str = Field(min_length=1)


class ApproveAlways(_Msg):
    """Approve this exact action and save the rule the session computed for it. No rule is sent."""

    type: Literal["approve_always"] = "approve_always"
    approval_id: str = Field(min_length=1)


class GrantSave(_Msg):
    type: Literal["grant_save"] = "grant_save"
    confirm_id: str = Field(min_length=1, max_length=100)


class GrantCancel(_Msg):
    type: Literal["grant_cancel"] = "grant_cancel"
    confirm_id: str = Field(min_length=1, max_length=100)


class AnswerQuestion(_Msg):
    """The user's answer to the pending question. Never an approval."""

    type: Literal["answer_question"] = "answer_question"
    question_id: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=ANSWER_MAX)


class Stop(_Msg):
    type: Literal["stop"] = "stop"


class StopSpeech(_Msg):
    type: Literal["stop_speech"] = "stop_speech"


class NewSession(_Msg):
    type: Literal["new_session"] = "new_session"


class OpenSettings(_Msg):
    type: Literal["open_settings"] = "open_settings"


class SaveSettings(_Msg):
    type: Literal["save_settings"] = "save_settings"
    values: SettingsValues


class RemoveGrant(_Msg):
    """Settings window only: delete one standing permission. Rules can never be added here."""

    type: Literal["remove_grant"] = "remove_grant"
    grant_id: str = Field(min_length=1, max_length=40)


class ClearGrants(_Msg):
    type: Literal["clear_grants"] = "clear_grants"


class VoiceStart(_Msg):
    """Open the microphone. Carries no transcript: the answer to an approval is built in Python."""

    type: Literal["voice_start"] = "voice_start"
    purpose: Literal["goal", "approval"] = "goal"
    approval_id: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def _approval_needs_id(self) -> VoiceStart:
        if (self.purpose == "approval") != (self.approval_id is not None):
            raise ValueError("approval_id is required for, and only for, the approval purpose")
        return self


class SetWake(_Msg):
    """The island's switch: listen for the wake phrase or not. Saved by Python, not by the page."""

    type: Literal["set_wake"] = "set_wake"
    enabled: StrictBool


class VoiceStop(_Msg):
    """Stop listening and transcribe what was heard."""

    type: Literal["voice_stop"] = "voice_stop"


class VoiceCancel(_Msg):
    """Stop listening and discard the audio."""

    type: Literal["voice_cancel"] = "voice_cancel"


VoiceCommand = VoiceStart | VoiceStop | VoiceCancel

UiCommand = Annotated[
    SubmitGoal
    | Approve
    | SelectClickOnly
    | SelectCaptureBundle
    | Deny
    | ApproveAlways
    | GrantSave
    | GrantCancel
    | AnswerQuestion
    | Stop
    | StopSpeech
    | NewSession
    | OpenSettings
    | SaveSettings
    | RemoveGrant
    | ClearGrants
    | VoiceStart
    | VoiceStop
    | VoiceCancel
    | SetWake,
    Field(discriminator="type"),
]

EVENTS: TypeAdapter[UiEvent] = TypeAdapter(UiEvent)
COMMANDS: TypeAdapter[UiCommand] = TypeAdapter(UiCommand)


def parse_command(data: object) -> UiCommand:
    """Validate a command coming from the UI. Raises pydantic.ValidationError on bad input."""
    return COMMANDS.validate_python(data)


def event_json(event: UiEvent) -> str:
    return EVENTS.dump_json(event).decode("utf-8")
