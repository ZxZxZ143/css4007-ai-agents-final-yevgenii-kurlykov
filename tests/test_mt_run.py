import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult

spec = importlib.util.spec_from_file_location(
    "token_run", Path(__file__).resolve().parents[1] / "evaluation" / "token_run.py"
)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def test_ledger_persists_reservation_and_refuses_overrun(tmp_path):
    ledger = m.Ledger(tmp_path / "budget.json", m.OVERHEAD + m.MAX_OUTPUT + 100)
    ledger.reserve({"x": "a"})
    assert ledger.reserved > m.OVERHEAD
    with pytest.raises(RuntimeError):
        ledger.reserve({"x": "b"})
    assert ledger.stopped
    assert "true" in ledger.path.read_text()


def test_chat_stops_on_missing_usage_and_no_second_call(tmp_path):
    ledger = m.Ledger(tmp_path / "budget.json", 900000)
    chat = m.BoundedChat(model="fake", api_key="fake", max_retries=0, max_tokens=m.MAX_OUTPUT)
    chat._ledger = ledger
    result = ChatResult(generations=[ChatGeneration(message=AIMessage(content="ok"))])
    with patch.object(m.ChatOpenAI, "_generate", return_value=result) as call:
        with pytest.raises(RuntimeError, match="missing usage"):
            chat._generate([HumanMessage(content="hi")])
        with pytest.raises(RuntimeError, match="budget stopped"):
            chat._generate([HumanMessage(content="hi")])
        assert call.call_count == 1


def test_chat_accepts_usage(tmp_path):
    ledger = m.Ledger(tmp_path / "budget.json", 900000)
    chat = m.BoundedChat(model="fake", api_key="fake", max_retries=0, max_tokens=m.MAX_OUTPUT)
    chat._ledger = ledger
    result = ChatResult(
        generations=[ChatGeneration(message=AIMessage(content="ok"))],
        llm_output={"token_usage": {"total_tokens": 10}},
    )
    with patch.object(m.ChatOpenAI, "_generate", return_value=result):
        assert chat._generate([HumanMessage(content="hi")]) is result
    assert not ledger.stopped


def test_cli_end_to_end_fake(tmp_path, monkeypatch):
    import json
    import sys

    out = tmp_path / "out"
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    monkeypatch.setattr(sys, "argv", ["token_run.py", "--out", str(out), "--model", "fake"])
    result = ChatResult(
        generations=[ChatGeneration(message=AIMessage(content="ok"))],
        llm_output={"token_usage": {"total_tokens": 10}},
    )

    def fake_run(scenarios, cfg, **kwargs):
        assert len(scenarios) == 10
        cfg.chat_factory("fake")._generate([HumanMessage(content="hi")])

    monkeypatch.setattr(m, "run_evaluation", fake_run)
    monkeypatch.setattr(m, "write_summary", lambda *args: None)
    with patch.object(m.ChatOpenAI, "_generate", return_value=result):
        m.main()
    assert json.loads((out / "budget.json").read_text())["reserved"] == 10
    assert json.loads((out / "manifest.json").read_text())["source_hash"] == m.source_hash(
        Path(m.deskpilot.__file__).resolve().parents[2]
    )
    with pytest.raises(FileExistsError):
        m.main()
