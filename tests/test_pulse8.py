from dataclasses import replace

from test_desktop_tools import Rig, box, settings_window


def test_delayed_toggle_is_verified_after_settle(tmp_path):
    rig = Rig(tmp_path)
    wid, elements = settings_window(rig)
    ref = rig.refs(wid)["Dark mode"]
    original = rig.uia.read
    old = elements["Dark mode"]
    reads = []
    performed = []
    perform = rig.uia.perform

    def mark_perform(*args):
        perform(*args)
        performed.append(True)

    rig.uia.perform = mark_perform

    def delayed(win, key):
        result = original(win, key)
        if performed:
            reads.append(key)
        return old if performed and len(reads) == 1 else result

    rig.uia.read = delayed
    result = rig.call("desktop.act", ref=ref, action="toggle")
    assert result.data["verified"] is True
    assert len(reads) >= 2


def test_replaced_identity_cannot_verify_delayed_toggle(tmp_path):
    rig = Rig(tmp_path)
    wid, elements = settings_window(rig)
    ref = rig.refs(wid)["Dark mode"]
    old = elements["Dark mode"]
    original = rig.uia.read
    reads = []
    performed = []
    perform = rig.uia.perform

    def mark_perform(*args):
        perform(*args)
        performed.append(True)

    rig.uia.perform = mark_perform
    identities = []
    identity = rig.uia.recovery_identity

    def delayed(win, key):
        result = original(win, key)
        if performed:
            reads.append(key)
        return old if performed and len(reads) == 1 else result

    def replaced(win, key):
        identities.append(key)
        return "replacement" if performed else identity(win, key)

    rig.uia.read = delayed
    rig.uia.recovery_identity = replaced
    result = rig.call("desktop.act", ref=ref, action="toggle")
    assert result.data["verified"] is False


def test_invoked_tab_only_verified_on_selection_transition(tmp_path):
    rig = Rig(tmp_path)
    wid, win = rig.open_app()
    tab = rig.uia.add(win, "tab", "Details", actions={"invoke"}, rect=box(0), selected=False)
    rig.allow(wid)
    ref = rig.refs(wid)["Details"]

    def effect():
        items = rig.uia._elements[win.hwnd]
        items[:] = [replace(item, selected=True) if item.key == tab.key else item for item in items]

    rig.uia._effects[(tab.key, "invoke")] = [effect]
    result = rig.call("desktop.act", ref=ref, action="invoke")
    assert result.data["verified"] is True


def test_missing_element_after_settle_cannot_verify(tmp_path):
    rig = Rig(tmp_path)
    wid, elements = settings_window(rig)
    ref = rig.refs(wid)["Dark mode"]
    old = elements["Dark mode"]
    original = rig.uia.read
    perform = rig.uia.perform
    performed = []
    reads = []

    def mark_perform(*args):
        perform(*args)
        performed.append(True)

    def missing(win, key):
        if not performed:
            return original(win, key)
        reads.append(key)
        return old if len(reads) == 1 else None

    rig.uia.perform = mark_perform
    rig.uia.read = missing
    result = rig.call("desktop.act", ref=ref, action="toggle")
    assert len(reads) == 2
    assert result.data["verified"] is False


def test_tab_unrelated_effect_cannot_verify_invoke(tmp_path):
    rig = Rig(tmp_path)
    wid, win = rig.open_app()
    tab = rig.uia.add(win, "tab", "Details", actions={"invoke"}, rect=box(0), selected=False)
    other = rig.uia.add(win, "text", "Status", rect=box(1))
    rig.allow(wid)
    ref = rig.refs(wid)["Details"]

    def effect():
        items = rig.uia._elements[win.hwnd]
        items[:] = [
            replace(item, name="Updated") if item.key == other.key else item for item in items
        ]

    rig.uia._effects[(tab.key, "invoke")] = [effect]
    result = rig.call("desktop.act", ref=ref, action="invoke")
    assert result.data["verified"] is False


def test_user_activity_during_fresh_read_cannot_verify(tmp_path):
    rig = Rig(tmp_path)
    wid, elements = settings_window(rig)
    ref = rig.refs(wid)["Dark mode"]
    old = elements["Dark mode"]
    original = rig.uia.read
    perform = rig.uia.perform
    performed = []
    reads = []
    active = []

    def mark_perform(*args):
        perform(*args)
        performed.append(True)

    def delayed(win, key):
        result = original(win, key)
        if performed:
            reads.append(key)
            if len(reads) == 1:
                return old
            active.append(True)
        return result

    rig.uia.perform = mark_perform
    rig.uia.read = delayed
    rig.input.user_active = lambda: bool(active)
    result = rig.call("desktop.act", ref=ref, action="toggle")
    assert len(reads) == 2
    assert result.data["verified"] is False


def test_already_selected_target_is_verified_after_transient_read(tmp_path):
    rig = Rig(tmp_path)
    wid, win = rig.open_app()
    tab = rig.uia.add(win, "tab", "Details", actions={"select"}, rect=box(0), selected=True)
    rig.allow(wid)
    ref = rig.refs(wid)["Details"]
    original_read = rig.uia.read
    original_perform = rig.uia.perform
    performed = []
    reads = []

    def mark_perform(*args):
        original_perform(*args)
        performed.append(True)

    def transient(win, key):
        result = original_read(win, key)
        if performed:
            reads.append(key)
            if len(reads) == 1:
                return replace(tab, selected=False)
        return result

    rig.uia.perform = mark_perform
    rig.uia.read = transient
    result = rig.call("desktop.act", ref=ref, action="select")
    assert len(reads) == 2
    assert result.data["verified"] is True
