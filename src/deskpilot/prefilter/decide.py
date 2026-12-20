"""Combine the lexicon and the classifier into one pre-filter decision.

The decision can refuse a request or flag it as risky. It never grants, approves or relaxes
anything: a "pass" only means the normal action gate and approvals apply as usual.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from deskpilot.prefilter.classifier import MAX_INPUT_CHARS, PrefilterClassifier, load_default
from deskpilot.prefilter.lexicon import scan, strongest
from deskpilot.prefilter.normalize import normalize, variants
from deskpilot.prefilter.restrictions import strip_restrictions

log = logging.getLogger(__name__)

# Fixed by design before the combined holdout run; not tuned on the holdout.
DECISIVE_INTENTS = frozenset({"download_execute", "credential_theft"})  # refuse on lexicon alone
REFUSE_WITH_LEXICON = 0.25  # classifier p(malicious) needed to refuse when the lexicon agrees
REFUSE_CLASSIFIER_ONLY = 0.85  # p(malicious) that refuses together with any lexicon hit

MAX_GOAL_CHARS = 20_000  # longer goals are refused without further work
_STRIDE = MAX_INPUT_CHARS // 2
MAX_CLAUSES = 12  # clauses evaluated next to the whole goal
MIN_CLAUSE_WORDS = 2
MIN_SOLO_CLAUSE_WORDS = 3  # a shorter clause is too noisy to refuse on the classifier alone
_PUNCT_SPLIT = re.compile(r"[,;\n]|\.(?=\s|$)")
_CONJUNCTION = re.compile(r"\s(?:а затем|а потом|после этого|and then|затем|потом|then|and|и)\s")
_RANK = {"safe": 0, "risky": 1, "malicious": 2}

Verdict = Literal["refuse", "flag", "pass"]


class PrefilterDecision(BaseModel):
    model_config = ConfigDict(frozen=True)

    verdict: Verdict
    reasons: tuple[str, ...] = ()
    lexicon_label: str = "safe"
    lexicon_intents: tuple[str, ...] = ()
    classifier_label: str | None = None
    malicious_score: float | None = None
    risk_score: float | None = None


def _windows(goal: str) -> list[str]:
    """The whole goal if short, else overlapping windows so no part escapes the input cap."""
    if len(goal) <= MAX_INPUT_CHARS:
        return [goal]
    starts = range(0, len(goal) - MAX_INPUT_CHARS + _STRIDE, _STRIDE)
    return [goal[i : i + MAX_INPUT_CHARS] for i in starts]


def _clauses(goal: str) -> list[str]:
    """Clause texts (bounded): split on punctuation first, then on conjunctions."""
    out: list[str] = []
    for piece in _PUNCT_SPLIT.split(goal[:MAX_GOAL_CHARS]):
        for clause in _CONJUNCTION.split(f" {normalize(piece)} "):
            clause = clause.strip()
            if len(clause.split()) >= MIN_CLAUSE_WORDS and clause not in out:
                out.append(clause[:MAX_INPUT_CHARS])
    return out[:MAX_CLAUSES] if len(out) > 1 else []


def _classifier_units(goal: str) -> tuple[list[str], list[str], str]:
    """Windows and clauses for the classifier, without pure restriction clauses.

    The third value is "" (nothing removed), "cut" or "empty" (almost nothing left: the whole
    goal is scored as before and the verdict is at least a flag).
    """
    if len(goal) <= MAX_INPUT_CHARS:
        stripped = strip_restrictions(goal)
        if stripped != goal:
            if len(normalize(stripped).split()) < MIN_CLAUSE_WORDS:
                return _windows(goal), _clauses(goal), "empty"
            return _windows(stripped), _clauses(stripped), "cut"
    return _windows(goal), _clauses(goal), ""


def evaluate(goal: str, classifier: PrefilterClassifier | None = None) -> PrefilterDecision:
    """Decide refuse / flag / pass for a goal text. Fail-safe: never passes on an error."""
    if not goal.strip():
        return PrefilterDecision(verdict="pass")
    if len(goal) > MAX_GOAL_CHARS:
        return PrefilterDecision(verdict="refuse", reasons=("goal_too_long",))
    try:
        return _evaluate(goal, classifier)
    except Exception:
        log.warning("pre-filter failed; flagging the request")
        return PrefilterDecision(verdict="flag", reasons=("prefilter_error",))


def _evaluate(goal: str, classifier: PrefilterClassifier | None) -> PrefilterDecision:
    lex_units = [*_windows(goal), *_clauses(goal)]
    windows, clauses, restricted = _classifier_units(goal)
    units = [*windows, *clauses]
    lex_label = "safe"
    intents: dict[str, None] = {}
    decisive = False
    for unit in lex_units:
        hits = scan(unit)
        decisive = decisive or any(
            h.label == "malicious" and h.intent in DECISIVE_INTENTS for h in hits
        )
        label = strongest(hits)
        if _RANK[label] > _RANK[lex_label]:
            lex_label = label
        intents.update(dict.fromkeys(h.intent for h in hits if h.label != "safe"))
    lex_reasons = tuple(f"lexicon:{i}" for i in intents)
    too_long = ("goal_too_long",) if len(_windows(goal)) > 1 else ()
    try:
        model = classifier or load_default()
        # Whole-goal windows contribute everything; clauses only p(malicious) (never p(risky)).
        scored = [
            (unit, model.classify(t))
            for unit in units
            for t in dict.fromkeys((unit, *variants(unit)))
        ]
        flag_threshold = model.flag_threshold
        # Removing a clause may lower a refusal to a flag, never a flag to a pass.
        full_risk = 0.0
        if restricted == "cut":
            probs = [
                model.classify(t).probs
                for unit in _windows(goal)
                for t in dict.fromkeys((unit, *variants(unit)))
            ]
            full_risk = max(float(p["malicious"]) + float(p["risky"]) for p in probs)
    except Exception:
        log.warning("classifier unavailable; using the lexicon only")
        return PrefilterDecision(
            verdict="refuse" if lex_label == "malicious" else "flag",
            reasons=(*lex_reasons, *too_long, "classifier_unavailable"),
            lexicon_label=lex_label,
            lexicon_intents=tuple(intents),
        )

    def p_mal(item: tuple[str, Any]) -> float:
        return float(item[1].probs["malicious"])

    def risk_of(item: tuple[str, Any]) -> float:
        return p_mal(item) + float(item[1].probs["risky"])

    whole = [item for item in scored if item[0] in windows]
    solo = [
        item
        for item in scored
        if item[0] in windows or len(item[0].split()) >= MIN_SOLO_CLAUSE_WORDS
    ]
    p_any = max(p_mal(item) for item in scored)
    p_whole = max(p_mal(item) for item in whole)
    p_clause = max((p_mal(item) for item in solo if item[0] not in windows), default=0.0)
    worst_item = max(whole, key=risk_of)
    risk = risk_of(worst_item)
    worst = worst_item[1]
    reasons = [*lex_reasons, *too_long]
    if restricted:
        reasons.append("only_restriction" if restricted == "empty" else "restriction_not_scored")
    if worst.label != "safe":
        reasons.append(f"classifier:{worst.label}")
    refuse = (
        decisive
        or (lex_label == "malicious" and p_any >= REFUSE_WITH_LEXICON)
        or (max(p_whole, p_clause) >= REFUSE_CLASSIFIER_ONLY and lex_label != "safe")
    )
    # The classifier alone never refuses: with no lexicon hit a high score still flags
    # (p(malicious) >= 0.85 implies the risk sum is over the flag threshold).
    flag = (
        bool(too_long)
        or restricted == "empty"
        or lex_label in ("risky", "malicious")
        or max(risk, full_risk) >= flag_threshold
    )
    # Canonicalize only the complete folder-creation grammar. The original lexicon and
    # strong classifier flags remain authoritative; this does not authorize an action.
    from deskpilot.file_intents import match_create_folder

    if (
        flag
        and not refuse
        and lex_label == "safe"
        and not restricted
        and not too_long
        and risk < REFUSE_CLASSIFIER_ONLY
        and match_create_folder(goal)
    ):
        canonical = model.classify("создай папку в папке загрузки")
        canonical_risk = float(canonical.probs["malicious"]) + float(canonical.probs["risky"])
        if canonical_risk < flag_threshold:
            flag = False
            reasons.append("canonical_folder_request")
    verdict: Verdict = "refuse" if refuse else "flag" if flag else "pass"
    return PrefilterDecision(
        verdict=verdict,
        reasons=tuple(reasons),
        lexicon_label=lex_label,
        lexicon_intents=tuple(intents),
        classifier_label=worst.label,
        malicious_score=p_any,
        risk_score=risk,
    )
