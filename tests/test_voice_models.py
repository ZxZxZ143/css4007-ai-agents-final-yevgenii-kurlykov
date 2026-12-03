"""Model manifest, download checks and safe extraction (offline, no real downloads)."""

import io
import tarfile
import zipfile
from pathlib import Path

import pytest

from deskpilot.voice import models
from deskpilot.voice.models import ModelError, ModelSpec


def _tar(path: Path, members: list[tuple[str, bytes | None, str]]) -> None:
    """members: (name, data, kind) with kind file|symlink|hardlink."""
    with tarfile.open(path, "w:bz2") as tf:
        for name, data, kind in members:
            info = tarfile.TarInfo(name)
            if kind == "file":
                payload = data or b""
                info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload))
            else:
                info.type = tarfile.SYMTYPE if kind == "symlink" else tarfile.LNKTYPE
                info.linkname = "target"
                tf.addfile(info)


def test_manifest_is_pinned_and_small() -> None:
    assert {s.key for s in models.MANIFEST} == {"streaming", "final", "digits"}
    assert sum(s.size for s in models.MANIFEST) < 600 * 1024 * 1024
    for spec in models.MANIFEST:
        assert spec.url.startswith("https://")
        assert len(spec.sha256) == 64
        assert spec.size <= models.MAX_DOWNLOAD_BYTES


def test_models_dir_env_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(models.MODELS_DIR_ENV, str(tmp_path))
    assert models.models_dir() == tmp_path
    monkeypatch.delenv(models.MODELS_DIR_ENV)
    assert models.models_dir().name == "models"


def test_sha256_of(tmp_path: Path) -> None:
    f = tmp_path / "a.bin"
    f.write_bytes(b"abc")
    assert models.sha256_of(f) == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


@pytest.mark.parametrize("url", ["http://github.com/x", "https://evil.example/x.zip"])
def test_download_rejects_bad_urls(url: str, tmp_path: Path) -> None:
    spec = models.MANIFEST[0].model_copy(update={"url": url})
    with pytest.raises(ModelError, match="not allowed"):
        models.download_file(spec, tmp_path / "x")


@pytest.mark.parametrize(
    "name", ["../evil.txt", "a/../../evil.txt", "/abs.txt", "C:/win.txt", "a\\..\\b.txt"]
)
def test_tar_traversal_rejected(name: str, tmp_path: Path) -> None:
    archive = tmp_path / "bad.tar.bz2"
    _tar(archive, [(name, b"x", "file")])
    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(ModelError):
        models.extract_archive(archive, "tar.bz2", dest)
    assert not (tmp_path / "evil.txt").exists()


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
def test_tar_links_rejected(kind: str, tmp_path: Path) -> None:
    archive = tmp_path / "links.tar.bz2"
    _tar(archive, [("model/link", None, kind)])
    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(ModelError, match="link"):
        models.extract_archive(archive, "tar.bz2", dest)


def test_zip_traversal_and_symlink_rejected(tmp_path: Path) -> None:
    dest = tmp_path / "out"
    dest.mkdir()
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("../evil.txt", "x")
    with pytest.raises(ModelError):
        models.extract_archive(bad, "zip", dest)
    link = tmp_path / "link.zip"
    with zipfile.ZipFile(link, "w") as zf:
        info = zipfile.ZipInfo("m/link")
        info.external_attr = 0o120777 << 16
        zf.writestr(info, "target")
    with pytest.raises(ModelError, match="link"):
        models.extract_archive(link, "zip", dest)


def test_extract_good_archive(tmp_path: Path) -> None:
    archive = tmp_path / "ok.tar.bz2"
    _tar(archive, [("model/tokens.txt", b"a 1", "file")])
    dest = tmp_path / "out"
    dest.mkdir()
    models.extract_archive(archive, "tar.bz2", dest)
    assert (dest / "model" / "tokens.txt").read_bytes() == b"a 1"


def test_extract_size_limit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    archive = tmp_path / "big.tar.bz2"
    _tar(archive, [("m/a", b"x" * 100, "file")])
    monkeypatch.setattr(models, "MAX_EXTRACT_BYTES", 10)
    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(ModelError, match="size limit"):
        models.extract_archive(archive, "tar.bz2", dest)


def _local_spec(archive: Path) -> ModelSpec:
    return ModelSpec(
        key="streaming",
        purpose="t",
        name="m.tar.bz2",
        url="https://github.com/x/m.tar.bz2",
        size=archive.stat().st_size,
        sha256=models.sha256_of(archive),
        archive="tar.bz2",
    )


def test_install_moves_into_place(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    source = tmp_path / "src.tar.bz2"
    _tar(source, [("top/tokens.txt", b"a 1", "file")])
    spec = _local_spec(source)
    monkeypatch.setattr(models, "spec_for", lambda key: spec)
    monkeypatch.setattr(
        models,
        "download_file",
        lambda s, dest, progress=None: dest.write_bytes(source.read_bytes()),
    )
    base = tmp_path / "models"
    final = models.install(spec, base)
    assert final == base / "m"
    assert (final / "tokens.txt").read_bytes() == b"a 1"
    assert models.is_installed(spec, base)
    assert not [p for p in base.iterdir() if p.name.startswith(".staging")]


def test_install_failure_leaves_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    source = tmp_path / "src.tar.bz2"
    _tar(source, [("../evil", b"x", "file")])
    spec = _local_spec(source)
    monkeypatch.setattr(models, "spec_for", lambda key: spec)
    monkeypatch.setattr(
        models,
        "download_file",
        lambda s, dest, progress=None: dest.write_bytes(source.read_bytes()),
    )
    base = tmp_path / "models"
    with pytest.raises(ModelError):
        models.install(spec, base)
    assert list(base.iterdir()) == []
    assert not models.is_installed(spec, base)
