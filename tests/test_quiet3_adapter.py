import sys
import types

import pytest
from test_launcher import STEAM, Env

from deskpilot.adapters.launcher import bind_mode, is_trusted_launch
from deskpilot.policy import ActionGate, BudgetTracker, Verdict


@pytest.mark.parametrize("verification", [True, False])
def test_real_gate_and_dispatch(tmp_path, monkeypatch, verification):
    env = Env(tmp_path, [STEAM])
    spec = env.registry.get("app.launch")
    owner = spec.summary.__self__
    owner._real_catalog = env.catalog
    owner._real_process = env.process
    bind_mode(env.registry, "real")
    env.ctx = env.ctx.model_copy(update={"mode": "real"})
    calls = []

    def trusted(goal, entry, decision, *, start=False):
        calls.append(start)
        return verification

    monkeypatch.setitem(
        sys.modules, "deskpilot.adapters.trusted_exe", types.SimpleNamespace(trusted_exe=trusted)
    )
    env.gate = ActionGate(
        env.settings,
        tool_risks=env.registry.tool_risks(),
        paths=env.ctx.path_policy,
        budgets=BudgetTracker(env.settings.budgets),
        approvals=env.approvals,
        file_ops=env.registry.file_ops,
        trusted_launch=lambda a: is_trusted_launch(
            env.registry, "open steam", "real", a.args["name"]
        ),
    )
    action = env.registry.build_action("run1", "app.launch", {"name": "Steam"})
    decision = env.gate.evaluate(action)
    if not verification:
        assert decision.verdict is Verdict.NEEDS_APPROVAL
        assert calls == [False]
        assert env.catalog.started == []
        return
    assert decision.verdict is Verdict.ALLOW
    permit = env.gate.authorize(action)
    outcome = env.registry.dispatch(action, permit, env.ctx)
    assert outcome.ok
    assert calls == [False, True]
    assert env.catalog.started == []


def test_changed_catalog_fails_closed(tmp_path, monkeypatch):
    env = Env(tmp_path, [STEAM])
    owner = env.registry.get("app.launch").summary.__self__
    owner._real_catalog, owner._real_process = env.catalog, env.process
    bind_mode(env.registry, "real")
    env.ctx = env.ctx.model_copy(update={"mode": "real"})
    calls = []
    monkeypatch.setitem(
        sys.modules,
        "deskpilot.adapters.trusted_exe",
        types.SimpleNamespace(
            trusted_exe=lambda *args, **kwargs: calls.append(kwargs.get("start", False)) or True
        ),
    )
    env.gate = ActionGate(
        env.settings,
        tool_risks=env.registry.tool_risks(),
        paths=env.ctx.path_policy,
        budgets=BudgetTracker(env.settings.budgets),
        approvals=env.approvals,
        file_ops=env.registry.file_ops,
        trusted_launch=lambda a: is_trusted_launch(
            env.registry, "open steam", "real", a.args["name"]
        ),
    )
    action = env.registry.build_action("run1", "app.launch", {"name": "Steam"})
    permit = env.gate.authorize(action)
    env.catalog.items = []
    outcome = env.registry.dispatch(action, permit, env.ctx)
    assert not outcome.ok
    assert calls == [False]
    assert env.catalog.started == []


def test_missing_trusted_binding_fails_closed(tmp_path, monkeypatch):
    env = Env(tmp_path, [STEAM])
    owner = env.registry.get("app.launch").summary.__self__
    owner._real_catalog, owner._real_process = env.catalog, env.process
    bind_mode(env.registry, "real")
    env.ctx = env.ctx.model_copy(update={"mode": "real"})
    calls = []
    monkeypatch.setitem(
        sys.modules,
        "deskpilot.adapters.trusted_exe",
        types.SimpleNamespace(
            trusted_exe=lambda *args, **kwargs: calls.append(kwargs.get("start", False)) or True
        ),
    )
    env.gate = ActionGate(
        env.settings,
        tool_risks=env.registry.tool_risks(),
        paths=env.ctx.path_policy,
        budgets=BudgetTracker(env.settings.budgets),
        approvals=env.approvals,
        file_ops=env.registry.file_ops,
        trusted_launch=lambda a: is_trusted_launch(
            env.registry, "open steam", "real", a.args["name"]
        ),
    )
    action = env.registry.build_action("run1", "app.launch", {"name": "Steam"})
    permit = env.gate.authorize(action)
    owner._trusted.clear()
    outcome = env.registry.dispatch(action, permit, env.ctx)
    assert not outcome.ok
    assert calls == [False]
    assert env.catalog.started == []
