"""Guards and the app slot of the intent fallback."""

import pytest

from deskpilot.intent import APP_FORMS, PLACEHOLDER, find_app, guard_reason
from deskpilot.router import _APP_ALIASES


def test_router_aliases_are_covered_by_app_forms() -> None:
    assert all(APP_FORMS.get(k) == v for k, v in _APP_ALIASES.items())


@pytest.mark.parametrize(
    "goal",
    [
        "не закрывай блокнот",
        "никогда не закрывай блокнот",
        "don't close notepad",
        "close notepad without saving",
        "закрой блокнот без сохранения",
        "если блокнот открыт закрой его",
        "close notepad after that",
        "открой блокнот потом закрой",
        "закрой блокнот и калькулятор",
        "open notepad and type",
        "закрой блокнот 3",
        'закрой "блокнот"',
        r"закрой C:\блокнот",
        "закрой блокнот/калькулятор",
        "открой notepad.exe",
        "закрой www.example.com блокнот",
        "закрой блокнот в левом верхнем углу самого большого монитора",
        "x" * 81,
        "закрой блокнот ладно",
        "стоп закрой блокнот",
        "нет закрой блокнот",
        "cancel close notepad",
        "close notepad nevermind",
        "отмена закрой блокнот",
        "закрой notепad",  # Latin and Cyrillic letters in one token
    ],
)
def test_guard_hits(goal: str) -> None:
    assert guard_reason(goal) is not None


@pytest.mark.parametrize(
    "goal", ["переключись  блокнот", "закрой-ка калькулятор пожалуйста!", "switch notepad"]
)
def test_guard_passes_plain_commands(goal: str) -> None:
    assert guard_reason(goal) is None


def test_find_app_masks_case_forms_and_typos() -> None:
    assert find_app("напиши в блокноте привет", APP_FORMS) == (
        "notepad",
        f"напиши в {PLACEHOLDER} привет",
    )
    assert find_app("закрой  Калькулятора", APP_FORMS) == ("calc", f"закрой {PLACEHOLDER}")
    assert find_app("закрой блокнтот", APP_FORMS) is not None  # fuzzy, 7+ letters
    assert find_app("open file explorer", APP_FORMS) == ("explorer", f"open {PLACEHOLDER}")


@pytest.mark.parametrize(
    "goal",
    [
        "закрой chrome",
        "закрой блокнот и калькулятор",
        "блокнот калькулятор",
        "закрой окно",
        "закрой calk",  # short tokens never match fuzzily
        "закрой проводка",  # no fuzzy matching for explorer
        "закрой проводники",
        "закрой калькулято",  # truncation of an alias
        "закрой блокнт",  # shorter than 7 letters
    ],
)
def test_find_app_needs_exactly_one_app(goal: str) -> None:
    assert find_app(goal, APP_FORMS) is None


def test_find_app_same_app_twice_is_still_one_app() -> None:
    mention = find_app("блокнот блокнот закрой", APP_FORMS)
    assert mention is not None and mention.masked == f"{PLACEHOLDER} {PLACEHOLDER} закрой"


def test_one_typo_in_a_long_word_still_matches() -> None:
    assert find_app("закрой блокнтот", APP_FORMS) == ("notepad", f"закрой {PLACEHOLDER}")
    assert find_app("закрой калькулятр", APP_FORMS) is not None
