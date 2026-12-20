from pathlib import Path

import pytest

from deskpilot.file_intents import parse_file_goal
from deskpilot.settings import Settings


@pytest.fixture(autouse=True)
def downloads(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "deskpilot.file_intents.known_folders", lambda: {"Downloads": tmp_path / "Downloads"}
    )


def test_recorded_goals(tmp_path):
    root = tmp_path / "Downloads"
    settings = Settings(allowed_roots=(root,))
    assert parse_file_goal("Создай в загрузках папку DeskPilotTest021.", settings) == (
        "files.create_folder",
        {"path": str(root / "DeskPilotTest021")},
    )
    assert parse_file_goal(
        "Создай в папке DeskPilotTest021 в загрузках файл test.txt "
        "и напиши в него «Проверка автоподтверждения»",
        settings,
    ) == (
        "files.create_file",
        {"path": str(root / "DeskPilotTest021" / "test.txt"), "text": "Проверка автоподтверждения"},
    )
    assert parse_file_goal(
        "Удали файл test.txt из папки DeskPilotTest021 в загрузках.", settings
    ) == ("files.delete", {"path": str(root / "DeskPilotTest021" / "test.txt"), "file_only": True})


def test_reject_unsafe(tmp_path):
    settings = Settings(allowed_roots=(tmp_path / "Downloads",))
    for goal in [
        "Создай в загрузках папку ../bad",
        "Создай в загрузках папку CON",
        "Удали файл *.txt из папки x в загрузках",
        "Удали файл test.exe из папки x в загрузках",
        "Создай в загрузках папку x и удали всё",
    ]:
        assert parse_file_goal(goal, settings) is None
    assert (
        parse_file_goal(
            "Создай в загрузках папку x", Settings(allowed_roots=(Path(tmp_path / "other"),))
        )
        is None
    )


def test_routing_preserves_arguments_and_risk(tmp_path):
    from deskpilot.policy.types import ProvenanceFlag, RiskClass
    from deskpilot.router import RouteKind, route

    settings = Settings(allowed_roots=(tmp_path / "Downloads",))
    goal = "Удали файл test.txt из папки DeskPilotTest021 в загрузках."
    result = route(goal, settings, "run")
    assert result.kind is RouteKind.FAST_PATH
    assert result.action.tool == "files.delete"
    assert result.action.args["file_only"] is True
    assert result.action.risk_class is RiskClass.DANGEROUS
    assert ProvenanceFlag.FAST_PATH in result.action.provenance
    assert "test.txt" not in result.reason


def test_alternate_order(tmp_path):
    root = tmp_path / "Downloads"
    settings = Settings(allowed_roots=(root,))
    assert parse_file_goal("Создай папку Project123 в загрузках.", settings) == (
        "files.create_folder",
        {"path": str(root / "Project123")},
    )
    assert parse_file_goal(
        "Создай файл note.txt в папке Project123 в загрузках и напиши в него «Текст».",
        settings,
    ) == ("files.create_file", {"path": str(root / "Project123" / "note.txt"), "text": "Текст"})
