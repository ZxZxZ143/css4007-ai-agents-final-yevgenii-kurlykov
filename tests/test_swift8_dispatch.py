import sys
from types import SimpleNamespace

import pytest

from deskpilot.adapters.base import ToolError
from deskpilot.adapters.desktop_models import ActArgs
from deskpilot.adapters.desktop_tools import DesktopTools, _Eval
from deskpilot.policy import RiskClass


def setup(monkeypatch, caption="minimize", risk=RiskClass.DANGEROUS, controls=True):
    calls = []
    rt = SimpleNamespace(mode="real", session=SimpleNamespace(controls=lambda _: controls))
    rt.check_run = lambda: None
    rt.spend = lambda x: calls.append(("spend", x))
    rt.check_takeover = lambda: calls.append(("takeover",))
    rt.drop_shots = lambda wid: calls.append(("drop", wid))
    tools = DesktopTools(rt)
    el = SimpleNamespace(enabled=True)
    ev = _Eval(risk, (1,), SimpleNamespace(), "w1", el)
    monkeypatch.setattr(tools, "_eval_element", lambda *_: ev)
    monkeypatch.setattr(tools, "_with_entered", lambda x: x)
    monkeypatch.setattr(tools, "_authorized", lambda *a: calls.append(("authorized",)))
    monkeypatch.setitem(
        sys.modules,
        "deskpilot.desktop.caption",
        SimpleNamespace(
            caption_action=lambda *_: caption,
            perform_caption=lambda *args: calls.append(("native", args[-1])) or True,
        ),
    )
    return tools, calls


def test_native_dispatch(monkeypatch):
    tools, calls = setup(monkeypatch)
    args = ActArgs(ref="e1", action="invoke")
    result = tools.act(args, None)
    assert result.verified
    assert calls == [
        ("authorized",),
        ("spend", "actions"),
        ("takeover",),
        ("native", "minimize"),
        ("drop", "w1"),
    ]


@pytest.mark.parametrize(
    "caption,controls,risk",
    [
        (None, True, RiskClass.DANGEROUS),
        ("close", True, RiskClass.DANGEROUS),
        ("minimize", False, RiskClass.DANGEROUS),
        ("minimize", True, RiskClass.FORBIDDEN),
    ],
)
def test_spoof_and_close_keep_policy(monkeypatch, caption, controls, risk):
    tools, _ = setup(monkeypatch, caption, risk, controls)
    ev = tools._eval_act(ActArgs(ref="e1", action="invoke"))
    assert ev.caption is None and ev.risk is risk


def test_stale_authorization_blocks_native(monkeypatch):
    tools, calls = setup(monkeypatch)

    def reject(*_):
        raise ToolError("permission", "changed")

    monkeypatch.setattr(tools, "_authorized", reject)
    with pytest.raises(ToolError):
        tools.act(ActArgs(ref="e1", action="invoke"), None)
    assert not calls


def test_real_authorization_rejects_lost_proof(monkeypatch):
    tools, calls = setup(monkeypatch)
    remembered = {}
    tools.rt.remember = lambda key, risk, sig: remembered.update(key=key, risk=risk, sig=sig)
    tools.rt.recall = lambda key: (remembered["risk"], remembered["sig"])
    monkeypatch.setattr(tools, "_authorized", DesktopTools._authorized.__get__(tools))
    args = ActArgs(ref="e1", action="invoke")
    tools._record("desktop.act", args, tools._eval_act(args))
    monkeypatch.setitem(
        sys.modules, "deskpilot.desktop.caption", SimpleNamespace(caption_action=lambda *_: None)
    )
    monkeypatch.setattr(tools, "_perform", lambda *_: pytest.fail("UIA fallback"))
    with pytest.raises(ToolError):
        tools.act(args, None)
    assert not calls


def test_native_failure_never_falls_back(monkeypatch):
    tools, calls = setup(monkeypatch)
    monkeypatch.setitem(
        sys.modules,
        "deskpilot.desktop.caption",
        SimpleNamespace(caption_action=lambda *_: "minimize", perform_caption=lambda *_: False),
    )
    monkeypatch.setattr(tools, "_perform", lambda *_: pytest.fail("UIA fallback"))
    with pytest.raises(ToolError):
        tools.act(ActArgs(ref="e1", action="invoke"), None)
    assert not any(call[0] == "drop" for call in calls)
