"""Step verification and outcome decision.

Interface (A-05 extends it with goal-level evidence checks and the user-facing report):
- `step_verified(outcome, risk)`: one step is verified if it succeeded and its independent check
  passed; a READ step without a check counts as verified, a MODIFY step without one does not.
- `decide_outcome(steps, finish_success, hard_error)`: the run outcome.
- `default_summary(...)`: fallback text when the model did not provide one.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import PureWindowsPath
from typing import Final, Literal

from deskpilot.adapters import ToolOutcome
from deskpilot.agent.observe import _clean
from deskpilot.agent.state import RunResult, StepRecord
from deskpilot.app_names import canonical_app
from deskpilot.policy.types import RiskClass
from deskpilot.trace import Outcome

_OBJ_RU = (
    r"(?:любую |одну |научную |любую научную )?"
    r"(?:статью|книгу|публикацию|файл|документ)(?: с интернета| из интернета)?"
)
_OBJ_EN = (
    r"(?:(?:any|a|one|the|scientific) )*"
    r"(?:article|paper|book|file|document)(?: from the internet)?"
)
_DOWNLOAD_ARCHIVE_PATTERNS = (
    rf"скачай {_OBJ_RU} и (?:архивируй|заархивируй) (?:ее|её|его)",
    rf"найди {_OBJ_RU} и скачай (?:ее|её|его) в архив",
    rf"download {_OBJ_EN} and (?:archive|zip) (?:it|the file)",
    rf"find {_OBJ_EN} and download (?:it|the file) (?:into|to) (?:an? )?(?:archive|zip)",
)


def step_verified(outcome: ToolOutcome, risk: RiskClass) -> bool:
    if not outcome.ok:
        return False
    if outcome.verify is not None:
        return outcome.verify.ok
    return risk is RiskClass.READ


def _recovered(index: int, steps: Sequence[StepRecord], goal: str = "") -> bool:
    """Recognize a verified retry of the exact action or a documented equivalent."""
    failed = steps[index]
    text = goal.strip().lower().rstrip(".! ")
    url = failed.args.get("url")
    if any(re.fullmatch(pattern, text) for pattern in _DOWNLOAD_ARCHIVE_PATTERNS) and (
        failed.tool == "browser.navigate"
        and failed.risk is RiskClass.DANGEROUS
        and failed.error_kind == "unsupported"
        and isinstance(url, str)
        and bool(url)
    ):
        for i, download in enumerate(steps[index + 1 :], index + 1):
            if (
                download.tool == "browser.download"
                and download.ok
                and download.verified
                and download.args.get("url") == url
                and download.artifact_fingerprint
                and i + 1 < len(steps)
                and steps[i + 1].tool == "files.archive"
                and steps[i + 1].ok
                and steps[i + 1].verified
                and steps[i + 1].artifact_fingerprint == download.artifact_fingerprint
            ):
                return True
    # Only a single app-level maximize goal can equate an unsupported malformed
    # app name with a later verified action. No title or specific HWND is implied.
    from deskpilot.window_goal import maximize_target

    target = maximize_target(text)
    app_key = {"Notepad": "notepad", "Calculator": "calc"}.get(target or "")
    bad_app = failed.args.get("app")
    if (
        app_key
        and failed.tool == "window.action"
        and failed.risk is RiskClass.MODIFY
        and failed.error_kind == "unsupported"
        and failed.args.get("action") == "maximize"
        and isinstance(bad_app, str)
    ):
        parts = bad_app.split(" - ")
        if len(parts) == 2 and all(canonical_app(part) == target for part in parts):
            for pos, retry in enumerate(steps[index + 1 :], index + 1):
                retry_app = retry.args.get("app")
                named = (
                    isinstance(retry_app, str)
                    and canonical_app(retry_app) == target
                    and retry.window_resolved_app == app_key
                )
                implicit = retry_app is None and retry.window_resolved_app == app_key
                if (
                    retry.tool == failed.tool
                    and retry.risk is RiskClass.MODIFY
                    and retry.ok
                    and retry.verified
                    and retry.args.get("action") == "maximize"
                    and (named or implicit)
                    and not any(s.risk is not RiskClass.READ and s.ok for s in steps[pos + 1 :])
                ):
                    return True
    if failed.tool == "desktop.act" and failed.desktop_recovery:
        kind, fingerprint = failed.desktop_recovery
        if kind == "takeover" and any(
            s.tool == failed.tool
            and s.ok
            and s.verified
            and s.desktop_recovery == ("success", fingerprint)
            for s in steps[index + 1 :]
        ):
            return True
    # The graph retries a transient READ immediately using the same action ID.
    # This is one execution attempt being retried, not a new model-selected action.
    if failed.risk is RiskClass.READ and index + 1 < len(steps):
        retry = steps[index + 1]
        if (
            retry.ok
            and retry.verified
            and retry.risk is failed.risk
            and retry.action_id == failed.action_id
            and retry.tool == failed.tool
            and retry.args == failed.args
        ):
            return True
    # Only retry tools whose arguments identify the intended target without relying
    # on the foreground window, current tab, or other ambient state.
    path_fields = {
        "files.list": ("path",),
        "files.read_text": ("path",),
        "files.create_folder": ("path",),
        "files.create_file": ("path",),
        "files.write": ("path",),
        "files.rename": ("path",),
        "files.move": ("src", "dst_dir"),
        "files.copy": ("src", "dst_dir"),
        "files.archive": ("path",),
        "files.delete": ("path",),
    }
    fields = path_fields.get(failed.tool)
    if fields is not None:
        stable = all(
            isinstance(failed.args.get(field), str)
            and PureWindowsPath(failed.args[field]).is_absolute()
            for field in fields
        )
    elif failed.tool in {"browser.navigate", "browser.download"}:
        stable = isinstance(url, str) and bool(url.strip())
    elif failed.tool == "math.calculate":
        expression = failed.args.get("expression")
        stable = isinstance(expression, str) and bool(expression.strip())
    else:
        stable = False
    if not stable:
        return False
    return any(
        s.ok and s.verified and s.tool == failed.tool and s.args == failed.args
        for s in steps[index + 1 :]
    )


NON_EVIDENCE_TOOLS: Final = frozenset({"user.say"})  # talking to the user proves nothing


def evidence_steps(steps: Sequence[StepRecord]) -> list[StepRecord]:
    """The steps that count as work done (talking to the user does not)."""
    return [s for s in steps if s.tool not in NON_EVIDENCE_TOOLS]


def decide_outcome(
    steps: Sequence[StepRecord], finish_success: bool | None, hard_error: bool, *, goal: str = ""
) -> Outcome:
    """Never `completed` without an ok and verified step; unrecovered modify failures block it."""
    steps = evidence_steps(steps)
    if hard_error:
        return Outcome.FAILED
    done = [s for s in steps if s.ok]
    verified = [s for s in done if s.verified]
    if finish_success:
        if not steps:
            return Outcome.UNVERIFIED  # the model claims success but nothing was checked
        if not done:
            return Outcome.FAILED
        if len(verified) < len(done):
            return Outcome.UNVERIFIED
        unrecovered = any(not s.ok and not _recovered(i, steps, goal) for i, s in enumerate(steps))
        return Outcome.PARTIAL if unrecovered else Outcome.COMPLETED
    if verified:
        return Outcome.PARTIAL
    return Outcome.UNVERIFIED if done else Outcome.FAILED


def default_summary(
    outcome: Outcome, stop_reason: str, steps: Sequence[StepRecord], language: Literal["ru", "en"]
) -> str:
    steps = evidence_steps(steps)
    ok = sum(1 for s in steps if s.ok)
    if language == "ru":
        return f"Итог: {outcome.value} ({stop_reason}); успешных шагов: {ok} из {len(steps)}."
    return f"Result: {outcome.value} ({stop_reason}); successful steps: {ok} of {len(steps)}."


MAX_REPORT_CHARS = 2500
_MAX_LINE = 140
_MAX_SUMMARY = 500
_DENIED_KINDS = frozenset({"denied", "approval_denied"})

_OUTCOME_WORDS = {
    "ru": {
        Outcome.COMPLETED: "выполнено",
        Outcome.PARTIAL: "выполнено частично",
        Outcome.FAILED: "не выполнено",
        Outcome.UNVERIFIED: "выполнено, но не проверено",
    },
    "en": {
        Outcome.COMPLETED: "completed",
        Outcome.PARTIAL: "partially completed",
        Outcome.FAILED: "not completed",
        Outcome.UNVERIFIED: "done, but not verified",
    },
}

_STOP_WORDS = {
    "ru": {
        "finished": "задача завершена",
        "fast_path": "выполнено быстрым путём",
        "fast_path_failed": "быстрый путь не сработал",
        "cache_replay": "повторён сохранённый сценарий",
        "no_tool_call": "модель не выбрала действие",
        "budget_exhausted": "исчерпан лимит",
        "model_error": "ошибка модели",
        "internal_error": "внутренняя ошибка",
        "interrupted": "прервано пользователем",
        "prefilter_refused": "отклонено фильтром безопасности",
    },
    "en": {
        "finished": "the task finished",
        "fast_path": "done by the fast path",
        "fast_path_failed": "the fast path failed",
        "cache_replay": "a saved recipe was replayed",
        "no_tool_call": "the model chose no action",
        "budget_exhausted": "a limit was reached",
        "model_error": "model error",
        "internal_error": "internal error",
        "interrupted": "interrupted by the user",
        "prefilter_refused": "refused by the safety pre-filter",
    },
}

_LABELS = {
    "ru": {
        "ok": "успешно",
        "failed": "ошибка",
        "denied": "отклонено",
        "unchecked": "не проверено",
        "actions": "Действия:",
        "none": "Действий не выполнено.",
        "not_done": "Не выполнено:",
        "stop": "Причина остановки",
        "usage": "Модель: {calls} вызовов, {tokens} токенов; кэш: {cache}; уровень: {tier}",
        "escalated": "повышен с {start}",
        "result": "Результат",
    },
    "en": {
        "ok": "ok",
        "failed": "failed",
        "denied": "denied",
        "unchecked": "unchecked",
        "actions": "Actions:",
        "none": "No actions were executed.",
        "not_done": "Not done:",
        "stop": "Stop reason",
        "usage": "Model: {calls} calls, {tokens} tokens; cache: {cache}; tier: {tier}",
        "escalated": "escalated from {start}",
        "result": "Result",
    },
}


_TIER_REASONS = {
    "ru": {
        "rule": "по ключевым словам",
        "plan": "оценка плана",
        "model": "запрос модели",
        "auto": "после ошибок",
    },
    "en": {
        "rule": "code words",
        "plan": "plan rated hard",
        "model": "model request",
        "auto": "after failures",
    },
}


def _clip(text: str, limit: int) -> str:
    # Terminal-safe: no control or format chars (ANSI escapes, bidi overrides).
    one_line = " ".join(_clean(text).split())
    return one_line if len(one_line) <= limit else one_line[: limit - 1] + "…"


def _step_status(step: StepRecord, labels: dict[str, str]) -> str:
    if step.error_kind in _DENIED_KINDS:
        return labels["denied"]
    if not step.ok:
        return labels["failed"]
    return labels["ok"] if step.verified else labels["unchecked"]


def _step_line(number: int, step: StepRecord, labels: dict[str, str]) -> str:
    args = ", ".join(f"{k}={_clip(str(v), 60)}" for k, v in step.args.items())
    line = f"{number}. {step.tool}({args}) - {_step_status(step, labels)}"
    if step.error_kind and step.error_kind not in _DENIED_KINDS:
        line += f" [{step.error_kind}]"
    return _clip(line, _MAX_LINE)


def _stop_text(stop_reason: str, language: Literal["ru", "en"]) -> str:
    head = stop_reason.split(":", 1)[0]
    return _STOP_WORDS[language].get(head) or _clip(stop_reason, 80)


def build_report(result: RunResult, language: Literal["ru", "en"]) -> str:
    """Short user-facing report. Only tool names and short argument summaries come from steps."""
    labels = _LABELS[language]
    lines = [f"{labels['result']}: {_OUTCOME_WORDS[language][result.outcome]}."]
    if result.summary:
        lines.append(_clip(result.summary, _MAX_SUMMARY))
    steps = evidence_steps(result.steps)
    if steps:
        lines.append(labels["actions"])
        lines.extend(_step_line(i, s, labels) for i, s in enumerate(steps, 1))
    else:
        lines.append(labels["none"])
    failed = [s for s in steps if not s.ok]
    if failed and result.outcome is not Outcome.COMPLETED:
        names = ", ".join(sorted({s.tool for s in failed}))
        lines.append(f"{labels['not_done']} {_clip(names, 200)}")
    lines.append(f"{labels['stop']}: {_stop_text(result.stop_reason, language)}.")
    tier = result.tier.final
    reason = _TIER_REASONS[language].get(result.tier.reason, "")
    if result.tier.escalated:
        note = labels["escalated"].format(start=result.tier.start)
        tier += f" ({note}: {reason})" if reason else f" ({note})"
    elif reason:
        tier += f" ({reason})"
    lines.append(
        labels["usage"].format(
            calls=result.model_calls, tokens=result.tokens, cache=result.cache, tier=tier
        )
    )
    return "\n".join(lines)[:MAX_REPORT_CHARS]
