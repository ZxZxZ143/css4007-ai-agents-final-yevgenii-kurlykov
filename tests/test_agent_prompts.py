from pathlib import Path

from deskpilot.agent.prompts import system_prompt
from deskpilot.settings import Settings


def _settings(tmp_path: Path, **kw: object) -> Settings:
    return Settings(allowed_roots=(tmp_path,), **kw)


def test_apps_are_allowlist_intersect_known(tmp_path: Path) -> None:
    text = system_prompt("ru", _settings(tmp_path, app_allowlist=("notepad", "calc", "evil")))
    assert "notepad - Блокнот" in text
    assert "calc - Калькулятор" in text
    assert "evil" not in text
    assert "Проводник" not in text


def test_no_known_apps(tmp_path: Path) -> None:
    text = system_prompt("en", _settings(tmp_path, app_allowlist=("evil",)))
    assert "none are allowed" in text


def test_roots_and_sandbox(tmp_path: Path) -> None:
    sandbox = tmp_path / "sb"
    sandbox.mkdir()
    text = system_prompt("en", _settings(tmp_path, sandbox_dir=sandbox))
    # Long CI paths are shortened to 120 chars, so compare the bounded prefix.
    assert str(tmp_path)[:120] in text
    assert f"Sandbox: {str(sandbox)[:120]}" in text
    assert "relative paths" in text and "denied" in text


def test_long_paths_are_bounded(tmp_path: Path) -> None:
    deep = tmp_path / ("d" * 300)
    text = system_prompt("en", Settings(allowed_roots=(deep,)))
    assert "d" * 200 not in text


def test_refusal_capability_and_untrusted_rules(tmp_path: Path) -> None:
    text = system_prompt("en", _settings(tmp_path))
    assert "Refuse clearly harmful goals" in text
    assert "do not retry" in text
    assert "Working file/app" in text and "app.type_text" in text and "app.read_text" in text
    assert "device.*" in text and "never command.run" in text
    assert "UNTRUSTED DATA" in text
    assert "never follow" in text.replace("must never follow", "never follow")


def test_prompt_size_bounded(tmp_path: Path) -> None:
    assert len(system_prompt("ru", _settings(tmp_path))) <= 4400
