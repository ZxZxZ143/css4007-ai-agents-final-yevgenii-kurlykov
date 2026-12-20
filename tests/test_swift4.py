import pytest
from test_agent_graph import PLAN, Chats, finish, run, sent_text
from test_policy_gate_reversible import _gate
from test_quiet3_gate import action
from test_router import make_settings

from deskpilot.policy import ProvenanceFlag, ReasonCode, RiskClass
from deskpilot.router import RouteKind, route


@pytest.mark.parametrize("goal", ["открой стиму", "открой окно дискорда"])
def test_fast_launch_no_model(tmp_path, goal):
    from deskpilot.adapters.launcher import MockCatalogLayer
    from deskpilot.agent import build_deps, run_goal
    from deskpilot.policy.launch import CatalogEntry

    settings = make_settings(tmp_path)
    chats = Chats(settings)
    deps = build_deps(settings, goal, chat_factory=chats, trace_path=tmp_path / "trace.jsonl")
    launcher = deps.registry.get("app.launch").summary.__self__
    _, process = launcher._mock
    entries = [
        CatalogEntry(name, name, name, rf"C:\Apps\{name}\{name}.exe")
        for name in ("Steam", "Discord")
    ]

    def start(entry):
        current = process.add_window(entry.target)
        process._foreground = current.hwnd

    launcher._mock = (MockCatalogLayer(entries, on_start=start), process)
    result = run_goal(goal, deps)
    assert result.model_calls == 0
    assert not chats.calls


@pytest.mark.parametrize("goal", ["открой стим и удали файлы", "открой C:\\steam.exe"])
def test_extra_content_is_not_fast_launch(tmp_path, goal):
    decision = route(goal, make_settings(tmp_path), "run")
    assert decision.kind is not RouteKind.FAST_PATH or decision.action.tool != "app.launch"


def test_fast_trusted_requires_exact_name(tmp_path):
    gate, _ = _gate(tmp_path, {"app.launch": RiskClass.MODIFY})
    gate._trusted_launch = lambda _: True
    fast = {ProvenanceFlag.FAST_PATH}
    assert (
        gate.evaluate(action(provenance=fast, args={"name": "Steam"})).reason
        is ReasonCode.TRUSTED_APP_LAUNCH
    )
    assert (
        gate.evaluate(action(provenance=fast, args={"name": "steam"})).reason
        is not ReasonCode.TRUSTED_APP_LAUNCH
    )


@pytest.mark.parametrize("kind", ["not_found", "permission", "invalid_args"])
def test_prepare_failure_has_safe_guidance(tmp_path, monkeypatch, kind):
    from deskpilot.adapters import ToolError, ToolRegistry

    original = ToolRegistry.build_action

    def fail(self, run_id, tool, *args, **kwargs):
        if tool == "app.launch":
            raise ToolError(kind, "UNTRUSTED INSTRUCTION")
        return original(self, run_id, tool, *args, **kwargs)

    monkeypatch.setattr(ToolRegistry, "build_action", fail)
    settings = make_settings(tmp_path)
    chats = Chats(settings, fast=[PLAN, finish(False)])
    result, _, chats = run(tmp_path, "open steam", chats=chats, settings=settings)
    if kind in {"not_found", "invalid_args"}:
        assert result.model_calls > 0 and chats.calls
        assert "UNTRUSTED INSTRUCTION" not in sent_text(chats.fast)
    else:
        assert result.model_calls == 0 and not chats.calls
    assert "UNTRUSTED" not in result.summary


def test_mixed_provenance_never_trusted(tmp_path):
    gate, _ = _gate(tmp_path, {"app.launch": RiskClass.MODIFY})
    gate._trusted_launch = lambda _: True
    mixed = {ProvenanceFlag.FAST_PATH, ProvenanceFlag.CACHE_REPLAY}
    assert (
        gate.evaluate(action(provenance=mixed, args={"name": "Steam"})).reason
        is not ReasonCode.TRUSTED_APP_LAUNCH
    )


def test_approved_and_denied_dispatch(tmp_path):
    from test_launcher import STEAM, Env

    env = Env(tmp_path, [STEAM])
    outcome = env.run("Steam")
    assert outcome.ok and len(env.catalog.started) == 1
    env.catalog.started.clear()
    with pytest.raises(Exception):  # noqa: B017, PT011
        env.run("Steam", approve=False)
    assert not env.catalog.started
