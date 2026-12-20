import pytest
from test_policy_gate_reversible import _gate

from deskpilot.policy import ActionRequest, ProvenanceFlag, RiskClass, Verdict


@pytest.mark.parametrize(
    "tool,args,allowed",
    [
        ("device.volume", {"action": "set", "level": 0}, True),
        ("device.brightness", {"action": "set", "level": 1}, True),
        ("device.brightness", {"action": "set", "level": 0}, False),
        ("device.volume", {"action": "set", "level": True}, False),
        ("device.volume", {"action": "mute"}, True),
        ("window.action", {"action": "minimize"}, True),
        ("window.action", {"action": "close"}, False),
    ],
)
def test_fast_setting_exact_arguments(tmp_path, tool, args, allowed):
    gate, _ = _gate(tmp_path, {tool: RiskClass.MODIFY})
    action = ActionRequest(
        run_id="run",
        tool=tool,
        risk_class=RiskClass.MODIFY,
        args=args,
        summary="s",
        provenance={ProvenanceFlag.FAST_PATH},
    )
    assert (gate.evaluate(action).verdict is Verdict.ALLOW) is allowed


@pytest.mark.parametrize("flag", [ProvenanceFlag.UNTRUSTED_CONTENT, ProvenanceFlag.CACHE_REPLAY])
def test_untrusted_and_cache_do_not_bypass(tmp_path, flag):
    gate, _ = _gate(tmp_path, {"device.volume": RiskClass.MODIFY})
    action = ActionRequest(
        run_id="run",
        tool="device.volume",
        risk_class=RiskClass.MODIFY,
        args={"action": "set", "level": 50},
        summary="s",
        provenance={ProvenanceFlag.FAST_PATH, flag},
    )
    assert gate.evaluate(action).verdict is Verdict.NEEDS_APPROVAL


def test_flagged_spoken_request_still_allowed(tmp_path):
    from deskpilot.router import route
    from deskpilot.settings import Settings

    gate, _ = _gate(tmp_path, {"device.brightness": RiskClass.MODIFY})
    gate.mark_risky("prefilter:classifier:risky")
    action = route("установи яркость на шестьдесят", Settings(), "run").action
    assert action is not None
    assert gate.evaluate(action).verdict is Verdict.ALLOW
