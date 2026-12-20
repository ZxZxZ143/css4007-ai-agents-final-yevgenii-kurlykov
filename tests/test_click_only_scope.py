from datetime import UTC, datetime, timedelta

from deskpilot.policy.approvals import ApprovalStatus, ApprovalStore
from deskpilot.policy.types import ActionRequest, ApprovalChannel, RiskClass
from deskpilot.ui.protocol import parse_command


def action(tool="desktop.use", window="w1"):
    return ActionRequest(
        run_id="run",
        tool=tool,
        risk_class=RiskClass.MODIFY,
        args={"window": window},
        summary="Use window",
    )


def test_selection_requires_pending_use_and_consumed_matching_action():
    store = ApprovalStore()
    a = action()
    req = store.request(a, ApprovalChannel.TEXT)
    assert store.select_click_only(req.approval_id)
    assert not store.take_click_only(req.approval_id, a)
    store.resolve_text(req.approval_id, True)
    assert not store.select_click_only(req.approval_id)
    assert not store.consume(req.approval_id, action(window="w2"))
    assert store.consume(req.approval_id, a)
    assert not store.take_click_only(req.approval_id, action(window="w2"))
    assert store.take_click_only(req.approval_id, a)
    assert not store.take_click_only(req.approval_id, a)
    other = store.request(action(tool="desktop.act"), ApprovalChannel.TEXT)
    assert not store.select_click_only(other.approval_id)


def test_expired_selection_cannot_approve():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    current = [now]
    store = ApprovalStore(clock=lambda: current[0])
    a = action()
    req = store.request(a, ApprovalChannel.TEXT)
    current[0] = req.expires_at + timedelta(seconds=1)
    assert not store.select_click_only(req.approval_id)
    assert store.resolve_text(req.approval_id, True) is ApprovalStatus.EXPIRED
    assert not store.consume(req.approval_id, a)


def test_ui_command_contains_only_approval_id():
    assert parse_command({"type": "select_click_only", "approval_id": "abc"}).approval_id == "abc"


def test_ui_text_selection_approves_matching_request(tmp_path):
    import threading

    from test_ui_session import make

    from deskpilot.ui.protocol import ApprovalAsk, ClickOnlySelected, SelectClickOnly

    session, sink, _ = make(tmp_path)
    store = ApprovalStore()
    session._approvals = store
    a = action()
    req = store.request(a, ApprovalChannel.TEXT)
    result = []
    worker = threading.Thread(target=lambda: result.append(session._approve(req)))
    worker.start()
    assert sink.wait(ApprovalAsk).click_only_offer
    session.handle(SelectClickOnly(approval_id="wrong"))
    assert not result
    session.handle(SelectClickOnly(approval_id=req.approval_id))
    assert sink.wait(ClickOnlySelected).approval_id == req.approval_id
    worker.join(5)
    assert result == [True]
    store.resolve_text(req.approval_id, True)
    assert store.consume(req.approval_id, a) and store.take_click_only(req.approval_id, a)
    session.close()


def test_ui_voice_selection_requires_challenge(tmp_path):
    import threading

    from test_ui_session import make

    from deskpilot.ui.protocol import ApprovalAsk, ClickOnlySelected, SelectClickOnly

    session, sink, _ = make(tmp_path)
    store = ApprovalStore()
    session._approvals = store
    a = action()
    req = store.request(a, ApprovalChannel.VOICE)
    result = []
    worker = threading.Thread(target=lambda: result.append(session._approve(req)))
    worker.start()
    sink.wait(ApprovalAsk)
    session.handle(SelectClickOnly(approval_id=req.approval_id))
    sink.wait(ClickOnlySelected)
    from deskpilot.ui.protocol import Approve

    session.handle(Approve(approval_id=req.approval_id))
    assert not result and store.status(req.approval_id) is ApprovalStatus.PENDING
    session.answer_voice(req.approval_id, f"подтверждаю {req.challenge_code}", 1.0)
    worker.join(5)
    assert result == [True]
    assert store.consume(req.approval_id, a) and store.take_click_only(req.approval_id, a)
    session.close()


def test_graph_click_scope_two_invokes_and_dangerous_action(tmp_path, monkeypatch):
    from test_desktop_flows import FINISH, Stage, start
    from test_desktop_tools import APP, box

    original = ApprovalStore.request

    def selected_request(self, action, *args, **kwargs):
        req = original(self, action, *args, **kwargs)
        if action.tool == "desktop.use":
            assert self.select_click_only(req.approval_id)
        return req

    monkeypatch.setattr(ApprovalStore, "request", selected_request)
    stage = Stage(tmp_path)
    win = stage.src.add("Editor", exe=APP)
    clicks = []
    observed = []
    other = stage.src.add("Other", exe=APP, pid=win.pid, front=False)
    for index, name in enumerate(("Alpha", "Beta", "Send")):
        el = stage.uia.add(win, "button", name, actions={"invoke"}, rect=box(index))

        def invoked(name=name):
            clicks.append(name)
            observed.append(
                (
                    stage.runtime.session.clicks(win),
                    stage.runtime.session.clicks(other),
                    stage.runtime.session.controls(win),
                )
            )

        stage.uia.on(el, "invoke", invoked)
    steps = [
        *start(stage),
        stage.do("desktop.act", ref=lambda: stage.ref("Alpha"), action="invoke"),
        stage.call("desktop.elements", window="w1"),
        stage.do("desktop.act", ref=lambda: stage.ref("Beta"), action="invoke"),
        stage.call("desktop.elements", window="w1"),
        stage.do("desktop.act", ref=lambda: stage.ref("Send"), action="invoke"),
        FINISH,
    ]
    flow = stage.run(steps, approver=lambda req: req.tool == "desktop.use")
    assert clicks == ["Alpha", "Beta"]
    assert len(flow.cards) == 2
    assert observed == [(True, False, False), (True, False, False)]
    assert not flow.runtime.session.controls(win)
    assert not flow.runtime.session.clicks(win)  # permissions end with the run
    assert not flow.runtime.has_permission
    assert not flow.runtime.session.clicks(other)


def test_graph_calculator_clear_buttons(tmp_path, monkeypatch):
    from test_desktop_calc_click import WIN
    from test_desktop_flows import FINISH, Stage, start
    from test_desktop_tools import box

    original = ApprovalStore.request

    def select(self, a, *args, **kwargs):
        req = original(self, a, *args, **kwargs)
        if a.tool == "desktop.use":
            assert self.select_click_only(req.approval_id)
        return req

    monkeypatch.setattr(ApprovalStore, "request", select)
    stage = Stage(tmp_path)
    win = stage.src.add("Calculator", exe="calculatorapp.exe", class_name="CalcFrame")
    win = stage.src.update(win.hwnd, image=WIN.image)
    clicks = []
    for i, (name, ident) in enumerate(
        (("Clear entry", "clearEntryButton"), ("Clear", "clearButton"))
    ):
        el = stage.uia.add(
            win, "button", name, actions={"invoke"}, rect=box(i), automation_id=ident
        )
        stage.uia.on(el, "invoke", lambda name=name: clicks.append(name))
    steps = [
        *start(stage),
        stage.do("desktop.act", ref=lambda: stage.ref("Clear entry"), action="invoke"),
        stage.call("desktop.elements", window="w1"),
        stage.do("desktop.act", ref=lambda: stage.ref("Clear"), action="invoke"),
        FINISH,
    ]
    flow = stage.run(steps, approver=lambda req: req.tool == "desktop.use")
    assert clicks == ["Clear entry", "Clear"]
    assert len(flow.cards) == 1


def test_graph_click_scope_rejects_other_operations(tmp_path, monkeypatch):
    from test_desktop_flows import FINISH, Stage, start
    from test_desktop_tools import APP, box

    original = ApprovalStore.request

    def select(self, a, *args, **kwargs):
        req = original(self, a, *args, **kwargs)
        if a.tool == "desktop.use":
            assert self.select_click_only(req.approval_id)
        return req

    monkeypatch.setattr(ApprovalStore, "request", select)
    stage = Stage(tmp_path)
    win = stage.src.add("Editor", exe=APP)
    stage.uia.add(win, "listitem", "Item", actions={"invoke"}, rect=box(0))
    stage.uia.add(win, "edit", "Text", actions={"set_text"}, rect=box(1))
    flow = stage.run(
        [
            *start(stage),
            stage.do("desktop.act", ref=lambda: stage.ref("Item"), action="invoke"),
            stage.do("desktop.set_text", ref=lambda: stage.ref("Text"), text="hello"),
            stage.call("desktop.look", window="w1"),
            stage.call("desktop.key", window="w1", chord="tab"),
            FINISH,
        ]
    )
    messages = flow.model.received[-1]
    outcomes = {getattr(m, "tool_call_id", ""): str(m.content) for m in messages}
    assert "click_only_window" in outcomes["call_desktop__use"]
    for tool in ("act", "set_text", "key"):
        assert "Invalid call:" in outcomes[f"call_desktop__{tool}"]
    assert not stage.input.events
