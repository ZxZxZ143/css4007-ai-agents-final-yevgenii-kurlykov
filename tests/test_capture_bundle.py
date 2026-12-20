import pytest
from test_desktop_flows import FINISH, Stage, start
from test_desktop_tools import APP

from deskpilot.policy.approvals import ApprovalStore


@pytest.mark.parametrize("selected", [False, True])
def test_bundle_only_with_explicit_choice(tmp_path, monkeypatch, selected):
    original = ApprovalStore.request

    def select(self, action, *args, **kwargs):
        req = original(self, action, *args, **kwargs)
        if action.tool == "desktop.use" and selected:
            assert self.select_capture_bundle(req.approval_id)
            assert not self.select_click_only(req.approval_id)
            assert not self.select_capture_bundle(req.approval_id)
        return req

    monkeypatch.setattr(ApprovalStore, "request", select)
    stage = Stage(tmp_path)
    win = stage.src.add("Editor", exe=APP)
    seen = []

    def observe(_messages):
        other = stage.src.add("Other", exe="other.exe")
        seen.append(
            (
                stage.runtime.session.controls(win),
                stage.runtime.session.captures(win),
                stage.runtime.session.captures(other),
            )
        )
        return FINISH

    flow = stage.run([*start(stage), observe], approver=lambda req: True)
    assert seen == [(True, selected, False)]
    assert not flow.runtime.session.captures(win)  # cleared when the request ends


@pytest.mark.parametrize("selected", [False, True])
def test_picture_gate_after_choice(tmp_path, monkeypatch, selected):
    original = ApprovalStore.request

    def select(self, action, *args, **kwargs):
        req = original(self, action, *args, **kwargs)
        if action.tool == "desktop.use" and selected:
            assert self.select_capture_bundle(req.approval_id)
        return req

    monkeypatch.setattr(ApprovalStore, "request", select)
    stage = Stage(tmp_path)
    stage.src.add("Editor", exe=APP)
    flow = stage.run(
        [*start(stage), stage.call("desktop.look", window="w1"), FINISH], approver=lambda req: True
    )
    assert len(flow.cards) == (1 if selected else 2)


def test_bundle_expiry_denial_and_binding():
    from datetime import UTC, datetime, timedelta

    from test_click_only_scope import action

    from deskpilot.policy.approvals import ApprovalStatus
    from deskpilot.policy.types import ApprovalChannel

    now = [datetime(2026, 1, 1, tzinfo=UTC)]
    store = ApprovalStore(clock=lambda: now[0])
    a = action()
    req = store.request(a, ApprovalChannel.TEXT)
    assert store.select_capture_bundle(req.approval_id)
    assert store.resolve_text(req.approval_id, False) is ApprovalStatus.DENIED
    assert not store.consume(req.approval_id, a)
    assert not store.take_capture_bundle(req.approval_id, a)
    req = store.request(a, ApprovalChannel.TEXT)
    now[0] = req.expires_at + timedelta(seconds=1)
    assert not store.select_capture_bundle(req.approval_id)
    assert store.resolve_text(req.approval_id, True) is ApprovalStatus.EXPIRED
    assert not store.consume(req.approval_id, a)


@pytest.mark.parametrize("fallback", [False, True])
def test_bundle_voice_requires_challenge_or_text_fallback(tmp_path, fallback):
    import threading

    from test_click_only_scope import action
    from test_ui_session import make

    from deskpilot.policy.approvals import ApprovalStatus
    from deskpilot.policy.types import ApprovalChannel
    from deskpilot.ui.protocol import (
        ApprovalAsk,
        ApprovalFallback,
        Approve,
        CaptureBundleSelected,
        SelectCaptureBundle,
    )

    session, sink, _ = make(tmp_path)
    store = ApprovalStore()
    session._approvals = store
    a = action()
    req = store.request(a, ApprovalChannel.VOICE)
    result = []
    worker = threading.Thread(target=lambda: result.append(session._approve(req)))
    worker.start()
    sink.wait(ApprovalAsk)
    session.handle(SelectCaptureBundle(approval_id=req.approval_id))
    sink.wait(CaptureBundleSelected)
    session.handle(Approve(approval_id=req.approval_id))
    assert not result and store.status(req.approval_id) is ApprovalStatus.PENDING
    if fallback:
        session.answer_voice(req.approval_id, "unclear", 0.1)
        sink.wait(ApprovalFallback)
        session.handle(Approve(approval_id=req.approval_id))
        worker.join(5)
        assert result == [True]
        store.resolve_text(req.approval_id, True)
    else:
        session.answer_voice(req.approval_id, f"подтверждаю {req.challenge_code}", 1.0)
        worker.join(5)
        assert result == [True]
    assert store.consume(req.approval_id, a)
    assert store.take_capture_bundle(req.approval_id, a)
    assert not store.take_capture_bundle(req.approval_id, a)
    session.close()
