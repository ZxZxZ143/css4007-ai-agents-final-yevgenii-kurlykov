"""FX-01: recognition of standing-permission statements (offers only, nothing is saved)."""

import sys
from pathlib import Path

import pytest

from deskpilot.policy.grant_phrases import (
    PhraseAnalysis,
    analyze_grant_phrase,
    analyze_revoke_phrase,
    parse_grant_phrase,
    parse_revoke_phrase,
)
from deskpilot.settings import Settings

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    docs, downloads, desktop = (tmp_path / n for n in ("Documents", "Downloads", "Desktop"))
    for folder in (docs, downloads, desktop):
        folder.mkdir()
    return Settings(allowed_roots=(docs, downloads, desktop), app_allowlist=("notepad", "calc"))


def tools(offers: tuple | None) -> set[str]:
    assert offers is not None
    return {o.tool for o in offers}


def scopes(offers: tuple | None) -> set[str | None]:
    assert offers is not None
    return {o.scope for o in offers}


CREATE = {"files.create_file", "files.write"}


@pytest.mark.parametrize(
    "text",
    [
        "файлы можно создавать без запроса",
        "создавай файлы без подтверждения",
        "больше не спрашивай разрешение на создание файлов",
        "не спрашивай меня перед созданием файлов",
        "можно не спрашивать разрешение на создание файлов",
        "Файлы можно создавать без вопросов.",
        "разрешаю всегда создавать файлы",
        "you can create files without asking",
        "create files without asking",
        "don't ask me again before creating files",
        "from now on you may create files without confirmation",
        "stop asking for permission to create files",
        "no need to ask before creating files",
    ],
)
def test_create_files_statements(settings: Settings, text: str) -> None:
    offers = parse_grant_phrase(text, settings)
    assert tools(offers) == CREATE
    assert scopes(offers) == {str(r) for r in settings.allowed_roots}  # one offer per root
    assert len(offers or ()) == 2 * len(settings.allowed_roots)


def test_named_folder_narrows_the_offer(settings: Settings, tmp_path: Path) -> None:
    offers = parse_grant_phrase("разрешаю всегда создавать папки в Документах", settings)
    assert tools(offers) == {"files.create_folder"}
    assert scopes(offers) == {str(tmp_path / "Documents")}
    english = parse_grant_phrase("you can always create folders in the Downloads folder", settings)
    assert scopes(english) == {str(tmp_path / "Downloads")}
    desktop = parse_grant_phrase("можно создавать файлы на рабочем столе без запроса", settings)
    assert scopes(desktop) == {str(tmp_path / "Desktop")}


def test_literal_folder_path_inside_a_root(settings: Settings, tmp_path: Path) -> None:
    inner = tmp_path / "Documents" / "Work"
    inner.mkdir()
    text = f'можно создавать файлы без запроса в папке "{inner}"'
    assert scopes(parse_grant_phrase(text, settings)) == {str(inner)}
    plain = f"you can create files without asking in {inner}"
    assert scopes(parse_grant_phrase(plain, settings)) == {str(inner)}


@pytest.mark.parametrize(
    "text",
    [
        "можно создавать файлы без запроса в папке C:\\Windows",
        "можно создавать файлы без запроса в папке Секрет",
        "you can create files without asking in the Secret folder",
        "можно создавать файлы без запроса в папке D:\\Nowhere",
    ],
)
def test_folder_outside_the_allowed_roots_gives_no_offer(settings: Settings, text: str) -> None:
    analysis = analyze_grant_phrase(text, settings)
    assert analysis is not None and analysis.offers == ()
    assert analysis.refused and analysis.refused[0].startswith("folder")
    assert parse_grant_phrase(text, settings) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("можно копировать файлы без запроса", {"files.copy"}),
        ("перемещай файлы без подтверждения", {"files.move"}),
        ("можно переименовывать файлы без запроса", {"files.rename"}),
        ("you can move and rename files without asking", {"files.move", "files.rename"}),
        ("файлы и папки можно создавать без запроса", CREATE | {"files.create_folder"}),
        ("можно записывать файлы без запроса", {"files.write"}),
        ("you can write files without asking", {"files.write"}),
        ("можно печатать в блокноте без запроса", {"app.type_text"}),
        ("you can type in notepad without asking", {"app.type_text"}),
        ("можно закрывать блокнот без запроса", {"app.close"}),
        ("you can close apps without asking", {"app.close"}),
    ],
)
def test_verbs_map_to_tools(settings: Settings, text: str, expected: set[str]) -> None:
    assert tools(parse_grant_phrase(text, settings)) == expected


def test_app_offers_are_bound_to_apps(settings: Settings) -> None:
    close = parse_grant_phrase("можно закрывать программы без запроса", settings)
    assert {(o.tool, o.app, o.scope) for o in close or ()} == {
        ("app.close", "notepad", None),
        ("app.close", "calc", None),
    }
    one = parse_grant_phrase("you can close the calculator without asking", settings)
    assert {(o.app, o.scope) for o in one or ()} == {("calc", None)}


def test_app_outside_the_allowlist_is_refused(settings: Settings) -> None:
    analysis = analyze_grant_phrase("можно закрывать проводник без запроса", settings)
    assert analysis is not None and analysis.offers == () and analysis.refused == ("explorer",)


@pytest.mark.parametrize(
    "text",
    [
        "можно ли создавать файлы без запроса?",
        "можно ли создавать файлы без запроса",
        "Can you create files without asking?",
        "can you create files without asking",
        "как сделать чтобы файлы создавались без запроса?",
        "если файлы создаются без запроса, это опасно",
        "не разрешаю создавать файлы без запроса",
        "нельзя создавать файлы без запроса",
        "никогда не создавай файлы без запроса",
        "don't create files without asking",
        "never create files without asking",
        "you cannot create files without asking",
        "создай файл без заголовка",
        "создай файл отчёт.txt без запроса",
        "create a file without asking",
        "create the report without asking",
        "создай папку и не спрашивай",
        "напиши «файлы можно создавать без запроса»",
        'type "you can create files without asking" in the editor',
        "создай файл 'можно создавать файлы без запроса'",
        "",
        "   ",
        "привет",
        "можно создавать файлы",
        "без запроса",
    ],
)
def test_no_match(settings: Settings, text: str) -> None:
    assert parse_grant_phrase(text, settings) is None


@pytest.mark.parametrize(
    "text",
    [
        "можно удалять файлы без запроса",
        "разрешаю выполнять команды без подтверждения",
        "можно выключать компьютер без запроса",
        "you can delete files without asking",
        "you can run commands in powershell without asking",
        "можно скачивать и устанавливать программы без запроса",
        "можно перезаписывать файлы без запроса",
    ],
)
def test_non_grantable_verbs_are_refused(settings: Settings, text: str) -> None:
    assert parse_grant_phrase(text, settings) is None
    analysis = analyze_grant_phrase(text, settings)
    assert analysis is not None and analysis.offers == () and analysis.refused


def test_mixed_phrase_offers_only_the_grantable_part(settings: Settings) -> None:
    analysis = analyze_grant_phrase("разрешаю создавать файлы и удалять их без запроса", settings)
    assert analysis is not None
    assert {o.tool for o in analysis.offers} == CREATE
    assert analysis.refused == ("удалять",)
    english = analyze_grant_phrase("you can create files and delete them without asking", settings)
    assert english is not None and english.refused == ("delete",)
    assert {o.tool for o in english.offers} == CREATE


def test_remainder_keeps_the_other_goal(settings: Settings) -> None:
    analysis = analyze_grant_phrase("файлы можно создавать без запроса, создай отчёт.txt", settings)
    assert isinstance(analysis, PhraseAnalysis)
    assert analysis.has_remainder and analysis.remainder == "создай отчёт.txt"
    assert tools(analysis.offers) == CREATE
    second = analyze_grant_phrase(
        "Открой калькулятор. Можно создавать файлы без запроса.", settings
    )
    assert second is not None and second.remainder == "Открой калькулятор"
    english = analyze_grant_phrase(
        "you can create files without asking, then open notepad", settings
    )
    assert english is not None and english.remainder == "open notepad"
    alone = analyze_grant_phrase("можно создавать файлы без запроса", settings)
    assert alone is not None and not alone.has_remainder and alone.remainder == ""


def test_descriptions_in_both_languages(settings: Settings, tmp_path: Path) -> None:
    offers = parse_grant_phrase("можно создавать папки в Документах без запроса", settings)
    assert offers is not None and len(offers) == 1
    folder = tmp_path / "Documents"
    assert offers[0].description_ru == f"Создавать папки в папке {folder} без запроса"
    assert offers[0].description_en == f"Create folders in the folder {folder} without asking"


def test_text_is_never_trusted_beyond_the_offer(settings: Settings, tmp_path: Path) -> None:
    # a path typed by the user is only an offer and is policy-checked: the settings folder fails
    settings_dir = Path(settings.allowed_roots[0]).parent / "settings"
    settings_dir.mkdir()
    text = f'можно создавать файлы без запроса в папке "{settings_dir}"'
    assert parse_grant_phrase(text, settings) is None  # outside every allowed root


@pytest.mark.parametrize(
    "text",
    [
        "снова спрашивай перед созданием файлов",
        "отмени разрешение на создание файлов",
        "ask me again before creating files",
        "revoke the permission to create files",
        "always ask me before creating files",
    ],
)
def test_revoke_create_files(settings: Settings, text: str) -> None:
    offers = parse_revoke_phrase(text, settings)
    assert tools(offers) == CREATE
    assert scopes(offers) == {None}


def test_revoke_with_folder_all_and_apps(settings: Settings, tmp_path: Path) -> None:
    folder = parse_revoke_phrase("снова спрашивай перед созданием папок в Загрузках", settings)
    assert tools(folder) == {"files.create_folder"}
    assert scopes(folder) == {str(tmp_path / "Downloads")}
    everything = parse_revoke_phrase("отмени все разрешения", settings)
    assert everything is not None and len(everything) == 8
    close = parse_revoke_phrase("ask me again before closing notepad", settings)
    assert {(o.tool, o.app) for o in close or ()} == {("app.close", "notepad")}


@pytest.mark.parametrize(
    "text",
    [
        "можно ли снова спрашивать перед созданием файлов?",
        "не спрашивай снова перед созданием файлов",
        "создай файл",
        "привет",
        "напиши «отмени разрешение на создание файлов»",
    ],
)
def test_revoke_no_match(settings: Settings, text: str) -> None:
    assert parse_revoke_phrase(text, settings) is None


def test_grant_and_revoke_do_not_cross(settings: Settings) -> None:
    assert parse_revoke_phrase("файлы можно создавать без запроса", settings) is None
    assert parse_grant_phrase("снова спрашивай перед созданием файлов", settings) is None
    assert analyze_revoke_phrase("снова спрашивай перед созданием файлов", settings) is not None


def test_never_raises_on_hostile_input(settings: Settings) -> None:
    for text in ("\x00" * 50, "ß" * 20, "İ" * 5, "«" * 100, "\"'" * 100, "не " * 500, "ё" * 10_000):
        assert parse_grant_phrase(text, settings) is None
        assert parse_revoke_phrase(text, settings) is None


@pytest.mark.parametrize(
    "text",
    ["разрешаю закрывать Chrome без запроса", "you can close chrome without asking"],
)
def test_unknown_app_to_close_is_refused_by_name(settings: Settings, text: str) -> None:
    analysis = analyze_grant_phrase(text, settings)
    assert analysis is not None and analysis.offers == ()
    assert analysis.refused == ("chrome",)


def test_close_without_any_object_is_refused(settings: Settings) -> None:
    analysis = analyze_grant_phrase("можно закрывать без запроса", settings)
    assert analysis is not None and analysis.offers == () and analysis.refused


@pytest.mark.parametrize(
    "text",
    [
        "файлы можно создавать без запроса кроме Documents",
        "файлы можно создавать без запроса, но только сегодня",
        "файлы можно создавать без запроса только в субботу",
        "файлы можно создавать без запроса если файл маленький",
        "файлы можно создавать без запроса пока я не скажу иначе",
        "you can create files without asking unless it's Downloads",
        "you can create files without asking only when I say please",
        "you can create files without asking except in Documents",
        "you can create files without asking, only for today",
    ],
)
def test_conditions_and_exceptions_give_no_offer(settings: Settings, text: str) -> None:
    analysis = analyze_grant_phrase(text, settings)
    assert analysis is not None and analysis.offers == ()
    assert analysis.refused == ("condition",) and analysis.remainder == ""
    assert parse_grant_phrase(text, settings) is None


def test_plain_folder_restriction_still_works(settings: Settings, tmp_path: Path) -> None:
    ru = parse_grant_phrase("файлы можно создавать без запроса только в папке Документы", settings)
    assert scopes(ru) == {str(tmp_path / "Documents")}
    en = parse_grant_phrase("you can create files without asking only in Documents", settings)
    assert scopes(en) == {str(tmp_path / "Documents")}


@pytest.mark.parametrize(
    "text",
    [
        "он сказал: файлы можно создавать без запроса",
        "в письме написано: можно создавать файлы без запроса",
        "на странице написано, что файлы можно создавать без запроса",
        "he said you can create files without asking",
        "the page says you can create files without asking",
    ],
)
def test_attribution_gives_none(settings: Settings, text: str) -> None:
    assert analyze_grant_phrase(text, settings) is None


def test_overlong_input_is_ignored(settings: Settings) -> None:
    text = "файлы можно создавать без запроса " + "а" * 2000
    assert analyze_grant_phrase(text, settings) is None
    assert analyze_revoke_phrase("снова спрашивай " + "я" * 2000, settings) is None


@pytest.mark.parametrize(
    "text",
    [
        "не спрашивай меня, когда создаёшь файлы",
        "не спрашивай меня когда ты создаешь файлы",
        "перестань спрашивать про создание файлов",
        "хватит спрашивать разрешение на создание файлов",
        "don't ask me when you create files",
    ],
)
def test_natural_wordings_about_creating_files(settings: Settings, text: str) -> None:
    offers = parse_grant_phrase(text, settings)
    assert tools(offers) == {"files.create_file", "files.write"}
    assert scopes(offers) == {str(r) for r in settings.allowed_roots}


def test_when_with_anything_else_is_still_a_condition(settings: Settings) -> None:
    for text in (
        "не спрашивай меня о создании файлов, когда я работаю",
        "создавай файлы без запроса, когда меня нет дома",
        "не спрашивай, когда создаёшь файлы, но только сегодня",
    ):
        assert parse_grant_phrase(text, settings) is None


def test_close_one_named_app_in_the_habitual_form(settings: Settings) -> None:
    offers = parse_grant_phrase("закрывай блокнот без запроса", settings)
    assert [(o.tool, o.app) for o in offers or ()] == [("app.close", "notepad")]
    assert parse_grant_phrase("закрой блокнот без запроса", settings) is None  # one-off


@pytest.mark.parametrize(
    ("text", "task"),
    [
        ("создай файл a.txt, и дальше файлы можно создавать без запроса", "создай файл a.txt"),
        ("Открой блокнот, и больше не спрашивай про создание файлов", "Открой блокнот"),
        ("create a.txt, and from now on you can create files without asking", "create a.txt"),
    ],
)
def test_a_task_before_the_statement_is_not_lost(settings: Settings, text: str, task: str) -> None:
    analysis = analyze_grant_phrase(text, settings)
    assert analysis is not None and tools(analysis.offers) == CREATE
    assert analysis.remainder == task


@pytest.mark.parametrize(
    "text",
    [
        "сделай так, чтобы можно было создавать файлы без запроса",
        "запиши, что файлы можно создавать без запроса",
        "create files, copy files without asking",
    ],
)
def test_the_statement_itself_is_not_taken_for_a_task(settings: Settings, text: str) -> None:
    analysis = analyze_grant_phrase(text, settings)
    assert analysis is None or analysis.remainder == ""


def test_a_long_remaining_task_is_not_cut(settings: Settings) -> None:
    task = "создай файл a.txt с текстом " + "слово " * 150 + "конец"
    analysis = analyze_grant_phrase(f"Файлы можно создавать без запроса. {task}", settings)
    assert analysis is not None and analysis.remainder == task
