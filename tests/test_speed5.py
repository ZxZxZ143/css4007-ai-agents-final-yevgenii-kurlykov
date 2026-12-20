from test_desktop_uia import BUTTON, FakeBackend, make_layer, raw

from deskpilot.desktop import uia
from deskpilot.desktop.types import MAX_ELEMENTS


def test_snapshot_converts_each_raw_once(monkeypatch):
    items = [raw(BUTTON, f"button {i}", patterns=frozenset({"invoke"})) for i in range(450)]
    backend = FakeBackend(items)
    layer, win, _ = make_layer(backend)
    original = uia.to_element
    calls = []

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(uia, "to_element", counted)
    try:
        snapshot = layer.snapshot(win)
        assert len(calls) == 450
        assert len(snapshot.elements) == MAX_ELEMENTS
        assert snapshot.truncated
        assert len({element.key for element in snapshot.elements}) == MAX_ELEMENTS
    finally:
        layer.close()
