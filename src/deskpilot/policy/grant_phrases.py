"""Deterministic recognition of "standing permission" statements, in Russian and English.

Input is what the USER typed or said. The result is only a set of OFFERS: nothing is saved
without a separate confirmation by the user, and model text is never passed in as authority.
Anything doubtful (negation, question, one-off goal, quoted text, a verb that cannot be
granted, a folder outside the allowed roots) yields no offer. The gate and the path policy
still decide every action.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from deskpilot.limits import GRANT_APP_TOOLS, GRANTABLE_TOOLS
from deskpilot.policy.grants import GrantOffer, normalize_app
from deskpilot.policy.paths import PathPolicy
from deskpilot.settings import Settings

_TEXT_APPS = ("notepad",)  # apps app.type_text works on (adapters/apptext.py TEXT_APPS)
_APP_NAMES = {
    "notepad": "notepad",
    "блокнот": "notepad",
    "calc": "calc",
    "calculator": "calc",
    "калькулятор": "calc",
    "explorer": "explorer",
    "проводник": "explorer",
}
_FOLDER_NAMES = (
    (r"документ\w*|documents?", "documents"),
    (r"рабоч\w+\s+стол\w*|desktop", "desktop"),
    (r"загрузк\w*|загрузок|downloads?", "downloads"),
    (r"изображени\w*|картинк\w*|pictures?", "pictures"),
    (r"музык\w*|music", "music"),
    (r"видео|videos?", "videos"),
)
_FOLDER_KEYWORDS = ("папк", "каталог", "директори", "folder", "directory")


def _rx(*parts: str) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{p})" for p in parts))


_STOP_ASKING = _rx(
    r"(?:больше|впредь|снова|уже)?\s*не\s+(?:спрашива\w*|запрашива\w*|переспрашива\w*"
    r"|прос(?:и|ить|ишь|ите)\b|требуй\w*)\s*(?:(?:у\s+)?меня\s+)?"
    r"(?:(?:разрешени\w*|подтвержден\w*|согласи\w*|одобрени\w*)\s*)?(?:(?:на|для|перед|при|о)\s+)?",
    r"(?:можно|нужно|надо)\s+не\s+(?:спрашивать|запрашивать|переспрашивать|подтверждать)\s*"
    r"(?:(?:разрешени\w*|подтвержден\w*)\s*)?(?:(?:на|для|перед|при)\s+)?",
    r"не\s+(?:нужно|надо|требуется)\s+(?:спрашивать|запрашивать|подтверждать|переспрашивать"
    r"|(?:мое\s+|моего\s+)?(?:разрешени\w*|подтвержден\w*))\s*(?:(?:на|для|перед|при)\s+)?",
    r"(?:перестань\w*|хватит|прекрати\w*)\s+(?:меня\s+)?(?:спрашивать|запрашивать|переспрашивать)"
    r"\s*(?:меня\s+)?(?:(?:разрешени\w*|подтвержден\w*)\s*)?(?:(?:на|для|перед|при|о|про)\s+)?",
    r"(?:do\s*not|don'?t|dont|no\s+longer|never|stop|quit)\s+(?:ask(?:ing)?|prompt(?:ing)?"
    r"|confirm(?:ing)?)(?:\s+me)?(?:\s+(?:again|anymore|any\s+more|for\s+(?:permission"
    r"|confirmation|approval)|before|about|to))*",
    r"no\s+need\s+to\s+(?:ask|confirm|prompt)(?:\s+me)?(?:\s+(?:again|before|for\s+\w+))*",
    r"(?:no|without)\s+(?:further\s+)?(?:confirmation|approval|permission)\s+"
    r"(?:is\s+)?(?:needed|required|necessary)",
)
_WITHOUT = _rx(
    r"без\s+(?:моего\s+|лишних\s+|дополнительных\s+)*(?:запроса|подтвержден\w*|вопрос\w*"
    r"|разрешени\w*|спроса|согласовани\w*|одобрени\w*|уточнени\w*)",
    r"не\s+(?:спрашивая|запрашивая|переспрашивая)(?:\s+(?:меня|разрешени\w*|подтвержден\w*))*",
    r"without\s+(?:asking|prompting|confirm\w*|(?:my\s+|any\s+|further\s+|user\s+)*"
    r"(?:confirmation|approval|permission|prompt\w*|questions?))(?:\s+me)?(?:\s+(?:first|again))?",
)
_PERMISSION = re.compile(
    r"\b(?:разреша\w*|разрешен\w*|разрешу|можно|можешь|можете|позволя\w+|имеешь\s+право"
    r"|даю\s+(?:тебе\s+)?(?:разрешение|право)|you\s+(?:can|may|are\s+allowed|are\s+free"
    r"|have\s+permission)|allow(?:ed|s)?|permit(?:ted)?|authori[sz]e\w*|feel\s+free|go\s+ahead"
    r"|it'?s\s+(?:ok|okay|fine)|(?:ok|okay|fine)\s+to|i\s+(?:allow|permit|grant))\b"
)
_ALWAYS = re.compile(
    r"\b(?:всегда|впредь|отныне|навсегда|в\s+дальнейшем|по\s+умолчанию|always|from\s+now\s+on"
    r"|by\s+default|permanently|henceforth)\b"
)
_PLURAL = (
    r"(?:файлы|файлов|папки|папок|каталоги|окна|программы|приложения|документы|files|folders"
    r"|directories|windows|apps|applications|programs|documents)"
)
_HABITUAL = _rx(
    r"\b(?:создавай\w*|записывай\w*|копируй\w*|перемещай\w*|переименовывай\w*|закрывай\w*"
    r"|печатай\w*|делай\w*|пиши\w*|переноси\w*|дописывай\w*|добавляй\w*)\b.*\b" + _PLURAL + r"\b",
    r"\bзакрывай\w*\s+(?:" + "|".join(_APP_NAMES) + r")\w*\b",
    r"^\s*(?:create|copy|move|rename|close|write|type|make|append)\s+(?:to\s+)?(?:all\s+|any\s+|new\s+)?"
    + _PLURAL
    + r"\b",
)
_ONE_OFF = re.compile(
    r"\b(?:создай|сделай|скопируй|перемести|перенеси|переименуй|закрой|напечатай|запиши"
    r"|сохрани|удали|открой|запусти|выполни)\w*\b"
)
# A task said before the statement in the same sentence: "create a.txt, and from now on ...".
_LEADING_TASK = re.compile(
    r"^\W*(?:пожалуйста\W+)?(?:(?:создай|сделай|скопируй|перемести|перенеси|переименуй|закрой"
    r"|напечатай|запиши|напиши|сохрани|удали|открой|запусти|выполни|найди|покажи|прочитай|включи"
    r"|выключи|сверни|разверни|скачай|перейди|зайди|сравни|увеличь|уменьши|прибавь|убавь)(?:те)?"
    r"|create|make|copy|move|rename|close|type|write|save|delete|open|run|start|find|show|read"
    r"|search|download|go|compare|turn)\b"
)
_SUBCLAUSE = re.compile(r"^\W*(?:что|чтобы|чтоб|that|so)\b")
_QUESTION_START = re.compile(
    r"^\W*(?:можно\s+ли|нужно\s+ли|будет\s+ли|может\s+ли|можешь\s+ли|стоит\s+ли|как|почему"
    r"|зачем|что|скажи|расскажи|если|can|could|may|should|is|are|do|does|will|would|how|why"
    r"|what|when|if)\b|\bли\b"
)
_NEGATION = re.compile(
    r"\b(?:не|нет|нельзя|никогда|запрещ\w*|запрети\w*|not|never|no|don'?t|dont|doesn'?t|cannot"
    r"|can'?t|cant|won'?t|mustn'?t|forbid\w*|prohibit\w*|deny|denied|disallow\w*)\b"
)

_REVOKE = _rx(
    r"\b(?:снова|опять|заново|вновь|всегда)\s+(?:спрашивай|запрашивай|проси|требуй"
    r"|переспрашивай)\w*(?:\s+(?:у\s+меня|меня))?(?:\s+(?:разрешени\w*|подтвержден\w*))?"
    r"(?:\s+(?:на|для|перед|при))?",
    r"\b(?:отмени|отзови|убери|сними|забудь|сбрось|отключи)\w*\s+(?:\w+\s+){0,2}?"
    r"(?:разрешени\w*|право|подтвержден\w*)(?:\s+(?:на|для|перед|при))?",
    r"\b(?:верни|включи)\s+(?:\w+\s+){0,2}?(?:подтвержден\w*|запрос\w*)(?:\s+(?:на|для|перед))?",
    r"\bask\s+(?:me\s+)?again(?:\s+(?:before|for|about))?",
    r"\bstart\s+asking(?:\s+again)?(?:\s+(?:before|for|about))?",
    r"\balways\s+ask(?:\s+me)?(?:\s+(?:before|for|about))?",
    r"\b(?:revoke|cancel|remove|withdraw|reset|take\s+back)\s+(?:\w+\s+){0,2}?"
    r"(?:permissions?|authori[sz]ations?)(?:\s+(?:to|for))?",
    r"\bstop\s+allowing",
)
_ALL = re.compile(r"\b(?:все|всё|всего|любые|all|everything|any)\b")

_CREATE = re.compile(r"\b(?:созда\w*|делат\w*|make|making|creat\w*)\b")
_WRITE = re.compile(
    r"\b(?:записыва\w*|записать|писать|пиши|сохраня\w*|write|writing|save|saving)\b"
)
_APPEND = re.compile(r"\b(?:дописыва\w*|дописать|добавля\w*|добавить|append\w*)\b")
_TYPE = re.compile(r"\b(?:печата\w*|напечата\w*|вводить|вводи|type|typing)\b")
_COPY = re.compile(r"\b(?:\w*копир\w*|cop(?:y|ying|ies))\b")
_MOVE = re.compile(r"\b(?:перемест\w*|перемеща\w*|перенос\w*|перенес\w*|mov(?:e|ing|es))\b")
_RENAME = re.compile(r"\b(?:\w*переимен\w*|renam\w*)\b")
_CLOSE = re.compile(r"\b(?:закр[ыо]\w*|clos(?:e|ing))\b")
_REFUSED = re.compile(
    r"\b(?:удал\w*|стира\w*|стере\w*|delet\w*|remov\w*|erase|wipe|команд\w*|command\w*"
    r"|powershell|cmd|скрипт\w*|script\w*|терминал\w*|shell|execut\w*|выполня\w*|выключ\w*"
    r"|перезагруж\w*|shutdown|restart|reboot|гибернац\w*|блокир\w*|скача\w*|загружа\w*"
    r"|download\w*|устанавлива\w*|install\w*|отправля\w*|перезапис\w*|overwrit\w*|реестр\w*"
    r"|registry|форматир\w*)\b"
)
_FILE_OBJ = re.compile(r"\b(?:файл\w*|files?|текстов\w*)\b")
_FOLDER_OBJ = re.compile(
    r"\b(?:пап(?:к\w*|ок)|каталог\w*|директори\w*|folders?|directories|directory)\b"
)
_NOTEPAD = re.compile(r"\b(?:блокнот\w*|notepad)\b")
_APP_WORD = re.compile(r"\b(?:" + "|".join(sorted(_APP_NAMES, key=len, reverse=True)) + r")\b")
_LOCATIVE = re.compile(
    r"(?<!\w)(?:в|во|на|внутри|из|in|inside|within|under|into|to)\s+(?:the\s+)?"
    r"(?:(?P<kw>папк\w*|каталог\w*|директори\w*|folder|directory)\s+)?"
    r"(?P<name>[a-z]:\\[^\s,;]+|\x01|рабоч\w+\s+стол\w*|[\w\-]+)"
    r"(?:\s+(?P<kw2>folder|directory))?"
)
_QUOTED = re.compile(r"«[^»]*»|“[^”]*”|\"[^\"]*\"|(?<!\w)'[^']*'(?!\w)")
_DRIVE_PATH = re.compile(r"^[a-z]:\\")
_CONNECTORS = re.compile(
    r"^(?:[\s,;:.\-]|и\b|а\b|но\b|потом\b|затем\b|еще\b|and\b|then\b|but\b|also\b|а\s+затем\b)+"
)
_TAIL_SPLIT = re.compile(r",|\s(?:and\s+then|then|а\s+потом|потом|а\s+затем|затем|и\s+затем)\s")
_GENERIC_APPS = re.compile(
    r"\b(?:программ\w*|приложени\w*|окн\w*|apps?|applications?|programs?|windows)\b"
)
_CLOSE_OBJECT = re.compile(
    r"(?:закр[ыо]\w*|clos(?:e|ing))\s+(?:(?:все|всё|all|the|any|this|эти|мне)\s+)*([^\s,.;]+)"
)
_WEEKDAYS = (
    r"(?:понедельник\w*|вторник\w*|сред[ауеы]|четверг\w*|пятниц\w*|суббот\w*|воскресень\w*"
    r"|mon(?:day)?|tue(?:sday)?|wed(?:nesday)?|thu(?:rsday)?|fri(?:day)?|sat(?:urday)?"
    r"|sun(?:day)?)"
)
# A condition, exception or time limit changes what was granted: never turn it into a rule.
_CONDITION = re.compile(
    r"\b(?:кроме|исключая|за\s+исключением|если|когда|пока|при\s+условии|в\s+случае"
    r"|лишь|сегодня|завтра|временно|на\s+(?:час|день|неделю|эту\s+сессию)|до\s+(?:вечера|завтра"
    r"|конца|тех\s+пор)|только\s+(?:сегодня|завтра|сейчас|при|когда|если|пока|один\s+раз"
    r"|на\s+этот\s+раз|до|после|в\s+" + _WEEKDAYS + r"|по\s+" + _WEEKDAYS + r")"
    r"|в\s+" + _WEEKDAYS + r"|unless|except|if|when|while|until|as\s+long\s+as"
    r"|provided|today|tomorrow|temporarily|this\s+session|for\s+now"
    r"|for\s+(?:an?\s+)?(?:hour|day|week|today)|only\s+(?:today|tomorrow|now|if|when|while|until"
    r"|once|after|before|on\s+" + _WEEKDAYS + r"|for)|on\s+" + _WEEKDAYS + r"|please)\b"
)
# "don't ask when you create files" names the action, it is not a condition.
_WHEN_ACTING = re.compile(
    r"\b(?:когда|when)\s+(?:ты\s+|you\s+)?(?:созда[её]шь|делаешь|пишешь|записываешь|копируешь"
    r"|перемещаешь|переименовываешь|закрываешь|create|write|copy|move|rename|close|creating"
    r"|writing|copying|moving|renaming|closing)\b"
)
_WHEN_COMMA = re.compile(r",(?=\s*" + _WHEN_ACTING.pattern + ")")  # keeps the length
_ATTRIBUTION = re.compile(
    r"\b(?:сказал\w*|говорил\w*|говорит|написал\w*|написано|пишет|пишут|гласит|he\s+said"
    r"|she\s+said|they\s+said|said|says|wrote|writes|written|states|reads)\b"
)
MAX_PHRASE_CHARS = 2000
_SENTENCE_END = re.compile(r"[.!?;](?=\s|$)|\n")


class PhraseAnalysis(BaseModel):
    """What a statement offers. `refused` lists parts that cannot be granted, for the UI."""

    model_config = ConfigDict(frozen=True)

    offers: tuple[GrantOffer, ...]
    refused: tuple[str, ...] = ()
    remainder: str = ""  # another goal in the same text, to run as usual

    @property
    def has_remainder(self) -> bool:
        return bool(self.remainder)


def _canon_folder(name: str) -> str | None:
    for pattern, canonical in _FOLDER_NAMES:
        if re.fullmatch(pattern, name):
            return canonical
    return None


def _roots(settings: Settings, policy: PathPolicy) -> list[Path]:
    seen: dict[tuple[str, ...], Path] = {}
    for root in (
        *settings.allowed_roots,
        *([settings.sandbox_dir] if settings.sandbox_dir else []),
    ):
        checked = policy.check(str(root))
        if checked.ok and checked.resolved is not None:
            seen.setdefault(tuple(p.casefold() for p in checked.resolved.parts), checked.resolved)
    return list(seen.values())


def _root_matches(root: Path, name: str) -> bool:
    low = root.name.casefold()
    return low == name or (_canon_folder(low) or low) == (_canon_folder(name) or name)


def _mask(low: str) -> tuple[str, list[str]]:
    """Blank quoted text (not a statement); keep quoted drive paths as folder references."""
    paths: list[str] = []

    def blank(match: re.Match[str]) -> str:
        inner = match.group(0)[1:-1].strip()
        if _DRIVE_PATH.match(inner):
            paths.append(inner)
            return "\x01" + "\x00" * (len(match.group(0)) - 1)
        return "\x00" * len(match.group(0))

    return _QUOTED.sub(blank, low), paths


def _sentences(text: str) -> list[tuple[int, int]]:
    spans, start = [], 0
    for match in _SENTENCE_END.finditer(text):
        spans.append((start, match.end()))
        start = match.end()
    if text[start:].strip():
        spans.append((start, len(text)))
    return spans


def _blank(text: str, spans: Iterable[tuple[int, int]]) -> str:
    chars = list(text)
    for start, end in spans:
        chars[start:end] = " " * (end - start)
    return "".join(chars)


def _remainder(parts: list[str]) -> str:
    cleaned = []
    for part in parts:
        text = part.strip()
        while (stripped := _CONNECTORS.sub("", text, count=1)) != text:
            text = stripped
        text = text.strip(" ,;:.-")
        if any(c.isalnum() for c in text):
            cleaned.append(text)
    return " ".join(cleaned)


def _folders(
    text: str, quoted: list[str], roots: list[Path], policy: PathPolicy
) -> tuple[str, list[Path], list[str]]:
    """Named folders in the statement, the text without them, and folders that cannot be used."""
    found: list[Path] = []
    refused: list[str] = []
    spans: list[tuple[int, int]] = []
    candidates: list[tuple[str, tuple[int, int] | None, bool]] = [(q, None, True) for q in quoted]
    for match in _LOCATIVE.finditer(text):
        name = match["name"]
        explicit = bool(match["kw"] or match["kw2"])
        if name == "\x01":
            continue
        if _DRIVE_PATH.match(name):
            candidates.append((name.rstrip("."), match.span(), True))
        elif (
            _canon_folder(name)
            or any(_root_matches(r, name) for r in roots)
            or (explicit and not name.startswith(_FOLDER_KEYWORDS))
        ):
            candidates.append((name, match.span(), False))
    for name, span, is_path in candidates:
        if span is not None:
            spans.append(span)
        if is_path:
            checked = policy.check(name)
            if checked.ok and checked.resolved is not None and checked.resolved.is_dir():
                found.append(checked.resolved)
            else:
                refused.append(f"folder: {name}"[:100])
            continue
        hits = [r for r in roots if _root_matches(r, name)]
        if hits:
            found.extend(hits)
        else:
            refused.append(f"folder: {name}"[:100])
    return _blank(text, spans), found, refused


def _tools_for(head: str, allowlist: list[str]) -> tuple[list[tuple[str, str | None]], list[str]]:
    """(tool, app) pairs for the grantable verbs in `head`, and the refused app names."""
    has_file, has_folder = bool(_FILE_OBJ.search(head)), bool(_FOLDER_OBJ.search(head))
    has_notepad = bool(_NOTEPAD.search(head))
    named_all = sorted({_APP_NAMES[m] for m in _APP_WORD.findall(head)})
    refused = [a for a in named_all if a not in allowlist]
    named = [a for a in named_all if a in allowlist]
    pairs: list[tuple[str, str | None]] = []
    if _CREATE.search(head):
        if has_folder:
            pairs.append(("files.create_folder", None))
        if has_file or not has_folder:
            pairs += [("files.create_file", None), ("files.write", None)]
    if _WRITE.search(head):
        pairs.append(("app.type_text", "notepad") if has_notepad else ("files.write", None))
    if _APPEND.search(head):
        pairs.append(("app.type_text", "notepad") if has_notepad else ("files.append", None))
    if _TYPE.search(head):
        pairs.append(("app.type_text", "notepad"))
    for pattern, tool in (
        (_COPY, "files.copy"),
        (_MOVE, "files.move"),
        (_RENAME, "files.rename"),
    ):
        if pattern.search(head):
            pairs.append((tool, None))
    if _CLOSE.search(head) and not has_file and not has_folder:
        if named_all:
            pairs += [("app.close", a) for a in named]
        elif _GENERIC_APPS.search(head):
            pairs += [("app.close", a) for a in allowlist]
        else:
            unknown = _CLOSE_OBJECT.search(head)
            refused.append(unknown[1] if unknown else "app")
    allowed: list[tuple[str, str | None]] = []
    for tool, app in dict.fromkeys(pairs):
        if tool == "app.type_text" and app not in allowlist:
            refused.append(app or "app")
        elif tool in GRANTABLE_TOOLS:
            allowed.append((tool, app))
    return allowed, refused


def _anchors(sentence: str, revoke: bool) -> tuple[list[re.Match[str]], bool]:
    """The words that make a sentence a statement. Without a marker, a permission word plus
    "always" is enough (second item True)."""
    markers = (_REVOKE,) if revoke else (_STOP_ASKING, _WITHOUT)
    found = [m for rx in markers for m in rx.finditer(sentence)]
    if found or revoke or not (_PERMISSION.search(sentence) and _ALWAYS.search(sentence)):
        return found, False
    return [*_PERMISSION.finditer(sentence), *_ALWAYS.finditer(sentence)], True


def _analyze(text: str, settings: Settings, *, revoke: bool) -> PhraseAnalysis | None:
    if len(text) > MAX_PHRASE_CHARS:
        return None
    try:
        original = unicodedata.normalize("NFKC", text)
        low = original.lower().replace("ё", "е")
        if len(low) != len(original) or not original.strip():
            return None
        masked, quoted = _mask(low)
        masked = _WHEN_COMMA.sub(" ", masked)
        sentences = _sentences(masked)
        hit = next(
            (
                (i, *anchors)
                for i, (a, b) in enumerate(sentences)
                if (anchors := _anchors(masked[a:b], revoke))[0]
            ),
            None,
        )
        if hit is None:
            return None
        index, found, fallback = hit
        start, end = sentences[index]
        sentence = masked[start:end]
        tail = _TAIL_SPLIT.search(sentence, max(m.end() for m in found))
        head_end = tail.start() if tail else len(sentence)
        head = sentence[:head_end]
        if "?" in sentence or _QUESTION_START.search(head.strip()):
            return None
        stripped = _blank(head, [m.span() for m in found if m.end() <= head_end])
        if _ATTRIBUTION.search(sentence):
            return None
        if _CONDITION.search(_WHEN_ACTING.sub(" ", masked)):
            return PhraseAnalysis(offers=(), refused=("condition",))
        comma = sentence.rfind(",", 0, min(m.start() for m in found))
        lead = sentence[:comma] if comma > 0 else ""
        if (
            not revoke
            and _LEADING_TASK.search(lead)
            and not _HABITUAL.search(lead)
            and not _SUBCLAUSE.search(sentence[comma + 1 :])
        ):
            rule = _analyze(original[start + comma + 1 : end], settings, revoke=False)
            if rule is not None and rule.offers:  # the statement stands alone: keep the task
                parts = [original[a:b] for a, b in sentences[:index]]
                parts += [original[start : start + comma], rule.remainder]
                parts += [original[a:b] for a, b in sentences[index + 1 :]]
                return rule.model_copy(update={"remainder": _remainder(parts)})
        if _NEGATION.search(stripped):
            return None
        stop_marker = any(m.re is _STOP_ASKING for m in found)
        standing = (
            revoke
            or fallback
            or stop_marker
            or bool(_PERMISSION.search(stripped) or _ALWAYS.search(stripped))
            or bool(_HABITUAL.search(stripped))
        )
        one_off = _ONE_OFF.search(stripped) and not _PERMISSION.search(stripped)
        if not standing or (one_off and not revoke and not fallback):
            return None
        policy = PathPolicy.from_settings(settings)
        roots = _roots(settings, policy)
        body, folders, bad_folders = _folders(stripped, quoted, roots, policy)
        allowlist = [normalize_app(a) for a in settings.app_allowlist]
        pairs, refused = _tools_for(body, allowlist)
        refused += [m.group(0) for m in _REFUSED.finditer(body)] + bad_folders
        if revoke and not pairs and not refused and _ALL.search(head):
            pairs = [(tool, None) for tool in sorted(GRANTABLE_TOOLS)]
        if not pairs and not refused:
            return None
        rest = [original[a:b] for i, (a, b) in enumerate(sentences) if i != index]
        rest.append(original[start + head_end : end])
        offers: list[GrantOffer] = []
        if not bad_folders:
            scopes = [str(f) for f in folders] or ([None] if revoke else [str(r) for r in roots])
            for tool, app in pairs:
                if tool in GRANT_APP_TOOLS:
                    offers.append(GrantOffer(tool=tool, app=app))
                else:
                    offers += [GrantOffer(tool=tool, scope=s) for s in scopes]
        return PhraseAnalysis(
            offers=tuple(dict.fromkeys(offers)),
            refused=tuple(dict.fromkeys(refused)),
            remainder=_remainder(rest),
        )
    except Exception:  # fail closed: no statement recognized
        return None


def analyze_grant_phrase(text: str, settings: Settings) -> PhraseAnalysis | None:
    """Recognize "files may be created without asking" style statements typed by the user."""
    return _analyze(text, settings, revoke=False)


def parse_grant_phrase(text: str, settings: Settings) -> tuple[GrantOffer, ...] | None:
    """Offers for a standing-permission statement, or None. Saves nothing; needs confirmation."""
    analysis = analyze_grant_phrase(text, settings)
    return analysis.offers if analysis is not None and analysis.offers else None


def analyze_revoke_phrase(text: str, settings: Settings) -> PhraseAnalysis | None:
    """Recognize "ask me again before creating files" style statements typed by the user."""
    return _analyze(text, settings, revoke=True)


def parse_revoke_phrase(text: str, settings: Settings) -> tuple[GrantOffer, ...] | None:
    """Offers describing the rules to remove (scope None means anywhere), or None."""
    analysis = analyze_revoke_phrase(text, settings)
    return analysis.offers if analysis is not None and analysis.offers else None
