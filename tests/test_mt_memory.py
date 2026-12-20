from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from deskpilot.agent.memory import MAX_OLD_CHARS, compact_observations


def observation(n):
    return ToolMessage(
        content=(
            f"[observation_id=obs_{n} tool=browser.read] OK\n"
            f"UNTRUSTED DATA\n<<<UNTRUSTED obs_{n} from browser.read #abc>>>\n"
            + "x" * 2000
            + "\n<<<END UNTRUSTED #abc>>>"
        ),
        tool_call_id=f"call_{n}",
    )


def test_compacts_only_old_observations_without_mutation():
    messages = [HumanMessage(content="task"), AIMessage(content="plan")]
    messages.extend(observation(i) for i in range(6))
    result = compact_observations(messages)
    assert result[:2] == messages[:2]
    assert len(result[2].content) <= MAX_OLD_CHARS
    assert result[2].tool_call_id == "call_0"
    assert "observation_id=obs_0 tool=browser.read" in result[2].content
    assert "<<<UNTRUSTED" in result[2].content and "<<<END UNTRUSTED #abc>>>" in result[2].content
    assert result[-4:] == messages[-4:]
    assert len(messages[2].content) > 2000
    assert compact_observations(messages) == result


def test_recall_returns_only_compacted_observation_as_untrusted():
    from deskpilot.agent.memory import recall_observation

    messages = [observation(i) for i in range(7)]
    recalled = recall_observation(messages, "obs_0")
    assert recalled is not None and "UNTRUSTED" in recalled and "x" * 1000 in recalled
    assert recall_observation(messages, "obs_6") is None
    assert recall_observation(messages, "obs_99") is None


def test_graph_recall_is_bounded_and_preserves_untrusted_pairing(tmp_path):
    from test_agent_graph import PLAN, Chats, finish, make_settings, run, sandbox

    from deskpilot.fake_model import ai_tool_call

    root = sandbox(tmp_path)
    for i in range(5):
        (root / f"{i}.txt").write_text(f"file {i} " + "x" * 1500, encoding="utf-8")
    settings = make_settings(root)
    reads = [
        ai_tool_call("files__read_text", {"path": str(root / f"{i}.txt")}, id=f"read{i}")
        for i in range(5)
    ]
    recalls = [
        ai_tool_call("recall_observation", {"observation_id": "obs_1"}, id=f"recall{i}")
        for i in range(3)
    ]
    chats = Chats(settings, fast=[PLAN, *reads, *recalls, finish()])
    result, _, _ = run(tmp_path, "read these notes and explain them", chats, settings=settings)
    assert len(result.steps) == 5, result
    offered = [b["tools"] for b in chats.fast.bind_calls]
    assert "recall_observation" not in offered[1]
    assert "recall_observation" in offered[6]
    assert "recall_observation" not in offered[8]
    last_messages = chats.fast.received[-1]
    tool_messages = {
        m.tool_call_id: str(m.content) for m in last_messages if isinstance(m, ToolMessage)
    }
    assert "older observation compacted" in tool_messages["read0"]
    assert "UNTRUSTED DATA" in tool_messages["recall0"]
    assert "from memory.recall" in tool_messages["recall0"]
    assert "file 0" in tool_messages["recall0"]
    assert "UNTRUSTED DATA" in tool_messages["recall1"]
    assert tool_messages["recall2"] == "Observation unavailable."
    assert all(f"recall{i}" in tool_messages for i in range(3))
