"""Bound model-facing history without changing the stored conversation."""

from __future__ import annotations

import re

from langchain_core.messages import BaseMessage, ToolMessage

from deskpilot.agent.dedup import deduplicate_observations
from deskpilot.agent.observe import _clean, _neutralize, _wrap

RECENT_OBSERVATIONS = 4
MAX_OLD_CHARS = 700
MAX_RECALL = 2
_HEADER = re.compile(r"^\[observation_id=(obs_\d+) tool=[^\]\r\n]+\]")


def compact_observations(messages: list[BaseMessage]) -> list[BaseMessage]:
    """Keep recent observations and explicitly recalled IDs intact; copy old long results.

    All other conversation messages and original state are preserved.
    """
    indices = [
        i
        for i, m in enumerate(messages)
        if isinstance(m, ToolMessage) and isinstance(m.content, str) and _HEADER.match(m.content)
    ]
    recent = set(indices[-RECENT_OBSERVATIONS:])
    messages = deduplicate_observations(messages)
    result = list(messages)
    for i in indices:
        message = messages[i]
        text = message.content
        match = _HEADER.match(text)
        if i in recent or len(text) <= MAX_OLD_CHARS:
            continue
        # Keep the opening and closing provenance boundary; do not promote its contents.
        end = text.rfind("<<<END UNTRUSTED ")
        suffix = text[end:] if end >= 0 else ""
        budget = max(0, MAX_OLD_CHARS - len(suffix) - 80)
        compacted = (
            text[:budget]
            + "\n[older observation compacted; call recall_observation for "
            + match.group(1)
            + "]\n"
            + suffix
        )
        result[i] = message.model_copy(update={"content": compacted})
    return result


def compacted_ids(messages: list[BaseMessage]) -> set[str]:
    compacted = compact_observations(messages)
    return {
        match.group(1)
        for original, changed in zip(messages, compacted, strict=True)
        if original.content != changed.content
        and isinstance(original, ToolMessage)
        and isinstance(original.content, str)
        and (match := _HEADER.match(original.content))
    }


def recall_observation(messages: list[BaseMessage], obs_id: str) -> str | None:
    if obs_id not in compacted_ids(messages):
        return None
    for message in messages:
        if isinstance(message, ToolMessage) and isinstance(message.content, str):
            match = _HEADER.match(message.content)
            if match and match.group(1) == obs_id:
                body = _neutralize(_clean(message.content[:4000]))
                return _wrap("memory.recall", obs_id, body)
    return None
