from langchain_core.messages import AIMessage, HumanMessage
from langchain_openai.chat_models.base import _create_usage_metadata_responses

from deskpilot.fake_model import ScriptedChatModel
from deskpilot.model import ModelClient, ModelConfig, UsageRates


def invoke(metadata, rates=None):
    message = AIMessage(content="ok", usage_metadata=metadata)
    client = ModelClient(ScriptedChatModel(script=[message]), ModelConfig(usage_rates=rates))
    return client.invoke([HumanMessage(content="hello")]).usage


def test_installed_responses_adapter_metadata_and_explicit_rates():
    metadata = _create_usage_metadata_responses(
        {
            "input_tokens": 100,
            "output_tokens": 20,
            "total_tokens": 120,
            "input_tokens_details": {"cached_tokens": 40},
            "output_tokens_details": {"reasoning_tokens": 5},
        }
    )
    usage = invoke(metadata, UsageRates(uncached_input=2, cached_input=1, output=4))
    assert (usage.cached_input_tokens, usage.uncached_input_tokens, usage.reasoning_tokens) == (
        40,
        60,
        5,
    )
    assert usage.estimated_price == 240 / 1_000_000
    assert (usage.input_tokens, usage.output_tokens, usage.total_tokens) == (100, 20, 120)


def test_missing_details_and_rates_remain_unknown():
    metadata = _create_usage_metadata_responses({"input_tokens": 10, "output_tokens": 2})
    usage = invoke(metadata, UsageRates(uncached_input=1, cached_input=1, output=1))
    assert usage.cached_input_tokens is None
    assert usage.uncached_input_tokens is None
    assert usage.reasoning_tokens is None
    assert usage.estimated_price is None
    assert invoke(metadata).estimated_price is None


def test_toml_rates_reach_graph_trace(tmp_path):
    from deskpilot.agent import build_deps, run_goal
    from deskpilot.fake_model import ai_tool_call
    from deskpilot.settings import load_settings
    from deskpilot.trace import EventKind, read_trace

    config = tmp_path / "settings.toml"
    config.write_text(
        'model_id = "test-model"\nstrong_model_id = "test-model"\n'
        '[usage_rates."test-model"]\nuncached_input = 2\ncached_input = 1\noutput = 4\n',
        encoding="utf-8",
    )
    settings = load_settings(config).settings.model_copy(update={"allowed_roots": (tmp_path,)})
    meta = _create_usage_metadata_responses(
        {
            "input_tokens": 100,
            "output_tokens": 20,
            "total_tokens": 120,
            "input_tokens_details": {"cached_tokens": 40},
        }
    )
    plan = ai_tool_call("submit_plan", {"subgoals": ["answer"]})
    finish = ai_tool_call("finish", {"summary": "done", "success": True})
    plan.usage_metadata = meta
    finish.usage_metadata = meta
    chat = ScriptedChatModel(script=[plan, finish])
    deps = build_deps(
        settings,
        "answer a question",
        chat_factory=lambda _: chat,
        trace_path=tmp_path / "trace.jsonl",
    )
    run_goal("answer a question", deps)
    results = [e for e in read_trace(tmp_path / "trace.jsonl") if e.kind == EventKind.MODEL_RESULT]
    assert results and all(e.payload["estimated_price"] == 240 / 1_000_000 for e in results)
    assert deps.pool.get("other").config.usage_rates is None
