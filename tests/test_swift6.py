import sys
import types

import pytest

from deskpilot.adapters import launcher


def test_fresh_query_reads_only_matching_properties(monkeypatch):
    reads = []

    class Item:
        def __init__(self, name):
            self.Name = name
            self.Path = name

        def ExtendedProperty(self, prop):
            reads.append((self.Name, prop))
            return ""

    entries = [Item("Chrome"), Item("Chrome Desktop"), Item("Unrelated")]
    items = types.SimpleNamespace(Count=len(entries), Item=lambda i: entries[i])
    shell = types.SimpleNamespace(NameSpace=lambda _: types.SimpleNamespace(Items=lambda: items))
    client = types.SimpleNamespace(
        CreateObject=lambda _: shell, dynamic=types.SimpleNamespace(Dispatch=lambda x: x)
    )
    fake = types.SimpleNamespace(
        CoInitialize=lambda: None, CoUninitialize=lambda: None, client=client
    )
    monkeypatch.setitem(sys.modules, "comtypes", fake)
    monkeypatch.setitem(sys.modules, "comtypes.client", client)
    result = launcher._read_apps_folder("Chrome")
    assert [entry.name for entry in result] == ["Chrome", "Chrome Desktop"]
    assert len(reads) == 6
    assert all(name != "Unrelated" for name, _ in reads)


def test_fresh_query_fails_closed_when_name_unreadable(monkeypatch):
    items = types.SimpleNamespace(Count=1, Item=lambda _: (_ for _ in ()).throw(RuntimeError()))
    shell = types.SimpleNamespace(NameSpace=lambda _: types.SimpleNamespace(Items=lambda: items))
    client = types.SimpleNamespace(
        CreateObject=lambda _: shell, dynamic=types.SimpleNamespace(Dispatch=lambda x: x)
    )
    fake = types.SimpleNamespace(
        CoInitialize=lambda: None, CoUninitialize=lambda: None, client=client
    )
    monkeypatch.setitem(sys.modules, "comtypes", fake)
    monkeypatch.setitem(sys.modules, "comtypes.client", client)
    with pytest.raises(RuntimeError):
        launcher._read_apps_folder("Chrome")
