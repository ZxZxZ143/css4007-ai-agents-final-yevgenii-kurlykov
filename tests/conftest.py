"""Shared pytest fixtures for DeskPilot tests."""

import contextlib
import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture
def tmp_path() -> Iterator[Path]:
    r"""Scratch dir under tests/.work.

    pytest's default tmp_path lives in %LOCALAPPDATA%\Temp, which the path policy
    hard-denies, so tests that use tmp_path as an allowed root need a dir elsewhere.
    """
    base = Path(__file__).parent / ".work" / uuid.uuid4().hex
    base.mkdir(parents=True)
    yield base
    shutil.rmtree(base, ignore_errors=True)
    with contextlib.suppress(OSError):
        base.parent.rmdir()


@pytest.fixture(autouse=True)
def _no_real_browser_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail loudly if a test would start the real DeskPilot profile or the login browser."""
    from deskpilot.adapters import browser_session as bs

    real_start = bs.ProfileSession._start
    real_login = bs.start_login_browser

    def guarded_start(self: bs.ProfileSession) -> None:
        if self._profile_dir == bs.PROFILE_DIR:
            pytest.fail("test tried to start the real DeskPilot browser profile")
        real_start(self)

    def guarded_login(*args: object, **kwargs: object) -> None:
        def refuse(*_a: object, **_k: object) -> None:
            pytest.fail("test tried to start the real login browser")

        kwargs.setdefault("popen", refuse)
        real_login(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(bs.ProfileSession, "_start", guarded_start)
    monkeypatch.setattr(bs, "start_login_browser", guarded_login)
