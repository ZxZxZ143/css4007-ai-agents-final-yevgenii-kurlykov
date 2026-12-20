import os
import sys
import zipfile
from pathlib import Path

import pytest
from test_adapters_files import Env

from deskpilot.policy import PolicyDenied, Verdict

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")


def test_archive_requires_approval_and_is_verified(tmp_path: Path):
    env = Env(tmp_path)
    src = env.root / "hello.txt"
    src.write_bytes(b"hello")
    action = env.registry.build_action("run1", "files.archive", {"path": str(src)})
    assert action.paths == (str(src), str(src) + ".zip")
    assert env.gate.evaluate(action).verdict is Verdict.NEEDS_APPROVAL
    with pytest.raises(PolicyDenied):
        env.gate.authorize(action)
    out = env.run("files.archive", path=str(src))
    assert out.ok and out.verify and out.verify.ok
    with zipfile.ZipFile(str(src) + ".zip") as archive:
        assert archive.namelist() == ["hello.txt"]
        assert archive.read("hello.txt") == b"hello"
    assert not env.run("files.archive", path=str(src)).ok


def test_archive_rejects_hardlink_and_directories(tmp_path: Path):
    env = Env(tmp_path)
    src = env.root / "a.txt"
    src.write_bytes(b"data")
    os.link(src, env.root / "b.txt")
    assert not env.run("files.archive", path=str(src)).ok
    folder = env.root / "folder"
    folder.mkdir()
    assert not env.run("files.archive", path=str(folder)).ok
    assert not Path(str(src) + ".zip").exists()


def test_partial_archive_is_deleted_and_parent_cannot_move(tmp_path: Path, monkeypatch):
    from deskpilot.adapters.files import _locked_archive_parent

    env = Env(tmp_path)
    src = env.root / "input.txt"
    src.write_text("hello")
    with _locked_archive_parent(env.root), pytest.raises(OSError):
        env.root.rename(tmp_path / "moved")
    moved = tmp_path / "moved"
    env.root.rename(moved)
    moved.rename(env.root)

    def fail(*args, **kwargs):
        raise OSError("injected")

    monkeypatch.setattr(zipfile.ZipFile, "writestr", fail)
    result = env.run("files.archive", path=str(src))
    assert not result.ok
    assert not Path(str(src) + ".zip").exists()
    assert src.read_text() == "hello"
