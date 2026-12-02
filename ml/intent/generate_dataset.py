"""Deterministic generator for the intent-classifier TRAINING set (task LC-14).

Pure stdlib. Usage: python ml/intent/generate_dataset.py [--out PATH] [--seed N]
The same seed always yields a byte-identical file. Labels: open_app, focus_app, close_app, other.
Test sentences must be disjoint from these templates (see DATASET_CARD.md).

Templates use {n} nominative, {g} genitive, {l} prepositional, {d} dative and {i} instrumental
forms of one app name. EN templates only get English names.
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

DEFAULT_OUT = Path(__file__).resolve().parents[2] / "data" / "intent" / "train.jsonl"
DEFAULT_SEED = 4014
PER_CLASS = {"open_app": 700, "focus_app": 700, "close_app": 700, "other": 1400}
EN_SHARE = 0.3
MAX_ATTEMPTS = 200_000

APPS_RU = {
    "notepad": {
        "n": ["блокнот", "блокнот", "блокнот", "блокнотик", "notepad"],
        "g": ["блокнота", "блокнота", "notepad"],
        "l": ["блокноте", "блокноте", "notepad"],
        "d": ["блокноту", "блокноту"],
        "i": ["блокнотом", "блокнотом"],
    },
    "calc": {
        "n": ["калькулятор", "калькулятор", "калькулятор", "calculator", "calc"],
        "g": ["калькулятора", "калькулятора", "calculator"],
        "l": ["калькуляторе", "калькуляторе", "calculator"],
        "d": ["калькулятору", "калькулятору"],
        "i": ["калькулятором", "калькулятором"],
    },
    "explorer": {
        "n": ["проводник", "проводник", "проводник", "explorer", "file explorer"],
        "g": ["проводника", "проводника", "explorer"],
        "l": ["проводнике", "проводнике", "explorer"],
        "d": ["проводнику", "проводнику"],
        "i": ["проводником", "проводником"],
    },
}
APPS_EN = {
    "notepad": ["notepad"],
    "calc": ["calculator", "calc"],
    "explorer": ["explorer", "file explorer"],
}

RU: dict[str, list[str]] = {
    "open_app": [
        "открой {n}", "открой {n}", "запусти {n}", "запусти {n}", "включи {n}", "вызови {n}",
        "стартани {n}", "открой-ка {n}", "запусти-ка {n}", "открой пожалуйста {n}",
        "открыть {n}", "запустить {n}", "открой программу {n}", "запусти программу {n}",
        "открой приложение {n}", "запусти приложение {n}", "открой мне {n}", "запусти мне {n}",
        "{n} открой", "{n} запусти", "{n} включи", "хочу открыть {n}", "нужно открыть {n}",
        "нужно запустить {n}", "можешь открыть {n}", "можешь запустить {n}", "давай открой {n}",
        "давай запусти {n}", "сделай так чтобы открылся {n}", "открой окно {g}", "включить {n}",
    ],
    "focus_app": [
        "переключись на {n}", "переключись на {n}", "переключи на {n}", "переключись {n}",
        "переключи {n}", "переключись в {n}", "перейди на {n}", "перейди в {n}",
        "перейди к {d}", "вернись к {d}", "вернись в {n}", "покажи {n}", "покажи мне {n}",
        "покажи окно {g}", "выведи {n} на передний план", "верни фокус на {n}", "активируй {n}",
        "активируй окно {g}", "переключиться на {n}", "перейти в {n}", "показать {n}",
        "{n} покажи", "{n} переключи", "давай переключись на {n}", "можешь переключиться на {n}",
        "хочу перейти в {n}", "нужно переключиться на {n}", "переключись-ка на {n}",
        "перейди-ка в {n}", "покажи-ка {n}", "переключись плиз на {n}", "вернись на {n}",
    ],
    "close_app": [
        "закрой {n}", "закрой {n}", "закрой окно {g}", "закрой программу {n}",
        "закрой приложение {n}", "закрыть {n}", "заверши {n}", "завершить {n}", "выключи {n}",
        "выруби {n}", "{n} закрой", "{n} закрыть", "закрой-ка {n}", "закрой пожалуйста {n}",
        "хочу закрыть {n}", "нужно закрыть {n}", "можешь закрыть {n}", "давай закрой {n}",
        "закрой мне {n}", "закрой {n} совсем", "заверши работу {g}", "закрой окно {g} сейчас",
        "закрывай {n}", "закрой {n} уже",
    ],
    "other": [
        # writing into an app
        "напиши в {l} привет", "напечатай в {l} текст", "запиши в {n} заметку",
        "набери в {l} список дел", "пиши в {l}", "введи в {l} текст", "допиши в {l} строку",
        "напиши {d} письмо", "вставь в {n} текст",
        # questions about the app
        "что такое {n}", "как работает {n}", "зачем нужен {n}", "где находится {n}",
        "для чего нужен {n}", "что умеет {n}", "расскажи про {n}", "какая версия у {g}",
        "как открыть {n}", "как закрыть {n}", "как переключиться на {n}", "как запустить {n}",
        "почему не открывается {n}", "почему завис {n}", "можно ли закрыть {n}",
        "нужно ли закрывать {n}", "открывается ли {n}", "умеет ли {n} считать",
        "что лучше {n} или ворд", "почему тормозит {n}", "где найти {n}",
        # file operations that merely mention the app
        "открой файл в {l}", "открой отчёт в {l}", "открой текст в {l}", "сохрани файл в {l}",
        "создай файл в {l}", "найди файл через {n}", "прочитай что в {l}", "скопируй текст из {g}",
        "очисти {n}", "покажи содержимое {g}", "найди в {l} слово", "распечатай из {g}",
        # settings and appearance
        "измени настройки {g}", "поменяй шрифт в {l}", "включи тёмную тему в {l}", "настрой {n}",
        "сбрось настройки {g}", "увеличь шрифт в {l}", "открой настройки {g}", "открой меню {g}",
        "открой справку {g}", "покажи справку {g}", "покажи версию {g}", "покажи историю {g}",
        "покажи настройки {g}", "открой {n} на весь экран", "включи в {l} автосохранение",
        # install, uninstall, delete, update
        "удали {n}", "удали программу {n}", "установи {n}", "переустанови {n}", "обнови {n}",
        "скачай {n}", "деинсталлируй {n}", "удалить {n}", "почини {n}", "удали {n} с компьютера",
        "очисти кэш {g}", "восстанови {n}",
        # near-miss verbs
        "сверни {n}", "разверни {n}", "спрячь {n}", "убери {n}", "убей {n}", "перезапусти {n}",
        "перезагрузи {n}", "заморозь {n}", "сделай скриншот {g}", "сверни окно {g}",
        "свернуть {n}", "переименуй {n}", "перемести {n}", "найди {n}", "проверь {n}",
        "закрепи {n}", "закрепи {n} на панели задач", "сверни все окна кроме {g}",
        # extra arguments or privileges
        "запусти {n} от имени администратора", "открой {n} с правами админа",
        "открой {n} через командную строку", "запусти {n} при старте системы",
        "открой {n} в браузере", "запусти {n} на втором мониторе", "открой {n} на всех экранах",
        # negation, condition, sequence, compound
        "не открывай {n}", "не закрывай {n}", "не запускай {n}", "никогда не закрывай {n}",
        "если {n} открыт закрой его", "когда {n} запустится закрой", "открой {n} и напиши привет",
        "открой {n} и посчитай", "закрой {n} потом открой", "после {g} закрой окно",
        "закрой {n} и удали файл", "открой {n} без сохранения", "перед {i} закрой окно",
        "запусти {n} а потом закрой",
    ],
}

EN: dict[str, list[str]] = {
    "open_app": [
        "open {n}", "open {n}", "launch {n}", "start {n}", "run {n}", "open the {n}",
        "open up {n}", "fire up {n}", "can you open {n}", "{n} open", "open {n} app",
        "launch the {n}", "start the {n} app", "could you launch {n}", "open {n} for me",
        "bring up {n}", "open the {n} program", "please open {n}",
    ],
    "focus_app": [
        "switch to {n}", "switch to {n}", "switch {n}", "go to {n}", "focus {n}", "focus on {n}",
        "show {n}", "show me {n}", "bring {n} to the front", "activate {n}", "alt tab to {n}",
        "switch over to {n}", "jump to {n}", "go back to {n}", "can you switch to {n}",
        "switch to the {n} window", "show the {n} window",
    ],
    "close_app": [
        "close {n}", "close {n}", "close the {n}", "quit {n}", "exit {n}", "close {n} window",
        "close {n} app", "{n} close", "shut down {n}", "close the {n} window", "terminate {n}",
        "can you close {n}", "close {n} please", "quit the {n} app",
    ],
    "other": [
        "write hello in {n}", "type a note in {n}", "put some text into {n}", "what is {n}",
        "how does {n} work", "what can {n} do", "tell me about {n}", "where is {n}",
        "how to open {n}", "how do I close {n}", "why is {n} slow", "why won't {n} open",
        "can {n} do percentages", "open a file in {n}", "save the file with {n}",
        "create a file in {n}", "read what is in {n}", "copy text from {n}", "clear {n}",
        "change settings of {n}", "open {n} settings", "open the {n} menu", "show {n} history",
        "show {n} version", "reset {n} settings", "make {n} dark", "uninstall {n}",
        "delete {n}", "install {n}", "remove {n}", "update {n}", "download {n}",
        "reinstall {n}", "repair {n}", "minimize {n}", "maximize {n}", "hide {n}", "kill {n}",
        "restart {n}", "pin {n}", "rename {n}", "move {n}", "find {n}", "run {n} as administrator",
        "open {n} fullscreen", "open {n} in the browser", "don't close {n}", "do not open {n}",
        "never close {n}", "open {n} and type hello", "close {n} then open it again",
        "if {n} is open close it", "when {n} starts close it", "open {n} and calculate",
        "start {n} after reboot", "close {n} and delete the file",
    ],
}

PREFIX_RU = [
    "", "", "", "", "", "пожалуйста ", "плиз ", "слушай ", "эй ", "ну ", "давай ", "а ну ",
    "так ", "ладно ", "deskpilot, ", "deskpilot ", "значит ",
]
SUFFIX_RU = [
    "", "", "", "", "", " пожалуйста", " пж", " плиз", " пжлст", " быстро", " сейчас", " ка",
    " мне", " давай", " пожалуйста быстро",
]
PREFIX_EN = ["", "", "", "", "", "please ", "hey ", "ok ", "deskpilot, ", "pls ", "so ", "hi "]
SUFFIX_EN = ["", "", "", "", "", " please", " pls", " now", " for me", " quickly", " thanks"]
TAILS = ["", "", "", "", "", "", ".", "!", "...", "?"]
CASE_FORMS = ("n", "g", "l", "d", "i")


def typo(text: str, rng: random.Random) -> str:
    words = text.split(" ")
    candidates = [i for i, w in enumerate(words) if len(w) >= 4 and w.isalpha()]
    if not candidates:
        return text
    i = rng.choice(candidates)
    w = words[i]
    pos = rng.randrange(1, len(w) - 1)
    op = rng.choice(["delete", "double", "swap", "replace"])
    if op == "delete":
        w = w[:pos] + w[pos + 1 :]
    elif op == "double":
        w = w[:pos] + w[pos] + w[pos:]
    elif op == "swap":
        w = w[:pos] + w[pos + 1] + w[pos] + w[pos + 2 :]
    else:
        w = w[:pos] + rng.choice("аеиорстnaeiost") + w[pos + 1 :]
    words[i] = w
    return " ".join(words)


def change_case(text: str, rng: random.Random) -> str:
    kind = rng.choice(["upper", "title", "first", "random"])
    if kind == "upper":
        return text.upper()
    if kind == "title":
        return text.title()
    if kind == "first":
        return text[:1].upper() + text[1:]
    return "".join(c.upper() if rng.random() < 0.4 else c for c in text)


def make_text(label: str, rng: random.Random) -> tuple[str, str]:
    lang = "en" if rng.random() < EN_SHARE else "ru"
    app = rng.choice(sorted(APPS_RU))
    if lang == "en":
        name = rng.choice(APPS_EN[app])
        forms = {k: name for k in CASE_FORMS}
        template = rng.choice(EN[label])
        pre, suf = rng.choice(PREFIX_EN), rng.choice(SUFFIX_EN)
    else:
        forms = {k: rng.choice(APPS_RU[app][k]) for k in CASE_FORMS}
        template = rng.choice(RU[label])
        pre, suf = rng.choice(PREFIX_RU), rng.choice(SUFFIX_RU)
    text = pre + template.format(**forms) + suf
    if rng.random() < 0.14:
        text = typo(text, rng)
    if rng.random() < 0.10:
        spaces = [i for i, c in enumerate(text) if c == " "]
        if spaces:
            at = rng.choice(spaces)
            text = text[:at] + " " + text[at:]
    text += rng.choice(TAILS)
    if rng.random() < 0.2:
        text = change_case(text, rng)
    return text, lang


def generate(seed: int = DEFAULT_SEED) -> list[dict[str, str]]:
    rng = random.Random(seed)
    seen: set[str] = set()
    rows: list[dict[str, str]] = []
    for label, target in PER_CLASS.items():
        made = 0
        for _ in range(MAX_ATTEMPTS):
            if made == target:
                break
            text, lang = make_text(label, rng)
            if text.lower() in seen:
                continue
            seen.add(text.lower())
            rows.append({"text": text, "label": label, "lang": lang})
            made += 1
        if made < target:
            raise RuntimeError(f"cannot reach {target} unique rows for {label}")
    rng.shuffle(rows)
    return [{"id": f"intent-{i:05d}", **row} for i, row in enumerate(rows, 1)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = parser.parse_args()
    rows = generate(args.seed)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    args.out.write_text(body, encoding="utf-8", newline="\n")
    print(f"wrote {len(rows)} rows to {args.out}")


if __name__ == "__main__":
    main()
