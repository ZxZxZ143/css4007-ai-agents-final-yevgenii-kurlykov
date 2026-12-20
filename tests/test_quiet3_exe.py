from deskpilot.adapters.trusted_exe import trusted_exe
from deskpilot.policy.launch import CatalogEntry, Decision


def test_refuses_non_windows_and_unverified_package(monkeypatch):
    from deskpilot.adapters import trusted_exe as module

    monkeypatch.setattr(module.sys, "platform", "linux")
    assert not trusted_exe("open steam", CatalogEntry("Steam", "id", "id"), Decision("exe"))
    assert not trusted_exe("open steam", CatalogEntry("Steam", "id", "id"), Decision("packaged"))


def test_windows_execution_and_failures(monkeypatch):
    from types import SimpleNamespace

    from deskpilot.adapters import trusted_exe as module

    path = r"C:\Program Files (x86)\Steam\steam.exe"
    entry = CatalogEntry("Steam", "steam", "steam", path)
    decision = Decision("exe", real=path)
    state = {"closed": [], "calls": [], "fail": False, "signature": True, "redirect": False}

    class Function:
        def __init__(self, fn):
            self.fn = fn

        def __call__(self, *args):
            return self.fn(*args)

    def folder(_hwnd, kind, _token, _flags, buf):
        buf.value = r"C:\Program Files (x86)" if kind == 0x2A else r"C:\Program Files"
        return 0

    def create(*args):
        if state["fail"] and args[0] == path:
            return module.ctypes.c_void_p(-1).value
        return len(state["closed"]) + len(state["calls"]) + 100

    shell = SimpleNamespace(SHGetFolderPathW=Function(folder))
    kernel = SimpleNamespace(
        CreateFileW=Function(create), CloseHandle=Function(lambda h: state["closed"].append(h))
    )
    monkeypatch.setattr(module.sys, "platform", "win32")
    monkeypatch.setattr(
        module.ctypes,
        "WinDLL",
        lambda name, **_: shell if name == "shell32" else kernel,
        raising=False,
    )
    monkeypatch.setattr(module.os.path, "isfile", lambda _: True)
    monkeypatch.setattr(module.os.path, "realpath", lambda p: p + "x" if state["redirect"] else p)
    monkeypatch.setattr(module, "verify_publisher_signature", lambda _: state["signature"])
    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **kw: state["calls"].append((a, kw)))

    assert trusted_exe("open steam", entry, decision, start=True)
    assert state["calls"] == [
        (([path],), {"executable": path, "cwd": r"C:\Program Files (x86)\Steam", "shell": False})
    ]
    assert len(state["closed"]) == 3
    state["calls"].clear()
    state["closed"].clear()
    state["fail"] = True
    assert not trusted_exe("open steam", entry, decision, start=True)
    assert len(state["closed"]) == 2
    state["fail"] = False
    state["signature"] = False
    state["closed"].clear()
    assert not trusted_exe("open steam", entry, decision, start=True)
    assert len(state["closed"]) == 3
    state["redirect"] = True
    assert not trusted_exe("open steam", entry, decision, start=True)
    assert not state["calls"]
