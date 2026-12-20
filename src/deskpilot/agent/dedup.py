"""Compact identical untrusted read observations in a model-call copy of history."""

from __future__ import annotations

import re
from typing import Final

from langchain_core.messages import BaseMessage, ToolMessage

from deskpilot.agent.observe import _END, _HEADER, _START, _TOKEN

# Only tools whose observations are read-only. Mutating tools never enter this set.
_READS: Final = frozenset({"web.search", "browser.read_text", "desktop.elements"})
_HEAD: Final = re.compile(r"\[observation_id=(obs_[0-9]+) tool=([a-z_]+\.[a-z_]+)\] OK\n")


def _key(message: BaseMessage) -> tuple[str, str] | None:
    if not isinstance(message, ToolMessage) or not isinstance(message.content, str):
        return None
    content = message.content
    head = _HEAD.match(content)
    if head is None or head[2] not in _READS:
        return None
    obs_id, tool = head.groups()
    start = _START.format(obs_id=obs_id, tool=tool, token=_TOKEN)
    end = _END.format(token=_TOKEN)
    # The renderer escapes these markers in untrusted content. Require its exact wrapper.
    if content.count(start) != 1 or not content.endswith(end):
        return None
    prefix, body = content[head.end() :].split(start, 1)
    if _HEADER not in prefix or body.count(end) != 1 or "[truncated " in body:
        return None
    return tool, prefix + body


def deduplicate_observations(messages: list[BaseMessage]) -> list[BaseMessage]:
    """Keep the newest exact successful read and preserve every tool-call pairing.

    Stubs identify their own source only, so pruning later messages creates no dangling reference.
    This is a model-input transformation; callers retain the original history.
    """
    result = list(messages)
    seen: set[tuple[str, str]] = set()
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        key = _key(message)
        if key is None:
            continue
        if key in seen:
            assert isinstance(message, ToolMessage)
            head = _HEAD.match(message.content)
            assert head is not None
            result[index] = ToolMessage(
                content=f"[observation_id={head[1]} tool={head[2]}] "
                "UNTRUSTED DATA: repeated observation omitted.",
                tool_call_id=message.tool_call_id,
            )
        else:
            seen.add(key)
    return result
