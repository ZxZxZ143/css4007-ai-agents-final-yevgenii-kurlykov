from pathlib import Path

from deskpilot.policy.approvals import ApprovalStore


def test_selected_tab_permission_ends_with_run(tmp_path, monkeypatch):
    from test_desktop_flows import FINISH, Stage, start
    from test_desktop_tools import APP, box

    original = ApprovalStore.request

    def select(self, action, *args, **kwargs):
        req = original(self, action, *args, **kwargs)
        if action.tool == "desktop.use":
            assert self.select_click_only(req.approval_id)
        return req

    monkeypatch.setattr(ApprovalStore, "request", select)
    stage = Stage(tmp_path)
    win = stage.src.add("Editor", exe=APP)
    selected = []
    from deskpilot.desktop.uia import role_of

    tab = stage.uia.add(win, role_of(50019), "Library", actions={"select"}, rect=box(0))
    stage.uia.on(tab, "select", lambda: selected.append(True))
    stage.uia.add(win, "link", "Link", actions={"select"}, rect=box(1))
    stage.uia.add(win, "tab", "Delete", actions={"select"}, rect=box(2))
    flow = stage.run(
        [
            *start(stage),
            stage.do("desktop.act", ref=lambda: stage.ref("Library"), action="select"),
            stage.call("desktop.elements", window="w1"),
            stage.do("desktop.act", ref=lambda: stage.ref("Link"), action="select"),
            stage.do("desktop.act", ref=lambda: stage.ref("Delete"), action="select"),
            FINISH,
        ],
        approver=lambda req: req.tool == "desktop.use",
    )
    assert selected == [True], str(flow.model.received[-1])
    assert not flow.runtime.session.clicks(win)
    assert len(flow.cards) == 1


def test_permission_labels_are_explicit():
    text = Path("ui/app/app.js").read_text(encoding="utf-8")
    assert "кнопки и выбор обычных вкладок" in text
    assert "buttons and selection of normal tabs" in text
