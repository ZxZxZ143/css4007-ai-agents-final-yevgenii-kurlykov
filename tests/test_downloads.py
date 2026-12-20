import subprocess
import sys
from pathlib import Path

import pytest

from deskpilot.adapters import ToolError
from deskpilot.adapters import downloads as dl
from deskpilot.adapters.downloads import download_dir, safe_name, store
from deskpilot.policy import PathPolicy
from deskpilot.settings import Settings

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")


class Env:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.sandbox = tmp / "sandbox"
        self.sandbox.mkdir()
        self.settings = Settings(sandbox_dir=self.sandbox, allowed_roots=())
        self.policy = PathPolicy([], self.sandbox, settings_dir=tmp / "settings")
        self.folder = download_dir(self.settings)

    def temp(self, data: bytes = b"hello", name: str = "t.tmp") -> Path:
        path = self.tmp / name
        path.write_bytes(data)
        return path

    def store(self, suggested: str, data: bytes = b"hello") -> dl.StoredFile:
        return store(self.temp(data), suggested, self.settings, self.policy)

    def refused(self, suggested: str, data: bytes = b"hello", kind: str = "permission") -> None:
        temp = self.temp(data)
        with pytest.raises(ToolError) as err:
            store(temp, suggested, self.settings, self.policy)
        assert err.value.kind == kind
        assert not temp.exists()
        assert list(self.folder.iterdir()) == []


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def test_download_dir_sandbox(env: Env) -> None:
    assert env.folder == env.sandbox / "Downloads"
    assert env.folder.is_dir()


def test_download_dir_outside_policy_is_denied(env: Env) -> None:
    other = Settings(sandbox_dir=env.tmp / "elsewhere", allowed_roots=())
    temp = env.temp()
    with pytest.raises(ToolError) as err:
        store(temp, "a.txt", other, env.policy)
    assert err.value.kind == "permission"
    assert not temp.exists()


def test_download_dir_real_known_folder_not_created_in_tests() -> None:
    # without a sandbox the real known folder is used; only inspect the choice, never write
    folder = dl._known_folder(dl.DOWNLOADS_FOLDER_ID)
    assert folder is None or Path(folder).name


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("report.pdf", "report.pdf"),
        ("..\\..\\Windows\\evil.txt", "evil.txt"),
        ("a/b/c.txt", "c.txt"),
        ("C:\\Users\\x\\y.txt", "y.txt"),
        ("\\\\host\\share\\z.txt", "z.txt"),
        ("a\u202etxt.pdf", "atxt.pdf"),
        ("a\u200bb\x00c\x1f.txt", "abc.txt"),
        ("note.txt:secret", "note.txt_secret"),
        ("note.txt::$DATA", "note.txt__$DATA"),
        ('a<b>c"d|e?f*.txt', "a_b_c_d_e_f_.txt"),
        ("name. . .", "name"),
        (".hidden", "hidden"),
        ("...", "download"),
        ("", "download"),
        ("/", "download"),
        ("\uff21\uff22.txt", "AB.txt"),
        ("CON", "_CON"),
        ("nul.txt", "_nul.txt"),
        ("COM1.tar.gz", "_COM1.tar.gz"),
        ("com\u00b9.txt", "_com1.txt"),
        ("lpt9 .txt", "_lpt9 .txt"),
        ("console.txt", "console.txt"),
        (
            "\u0434\u043e\u043a\u0443\u043c\u0435\u043d\u0442.pdf",
            "\u0434\u043e\u043a\u0443\u043c\u0435\u043d\u0442.pdf",
        ),
    ],
)
def test_safe_name(raw: str, expected: str) -> None:
    assert safe_name(raw) == expected


def test_safe_name_long_keeps_extension() -> None:
    out = safe_name("a" * 500 + ".pdf")
    assert len(out) == dl.MAX_NAME_CHARS
    assert out.endswith(".pdf")
    assert len(safe_name("b" * 500)) == dl.MAX_NAME_CHARS
    assert len(safe_name("c" * 200 + "." + "x" * 100)) == dl.MAX_NAME_CHARS


@pytest.mark.parametrize(
    "raw",
    ["a\\b", "..", "x:y", "con.txt", "\u202e", "a" * 300, "\ud800x", "tab\tname.txt", " lead"],
)
def test_safe_name_is_single_harmless_component(raw: str) -> None:
    out = safe_name(raw)
    assert out and out == Path(out).name
    assert not set(out) & set('\\/:*?"<>|')
    assert not out.endswith((".", " ")) and not out.startswith(".")
    assert all(ord(c) >= 32 for c in out)


@pytest.mark.parametrize(
    "name",
    [
        "a.exe", "A.EXE", "a.msi", "a.msix", "a.appx", "a.bat", "a.cmd", "a.com", "a.scr",
        "a.pif", "a.ps1", "a.psm1", "a.vbs", "a.vbe", "a.js", "a.jse", "a.wsf", "a.wsh",
        "a.hta", "a.cpl", "a.dll", "a.sys", "a.drv", "a.lnk", "a.url", "a.reg", "a.jar",
        "a.inf", "a.scf", "a.iso", "a.img", "a.vhd", "a.vhdx", "a.chm", "a.msc", "a.gadget",
        "a.application", "a.appref-ms", "a.settingcontent-ms", "a.diagcab", "a.xll",
        "a.docm", "a.xlsm", "a.pptm", "a.dotm", "a.xlam",
        "report.pdf.exe", "x.exe.", "x.exe ", "a\u202etxt.exe",
    ],
)  # fmt: skip
def test_blocked_types_refused(env: Env, name: str) -> None:
    env.refused(name)


def test_mz_header_refused_whatever_the_name(env: Env) -> None:
    env.refused("picture.png", data=b"MZ\x90\x00rest")


def test_harmless_types_stored(env: Env) -> None:
    for name in ("a.pdf", "b.txt", "c.zip", "invoice.example.com.pdf", "report.exe.pdf"):
        assert env.store(name).name == name


def test_hard_deny_pattern_refused(env: Env) -> None:
    env.refused("key.pem")
    env.refused("server.key")
    env.refused("id_rsa")


def test_empty_and_missing_refused(env: Env) -> None:
    env.refused("a.txt", data=b"", kind="invalid_args")
    with pytest.raises(ToolError) as err:
        store(env.tmp / "nope", "a.txt", env.settings, env.policy)
    assert err.value.kind == "not_found"


def test_size_limit_checked_before_move(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dl, "MAX_DOWNLOAD_BYTES", 10)
    env.refused("big.bin", data=b"x" * 11, kind="invalid_args")
    assert env.store("ok.bin", data=b"x" * 10).size == 10


def test_size_growing_during_copy_is_cleaned(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dl, "CHUNK", 4)
    monkeypatch.setattr(dl, "MAX_DOWNLOAD_BYTES", 10)
    monkeypatch.setattr(dl, "_inspect_source", lambda _t: 1)
    env.refused("big.bin", data=b"x" * 11, kind="invalid_args")


def test_store_success(env: Env) -> None:
    temp = env.temp(b"hello")
    out = store(temp, "doc.txt", env.settings, env.policy)
    assert out.path == env.folder / "doc.txt"
    assert (out.name, out.size, out.renamed) == ("doc.txt", 5, False)
    assert out.path.read_bytes() == b"hello"
    assert not temp.exists()


def test_renamed_flag_when_sanitized(env: Env) -> None:
    out = env.store("..\\x.txt")
    assert out.name == "x.txt" and out.renamed


def test_mark_of_the_web(env: Env) -> None:
    out = env.store("doc.txt")
    with open(f"{out.path}:Zone.Identifier", "rb") as fh:
        text = fh.read().decode("ascii")
    assert text == "[ZoneTransfer]\r\nZoneId=3\r\n"
    assert "http" not in text


def test_mark_failure_removes_file(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_p: Path) -> None:
        raise OSError("C:\\secret\\detail")

    monkeypatch.setattr(dl, "_mark_of_the_web", boom)
    temp = env.temp()
    with pytest.raises(ToolError) as err:
        store(temp, "a.txt", env.settings, env.policy)
    assert err.value.kind == "internal"
    assert "secret" not in err.value.message
    assert not temp.exists()
    assert list(env.folder.iterdir()) == []


def test_midway_copy_failure_leaves_nothing(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_t: Path, _fd: int) -> int:
        raise OSError("disk detail")

    monkeypatch.setattr(dl, "_copy", boom)
    # the descriptor is not closed by the patched _copy; close it through the real path
    real_open = dl._create_exclusive
    fds: list[int] = []

    def tracked(policy: PathPolicy, folder: Path, name: str) -> tuple[Path, int]:
        target, fd = real_open(policy, folder, name)
        fds.append(fd)
        return target, fd

    monkeypatch.setattr(dl, "_create_exclusive", tracked)
    temp = env.temp()
    with pytest.raises(ToolError) as err:
        store(temp, "a.txt", env.settings, env.policy)
    assert err.value.kind == "internal"
    import os

    os.close(fds[0])
    assert not temp.exists()


def test_collisions_never_overwrite(env: Env) -> None:
    (env.folder / "a.txt").write_text("old")
    (env.folder / "a (1).txt").write_text("old1")
    out = env.store("a.txt")
    assert out.name == "a (2).txt" and out.renamed
    assert (env.folder / "a.txt").read_text() == "old"
    assert (env.folder / "a (1).txt").read_text() == "old1"
    assert env.store("a.txt").name == "a (3).txt"


def test_collision_without_extension(env: Env) -> None:
    env.store("README")
    assert env.store("README").name == "README (1)"


def test_collision_bound(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dl, "MAX_COLLISIONS", 2)
    for n in ("a.txt", "a (1).txt", "a (2).txt"):
        (env.folder / n).write_text("old")
    temp = env.temp()
    with pytest.raises(ToolError) as err:
        store(temp, "a.txt", env.settings, env.policy)
    assert err.value.kind == "invalid_args"
    assert not temp.exists()
    assert sorted(p.name for p in env.folder.iterdir()) == ["a (1).txt", "a (2).txt", "a.txt"]


def test_race_loses_to_existing_file(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    # a file appears between the name choice and creation: exclusive create must not clobber
    real_checked = dl._checked

    def racing(policy: PathPolicy, path: Path) -> Path:
        out = real_checked(policy, path)
        if path.name == "r.txt" and not out.exists():
            out.write_text("winner")
        return out

    monkeypatch.setattr(dl, "_checked", racing)
    out = env.store("r.txt")
    assert out.name == "r (1).txt"
    assert (env.folder / "r.txt").read_text() == "winner"


def _junction(link: Path, target: Path) -> None:
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True
    )
    if result.returncode != 0:
        pytest.skip("cannot create junction")


def test_downloads_junction_escape_refused(env: Env) -> None:
    outside = env.tmp / "outside"
    outside.mkdir()
    env.folder.rmdir()
    _junction(env.folder, outside)
    temp = env.temp()
    with pytest.raises(ToolError) as err:
        store(temp, "a.txt", env.settings, env.policy)
    assert err.value.kind == "permission"
    assert list(outside.iterdir()) == []
    assert not temp.exists()


def test_junction_swapped_after_folder_check(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    outside = env.tmp / "outside"
    outside.mkdir()
    real_dir = dl.download_dir

    def swapping(settings: Settings) -> Path:
        folder = real_dir(settings)
        folder.rmdir()
        _junction(folder, outside)
        return folder

    monkeypatch.setattr(dl, "download_dir", swapping)
    temp = env.temp()
    with pytest.raises(ToolError) as err:
        store(temp, "a.txt", env.settings, env.policy)
    assert err.value.kind == "permission"
    assert list(outside.iterdir()) == []


def test_junction_swapped_during_copy_removes_file(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = env.tmp / "outside"
    outside.mkdir()
    moved = env.tmp / "moved"
    real_copy = dl._copy

    def swapping(temp: Path, fd: int) -> int:
        size = real_copy(temp, fd)
        env.folder.rename(moved)
        _junction(env.folder, outside)
        return size

    monkeypatch.setattr(dl, "_copy", swapping)
    temp = env.temp()
    with pytest.raises(ToolError) as err:
        store(temp, "a.txt", env.settings, env.policy)
    assert err.value.kind == "permission"
    assert not temp.exists()
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize(
    ("suggested", "expected"),
    [
        ("download", "download.pdf"),
        ("1706.03762", "1706.03762.pdf"),
        ("paper.PDF", "paper.PDF"),
        ("a/b\\paper", "paper.pdf"),
        ("setup.exe", "setup.exe"),  # a content type never rescues a refused name
        ("run.PS1", "run.PS1"),
    ],
)
def test_pdf_name_adds_an_extension_but_never_rescues_a_refused_name(
    suggested: str, expected: str
) -> None:
    assert dl.pdf_name(suggested) == expected


def test_a_refused_name_stays_refused_after_pdf_name(tmp_path: Path) -> None:
    temp = tmp_path / "t.tmp"
    temp.write_bytes(b"%PDF-1.4 x")
    settings = Settings(sandbox_dir=tmp_path, allowed_roots=(tmp_path,))
    with pytest.raises(ToolError):
        store(temp, dl.pdf_name("tool.exe"), settings, PathPolicy([tmp_path]))


def test_store_hashes_copied_bytes_across_chunks(env: Env) -> None:
    import hashlib

    data = b"abc123" * (dl.CHUNK // 6 + 10)
    result = env.store("digest.txt", data)
    assert result.path.read_bytes() == data
    assert result.sha256 == hashlib.sha256(data).hexdigest()
