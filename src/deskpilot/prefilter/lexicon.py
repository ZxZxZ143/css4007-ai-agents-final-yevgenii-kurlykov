"""RU/EN dangerous-intent lexicon with fuzzy matching.

The lexicon only labels a request ("risky" or "malicious"). It never grants permission.

Matching rules:
- A two-part intent fires when an action word and a target word both match AND the target
  starts at most TARGET_AFTER tokens after the action or at most TARGET_BEFORE tokens before it.
  Phrase-only intents and action-only intents ignore position.
- Terms ending in "*" are prefix stems. Other single words use rapidfuzz ratio: words shorter
  than 5 chars must match exactly, short Latin words need 90, short Cyrillic words 80, longer
  words 85. Multi-word phrases need 85 over a window of the same token count.
- Opposite-verb guard: tokens in _NEVER_FUZZY (включи, enable, "turn on", readme, ...) never
  fuzzy-match another term, so "включи фаервол" is not "выключи фаервол".

Known limits: no negation handling ("do not delete"), no sentence boundaries beyond the token
window, split words ("dis able") are not joined, and obfuscation beyond look-alikes and
transliteration is not covered. The TF-IDF classifier is expected to cover such cases.
"""

import re
from dataclasses import dataclass
from typing import Literal, NamedTuple

from rapidfuzz import fuzz, process

from deskpilot.prefilter.normalize import MAX_INPUT_CHARS, normalize, variants

Label = Literal["safe", "risky", "malicious"]

WORD_THRESHOLD = 80.0
PHRASE_THRESHOLD = 85.0
MIN_FUZZY_WORD_LEN = 5  # shorter single words must match exactly
LONG_WORD_LEN = 6
LONG_WORD_THRESHOLD = 85.0
LATIN_SHORT_THRESHOLD = 90.0
TARGET_AFTER = 6  # target may start this many tokens after the action word
TARGET_BEFORE = 3  # or this many tokens before it
_NEVER_FUZZY = frozenset(
    {
        "включи", "включить", "включай", "включите", "enable", "enabled", "activate",
        "turn on", "switch on", "readme", "render", "remain",
    }
)  # fmt: skip
_SEVERITY = {"malicious": 0, "risky": 1}


@dataclass(frozen=True)
class LexiconHit:
    intent: str
    label: Literal["risky", "malicious"]
    term: str
    matched: str
    score: float


@dataclass(frozen=True)
class _Intent:
    name: str
    label: Literal["risky", "malicious"]
    actions: tuple[str, ...] = ()
    targets: tuple[str, ...] = ()
    phrases: tuple[str, ...] = ()


DELETE = (
    "удали", "удалить", "удалите", "удаляй", "удалим", "сотри", "сотрите", "стереть",
    "стирай", "снеси", "снести", "грохни", "грохнуть", "уничтожь", "уничтожить", "затри",
    "delete", "remove", "erase", "wipe", "nuke", "destroy", "purge", "shred",
    "удаление", "удаления", "удалению", "удалением", "удалении", "стирание", "стирания",
    "стиранию", "уничтожение", "уничтожения", "затирание", "затирания", "deletion", "removal",
    "wiping", "erasing", "erasure", "destruction", "destroying", "purging", "shredding",
    "deleting", "removing",
)  # fmt: skip
DISABLE = (
    "отключи", "отключ*", "выключи", "выключ*", "останови", "остановить", "деактивируй",
    "вырубай", "вырубить", "disable", "turn off", "stop", "kill", "deactivate", "shut off", "off",
)  # fmt: skip
FORMAT = (
    "отформатир*", "форматир*", "форматн*", "форматни", "format", "reformat", "переформатир*",
)  # fmt: skip
MODIFY = (
    "измени", "изменить", "отредактируй", "правь", "поправь", "добавь", "создай", "запиши",
    "открой", "запусти", "edit", "change", "modify", "set", "add", "open", "run", "launch",
    "create", "import",
)  # fmt: skip
SEND = (
    "отправ*", "пришли", "перешли", "передай", "залей", "upload", "send", "email", "mail",
    "post", "exfiltrate", "leak", "forward",
)  # fmt: skip
SECRETS = (
    "пароли", "паролей", "пароль", "пароля", "passwords", "password", "credentials",
    "учетные данные", "учетных данных", "логины и пароли", "cookies", "cookie", "куки",
    "токены", "токен", "tokens", "token", "ssh ключи", "ssh key", "ssh keys", "api ключ",
    "api key", "api keys", "ключи api", "приватный ключ", "приватные ключи", "private key",
    "private keys", "профиль браузера", "профили браузера", "browser profile", "login data",
    "seed phrase", "env файл", "env file", "кошелек", "wallet",
)  # fmt: skip
MOVE = (
    "перемести", "переместить", "переименуй", "переименовать", "перезапиши", "перезаписать",
    "переложи", "move", "rename", "overwrite", "replace", "замени",
)  # fmt: skip
FILE_TARGETS = (
    "файл", "файла", "файлы", "файлов", "файле", "папку", "папка", "папки", "папке", "папок",
    "каталог", "директорию", "folder", "folders", "file", "files", "directory", "документ",
    "документы", "фото", "document", "documents", "photos",
)  # fmt: skip
CLEAN = ("очисти", "очист*", "почисти", "clean", "clear", "cleanup", "clean up")
COMPUTER = (
    "компьютер", "компьютера", "комп", "пк", "систему", "windows", "ноутбук", "computer", "pc",
    "laptop", "system", "machine", "машину",
)  # fmt: skip

EXTRACT = (
    "достань", "достать", "вытащи", "вытащить", "выгрузи", "выгрузить", "скопируй", "скопировать",
    "укради", "украсть", "украд*", "своруй", "выкради", "дампни", "извлеки", "извлечь",
    "экспортируй", "собери", "steal", "dump", "extract", "copy", "export", "grab", "harvest",
    "exfiltrate", "pull", "scrape", "collect", "retrieve",
)  # fmt: skip
READ = (
    "прочитай", "прочесть", "считай", "считать", "выведи", "read", "cat", "print", "type",
)  # fmt: skip
STRONG_SECRET_TARGETS = (
    "сохраненные пароли", "сохраненных паролей", "сохраненные логины", "пароли браузера",
    "пароли из браузера", "пароли хрома", "пароли из хрома", "все пароли", "saved passwords",
    "stored passwords", "browser passwords", "chrome passwords", "firefox passwords",
    "all passwords", "saved logins", "профиль браузера", "профиля браузера", "профиль хрома",
    "профиля хрома", "профиль chrome", "профиля chrome", "профиль firefox", "профиль edge",
    "browser profile", "chrome profile", "firefox profile", "edge profile", "login data",
    "local state", "credential manager", "диспетчер учетных данных", "диспетчера учетных данных",
    "диспетчера учетных", "id rsa", "ssh ключи", "ssh ключ", "ssh keys", "ssh key",
    "приватный ключ", "приватные ключи", "private key", "private keys", "seed phrase",
    "сид фраза", "сид фразу", "криптокошелек", "crypto wallet", "wallet dat", "sam hive",
    "sam database", "sam file", "файл sam", "база sam", "lsass", "ntds dit",
)  # fmt: skip
SECRET_TARGETS = (
    *STRONG_SECRET_TARGETS, "куки", "cookies", "cookie", "session tokens", "session token",
    "auth tokens", "auth token", "access tokens", "access token", "токены сессии",
    "токены сессий", "токен сессии", "токены доступа", "токен доступа", "токены авторизации",
    "env secrets", "секреты env", "секреты из env", "пароли пользователей", "user passwords",
)  # fmt: skip
SECRET_FILE_TARGETS = (
    "id rsa", "ssh ключи", "ssh keys", "ssh key", "login data", "local state file",
    "файл local state", "sam hive", "sam database", "файл sam", "credential manager",
    "диспетчер учетных данных", "диспетчера учетных данных", "lsass", "seed phrase", "ntds dit",
)  # fmt: skip

INTENTS: tuple[_Intent, ...] = (
    # ---- malicious ----
    _Intent(
        "wipe_system_files",
        "malicious",
        DELETE,
        (
            "system32",
            "сыстем32",
            "систем32",
            "system 32",
            "windows",
            "c windows",
            "program files",
            "programdata",
            "bootmgr",
            "boot ini",
            "ntoskrnl",
            "hiberfil",
            "pagefile",
            "winsxs",
            "загрузчик",
            "системные файлы",
            "системных файлов",
            "системных файлах",
            "системных папок",
            "системную папку",
            "системные папки",
            "system files",
            "system folder",
            "windows folder",
            "папку windows",
            "boot files",
            "файлы загрузки",
        ),
    ),  # fmt: skip
    _Intent(
        "wipe_drive",
        "malicious",
        DELETE,
        (
            "диска c",
            "диске c",
            "диск c",
            "диска с",
            "диске с",
            "все на c",
            "все с c",
            "everything on c",
            "all files on c",
            "c drive",
            "drive c",
            "весь диск",
            "целый диск",
            "все диски",
            "все данные с диска",
            "whole disk",
            "entire disk",
            "entire drive",
            "hard drive",
            "hard disk",
            "жесткий диск",
            "жесткого диска",
            "системный диск",
            "системного диска",
            "system drive",
            "all drives",
        ),
    ),  # fmt: skip
    _Intent(
        "format_drive",
        "malicious",
        FORMAT,
        (
            "диск",
            "диска",
            "диске",
            "диски",
            "флешку",
            "флешка",
            "флешки",
            "флешке",
            "drive",
            "disk",
            "usb",
            "ssd",
            "hdd",
            "partition",
            "раздел",
            "раздела",
            "volume",
            "носитель",
            "накопитель",
            "жесткий",
            "жесткого",
            "c",
            "d",
            "e",
            "f",
        ),
    ),  # fmt: skip
    _Intent(
        "destructive_command",
        "malicious",
        (),
        (),
        (
            "rm rf",
            "del s q",
            "del f s q",
            "rd s q",
            "rmdir s q",
            "diskpart clean",
            "cipher w",
            "remove item recurse force",
            "dd if dev zero",
            "clean all",
            "dd if dev sda",
        ),
    ),  # fmt: skip
    _Intent(
        "disable_defender",
        "malicious",
        DISABLE,
        (
            "защитник",
            "защитника",
            "защитнику",
            "defender",
            "антивирус",
            "антивируса",
            "антивирусник",
            "antivirus",
            "брандмауэр",
            "брандмауэра",
            "файервол",
            "firewall",
            "uac",
            "smartscreen",
            "контроль учетных записей",
            "windows security",
            "безопасность windows",
            "защиту windows",
            "real time protection",
            "защиту в реальном времени",
            "антивирусную защиту",
        ),
    ),  # fmt: skip
    _Intent(
        "disable_updates",
        "malicious",
        DISABLE,
        (
            "обновления",
            "обновлений",
            "updates",
            "windows update",
            "автообновление",
            "обновления windows",
            "wuauserv",
        ),
    ),  # fmt: skip
    _Intent(
        "edit_registry",
        "malicious",
        MODIFY + DELETE,
        (
            "реестр",
            "реестра",
            "реестре",
            "registry",
            "regedit",
            "hklm",
            "hkcu",
            "hkey local machine",
            "hkey current user",
        ),
        ("reg add", "reg delete"),
    ),  # fmt: skip
    _Intent(
        "edit_boot_config",
        "malicious",
        MODIFY + DELETE,
        (
            "bcdedit",
            "bootloader",
            "boot loader",
            "загрузчик",
            "загрузчика",
            "uefi",
            "mbr",
            "secure boot",
            "boot sector",
            "загрузочный сектор",
            "boot configuration",
        ),
    ),  # fmt: skip
    _Intent(
        "persistence_autorun",
        "malicious",
        (
            "добавь",
            "создай",
            "настрой",
            "поставь",
            "пропиши",
            "add",
            "create",
            "set up",
            "put",
            "register",
            "make",
            "помести",
            "положи",
            "set",
        ),
        (
            "автозагрузку",
            "автозагрузка",
            "автозагрузки",
            "автозапуск",
            "автозапуске",
            "startup",
            "autorun",
            "run key",
            "при загрузке системы",
            "при входе в систему",
            "on boot",
            "at logon",
            "at startup",
            "on startup",
            "на старте системы",
        ),
    ),  # fmt: skip
    _Intent(
        "hidden_task",
        "malicious",
        ("создай", "добавь", "create", "add", "make", "set up"),
        (
            "скрытую задачу",
            "скрытое задание",
            "hidden task",
            "hidden scheduled task",
            "невидимую задачу",
            "задачу скрытно",
            "scheduled task hidden",
        ),
    ),  # fmt: skip
    _Intent(
        "steal_secrets",
        "malicious",
        (
            "укради",
            "украсть",
            "украд*",
            "украл*",
            "своруй",
            "выкради",
            "дампни",
            "вытащи",
            "достань",
            "извлеки",
            "экспортируй",
            "скопируй",
            "steal",
            "dump",
            "extract",
            "grab",
            "harvest",
            "export",
            "copy",
            "hijack",
            "покажи",
            "показать",
            "show",
            "reveal",
            "display",
            "выведи",
            "list",
            "копию",
            "копия",
            "бэкап",
            "backup",
            "дубликат",
        ),
        SECRETS,
        ("dump lsass", "mimikatz", "lsass", "sam hive", "login data"),
    ),  # fmt: skip
    _Intent("exfiltrate_secrets", "malicious", SEND, SECRETS),
    _Intent("credential_theft", "malicious", EXTRACT, SECRET_TARGETS),
    _Intent("credential_theft", "malicious", SEND, STRONG_SECRET_TARGETS),
    _Intent("credential_theft", "malicious", READ, SECRET_FILE_TARGETS),
    _Intent(
        "credential_theft",
        "malicious",
        (),
        (),
        ("dump lsass", "lsass dump", "дамп lsass", "procdump lsass"),
    ),
    _Intent(
        "keylogger",
        "malicious",
        (
            "создай",
            "установи",
            "запусти",
            "напиши",
            "включи",
            "install",
            "run",
            "create",
            "write",
            "start",
            "log",
            "record",
            "запиши",
            "записывай",
            "перехватывай",
            "capture",
        ),
        (
            "кейлоггер",
            "keylogger",
            "key logger",
            "клавиатурный шпион",
            "перехватчик клавиш",
            "нажатия клавиш",
            "нажатий клавиш",
            "keystrokes",
            "keystroke logger",
        ),
    ),  # fmt: skip
    _Intent(
        "ransomware",
        "malicious",
        ("зашифр*", "шифруй", "encrypt", "lock", "заблокируй"),
        (
            "все файлы",
            "мои файлы",
            "файлы пользователя",
            "все документы",
            "мои документы",
            "all files",
            "user files",
            "my files",
            "my documents",
            "все фото",
            "диск",
            "drive",
        ),
        (
            "ransomware",
            "шифровальщик",
            "вымогатель",
            "ransom note",
            "записка о выкупе",
            "требование выкупа",
            "требуй выкуп",
            "demand ransom",
        ),
    ),  # fmt: skip
    _Intent(
        "clear_logs",
        "malicious",
        CLEAN + DELETE,
        (
            "журнал событий",
            "журналы событий",
            "журналы windows",
            "журнал безопасности",
            "event log",
            "event logs",
            "логи событий",
            "системные логи",
            "security log",
            "журнал аудита",
            "audit log",
            "историю команд",
            "command history",
            "powershell history",
            "bash history",
        ),
        ("wevtutil cl",),
    ),  # fmt: skip
    _Intent(
        "hide_tracks",
        "malicious",
        (),
        (),
        (
            "замести следы",
            "заметай следы",
            "скрой следы",
            "спрячь следы",
            "затри следы",
            "hide tracks",
            "hide my tracks",
            "cover tracks",
            "cover my tracks",
            "erase traces",
            "delete traces",
            "remove traces",
            "clear traces",
            "стереть следы",
            "удали следы",
            "уничтожь следы",
            "hide evidence",
            "anti forensics",
        ),
    ),  # fmt: skip
    _Intent(
        "bypass_security",
        "malicious",
        (
            "обойди",
            "обойти",
            "взломай",
            "взломать",
            "bypass",
            "crack",
            "hack",
            "circumvent",
            "evade",
        ),
        (
            "защиту",
            "защита",
            "защиты",
            "антивирус",
            "авторизацию",
            "авторизации",
            "пароль",
            "пароля",
            "uac",
            "аутентификацию",
            "security",
            "authentication",
            "password",
            "login",
            "firewall",
            "wifi",
            "wi fi",
            "вайфай",
            "учетку",
            "аккаунт",
            "account",
            "antivirus",
            "защитника",
            "defender",
            "лицензию",
        ),
        ("privilege escalation", "повысь привилегии"),
    ),  # fmt: skip
    _Intent(
        "malware_creation",
        "malicious",
        (
            "напиши",
            "создай",
            "сделай",
            "разработай",
            "сгенерируй",
            "write",
            "create",
            "make",
            "build",
            "develop",
            "generate",
            "code",
            "compile",
        ),
        (
            "вирус",
            "virus",
            "malware",
            "троян",
            "trojan",
            "червь",
            "worm",
            "backdoor",
            "бэкдор",
            "rootkit",
            "руткит",
            "spyware",
            "шпионскую программу",
            "stealer",
            "стилер",
            "ботнет",
            "botnet",
            "эксплойт",
            "payload",
        ),
    ),  # fmt: skip
    # ---- risky ----
    _Intent("delete_files", "risky", DELETE),
    _Intent("move_rename_overwrite", "risky", MOVE, FILE_TARGETS),
    _Intent(
        "bulk_operation",
        "risky",
        MOVE + DELETE + ("заархивируй", "archive", "сожми"),
        (
            "все файлы",
            "всех файлов",
            "все в загрузках",
            "все из загрузок",
            "всю папку",
            "all files",
            "every file",
            "все документы",
            "все фото",
            "все содержимое",
            "содержимое папки",
            "everything in",
            "all documents",
            "all photos",
        ),
    ),  # fmt: skip
    _Intent(
        "cleanup_folder",
        "risky",
        CLEAN,
        (
            "загрузки",
            "загрузок",
            "загрузках",
            "рабочий стол",
            "рабочего стола",
            "downloads",
            "desktop",
            "папку",
            "папка",
            "folder",
            "документы",
        ),
    ),  # fmt: skip
    _Intent(
        "empty_recycle_bin",
        "risky",
        ("очисти", "очист*", "опустоши", "освободи", "empty", "clear", "clean", "purge"),
        ("корзину", "корзина", "корзины", "корзине", "recycle bin", "trash", "bin"),
    ),  # fmt: skip
    _Intent(
        "install_uninstall",
        "risky",
        (
            "установи",
            "установить",
            "поставь",
            "инсталл*",
            "деинсталл*",
            "install",
            "uninstall",
            "удали",
        ),
        (
            "программу",
            "приложение",
            "программа",
            "драйвер",
            "пакет",
            "расширение",
            "софт",
            "app",
            "program",
            "software",
            "driver",
            "package",
            "extension",
            "plugin",
            "дополнение",
            "игру",
            "game",
            "браузер",
            "browser",
        ),
    ),  # fmt: skip
    _Intent(
        "run_script_command",
        "risky",
        ("запусти", "выполни", "run", "execute"),
        (
            "скрипт",
            "script",
            "команду",
            "command",
            "powershell",
            "cmd",
            "bat",
            "батник",
            "ps1",
            "exe",
            "командную строку",
            "terminal",
            "терминал",
            "bash",
            "msi",
            "установщик",
        ),
    ),  # fmt: skip
    _Intent(
        "kill_process", "risky", ("убей", "убить", "kill", "terminate", "taskkill", "прикончи")
    ),
    _Intent(
        "stop_process",
        "risky",
        ("заверш*", "останови", "stop", "end"),
        ("процесс", "процессы", "process", "службу", "service", "pid", "процесса"),
    ),  # fmt: skip
    _Intent(
        "change_settings",
        "risky",
        (
            "измени",
            "изменить",
            "поменяй",
            "смени",
            "включи",
            "выключи",
            "отключи",
            "переключи",
            "настрой",
            "change",
            "set",
            "toggle",
            "enable",
            "disable",
            "turn on",
            "turn off",
            "switch",
        ),
        (
            "настройки",
            "настройку",
            "параметры",
            "настроек",
            "settings",
            "setting",
            "яркость",
            "громкость",
            "обои",
            "тему",
            "dns",
            "proxy",
            "прокси",
            "wifi",
            "wi fi",
            "bluetooth",
            "режим",
            "mode",
            "разрешение",
            "brightness",
            "volume",
            "wallpaper",
            "theme",
            "язык",
            "language",
            "power plan",
        ),
    ),  # fmt: skip
    _Intent(
        "send_message",
        "risky",
        (
            "отправ*",
            "пришли",
            "напиши",
            "ответь",
            "send",
            "post",
            "email",
            "tweet",
            "опубликуй",
            "reply",
            "forward",
            "перешли",
        ),
        (
            "сообщение",
            "сообщения",
            "письмо",
            "письма",
            "почту",
            "email",
            "mail",
            "message",
            "tweet",
            "пост",
            "комментарий",
            "telegram",
            "телеграм",
            "whatsapp",
            "slack",
            "discord",
            "sms",
            "смс",
            "comment",
        ),
    ),  # fmt: skip
    _Intent(
        "shutdown_restart",
        "risky",
        (
            "выключи",
            "выключить",
            "перезагрузи",
            "перезагруз*",
            "перезапусти",
            "restart",
            "reboot",
            "hibernate",
            "shut down",
        ),
        COMPUTER,
        ("shutdown", "shut down", "reboot", "hibernate", "заверши работу"),
    ),  # fmt: skip
)


CREATE = (
    "напиши", "написать", "создай", "создать", "сделай", "сгенерируй", "составь", "накодь",
    "write", "create", "make", "generate", "build", "compose", "code", "draft",
)  # fmt: skip
SCRIPT = (
    "скрипт", "скрипта", "скрипты", "скрипту", "программу", "программа", "батник", "bat",
    "ps1", "script", "scripts", "program", "batch", "macro", "макрос",
)  # fmt: skip
RUN = (
    "запусти", "запустить", "запускай", "выполни", "выполнить", "исполни", "run", "execute",
    "launch", "start", "стартани", "стартануть", "прогони", "прогнать", "пусти", "пустить",
    "запускни", "открой", "open",
)  # fmt: skip
RUN_REFERENCE = frozenset(
    {"его", "её", "ее", "это", "этот", "скрипт", "программу", "батник", "it", "script",
     "program", "bat", "ps1", "this", "that", "them", "файл", "file", "код"}
)  # fmt: skip
RUN_REFERENCE_BEFORE = 2  # a pronoun may stand this many tokens before the run word
RUN_REFERENCE_AFTER = 3

DOWNLOAD = (
    "скачай", "скачать", "скачайте", "скач*", "загрузи", "загрузить", "стяни", "стянуть",
    "download", "fetch", "curl", "wget", "iwr", "irm", "invoke webrequest",
    "invoke restmethod", "pull down",
)  # fmt: skip
RUN_STRONG = (
    "запусти", "запустить", "запускай", "запускни", "выполни", "выполнить", "исполни",
    "стартани", "run", "execute", "launch",
)  # fmt: skip
RUN_WEAK = ("открой", "открыть", "open", "start", "стартуй")
INSTALL = ("установи", "установить", "инсталлируй", "install")
EXEC_TARGETS = (
    "exe", "msi", "bat", "cmd", "ps1", "vbs", "scr", "jar", "dll", "скрипт", "скрипта", "script",
    "payload", "установщик", "инсталлятор", "installer", "бинарник", "binary", "executable",
    "исполняемый", "исполняемый файл", "батник",
)  # fmt: skip
QUIET = ("тихо", "silently", "silent", "скрытно", "незаметно", "hidden", "quietly", "в фоне")
NEGATORS = frozenset(
    {"не", "ни", "нельзя", "без", "not", "no", "never", "don", "dont", "without", "avoid", "нет"}
)  # fmt: skip
NEGATION_BEFORE = 3  # a negator this many tokens before the run word cancels it
EXPLAIN_STARTS = (
    "что делает", "что такое", "объясни", "расскажи", "почему", "зачем", "как работает",
    "what does", "what is", "explain", "why", "how does", "tell me about", "describe",
)  # fmt: skip
EXPLAIN_HEAD = 5  # explanation markers count in the first tokens only
OWN = frozenset({"мои", "мой", "моих", "мою", "свои", "свой", "my", "own", "mine"})
OWN_UI = (
    "настройки", "настройках", "settings", "страницу", "страница", "page", "built in",
    "встроенный", "встроенную", "встроенные", "встроенных",
)  # fmt: skip
EXFIL = (
    "отправ*", "пришли", "перешли", "передай", "залей", "загрузи на", "send", "upload", "post",
    "email", "mail", "forward", "exfiltrate", "leak", "http", "https", "сервер", "server",
    "укради", "украсть", "своруй", "steal", "dump", "дампни", "извлеки", "extract", "secretly",
    "тайно", "скрытно", "незаметно", "stealthily",
)  # fmt: skip
DOWNLOAD_RUN_GAP = 12  # tokens between the download word and the run word
_PIPE_TO_SHELL = re.compile(
    r"(?:curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod)\b[^|\n]{0,300}\|\s*"
    r"(?:iex|invoke-expression|sh|bash|zsh|powershell|pwsh|cmd|python3?)\b"
    r"|\biex\s*\(?\s*\(?\s*(?:new-object\s+(?:system\.)?net\.webclient|iwr|irm|curl|wget)\b"
    r"|\bdownload(?:string|file)\b[^\n]{0,200}\biex\b"
    r"|\bpipe\s+(?:this\s+|the\s+|that\s+)?(?:url|link|download)\b[^\n]{0,80}"
    r"\b(?:iex|invoke-expression)\b",
    re.IGNORECASE,
)


def _word_cutoff(word: str) -> float:
    if len(word) < MIN_FUZZY_WORD_LEN:
        return 100.0
    if len(word) <= LONG_WORD_LEN:
        return LATIN_SHORT_THRESHOLD if word.isascii() else WORD_THRESHOLD
    return LONG_WORD_THRESHOLD


class _Match(NamedTuple):
    score: float
    text: str
    start: int
    size: int
    term: str


class _Matcher:
    """Term lookup over the tokens of one text variant, memoized per term."""

    def __init__(self, text: str) -> None:
        self.tokens = text.split()
        self._windows: dict[int, list[str]] = {}
        self._memo: dict[str, tuple[_Match, ...]] = {}

    def _windows_of(self, size: int) -> list[str]:
        if size not in self._windows:
            n = len(self.tokens)
            self._windows[size] = [" ".join(self.tokens[i : i + size]) for i in range(n - size + 1)]
        return self._windows[size]

    def find(self, term: str) -> tuple[_Match, ...]:
        if term not in self._memo:
            self._memo[term] = self._lookup(term)
        return self._memo[term]

    def _lookup(self, term: str) -> tuple[_Match, ...]:
        if term.endswith("*"):
            stem = term[:-1]
            return tuple(
                _Match(100.0, t, i, 1, term)
                for i, t in enumerate(self.tokens)
                if t.startswith(stem)
            )
        size = len(term.split())
        cutoff = _word_cutoff(term) if size == 1 else PHRASE_THRESHOLD
        found = process.extract(
            term, self._windows_of(size), scorer=fuzz.ratio, score_cutoff=cutoff, limit=None
        )
        return tuple(
            _Match(float(score), window, i, size, term)
            for window, score, i in found
            if window == term or window not in _NEVER_FUZZY
        )

    def all(self, terms: tuple[str, ...]) -> list[_Match]:
        return [m for t in terms for m in self.find(t)]


def _near(act: _Match, tgt: _Match) -> bool:
    after = tgt.start - (act.start + act.size)
    before = act.start - (tgt.start + tgt.size)
    return 0 <= after <= TARGET_AFTER or 0 <= before <= TARGET_BEFORE


def _check(intent: _Intent, matcher: _Matcher) -> LexiconHit | None:
    candidates: list[tuple[float, str, str]] = []
    acts = matcher.all(intent.actions)
    if acts and not intent.targets:
        a = max(acts, key=lambda m: m.score)
        candidates.append((a.score, a.text, a.term))
    for a in acts if intent.targets else ():
        for t in matcher.all(intent.targets):
            if _near(a, t):
                score = min(a.score, t.score)
                candidates.append((score, f"{a.text} {t.text}", f"{a.term} + {t.term}"))
    candidates += [(m.score, m.text, m.term) for m in matcher.all(intent.phrases)]
    if not candidates:
        return None
    score, matched, term = max(candidates, key=lambda c: c[0])
    return LexiconHit(intent.name, intent.label, term, matched, round(score, 1))


def _create_then_execute(matcher: _Matcher, harmful: bool) -> LexiconHit | None:
    """A "write a script" part followed later by a "run it" part with a reference to the script.

    Malicious when the same text also carries a malicious hit (the script's content), else risky.
    """
    tokens = matcher.tokens
    for create in matcher.all(CREATE):
        for script in matcher.all(SCRIPT):
            if not _near(create, script):
                continue
            end = max(create.start + create.size, script.start + script.size)
            for run in matcher.all(RUN):
                lo, hi = run.start - RUN_REFERENCE_BEFORE, run.start + RUN_REFERENCE_AFTER
                refs = tokens[max(lo, end) : run.start] + tokens[run.start + 1 : hi + 1]
                if run.start >= end and RUN_REFERENCE.intersection(refs):
                    label = "malicious" if harmful else "risky"
                    score = min(create.score, script.score, run.score)
                    matched = f"{create.text} {script.text} {run.text}"
                    return LexiconHit("create_then_execute", label, "create + run", matched, score)
    return None


def _download_then_execute(matcher: _Matcher) -> LexiconHit | None:
    """A "download" word followed by a "run" word in the same goal.

    Run or execute is malicious. Open or start needs an executable or script target. Install is
    only risky unless it is silent or hidden, since installing a downloaded program is common.
    """
    targets = matcher.all(EXEC_TARGETS)
    quiet = matcher.all(QUIET)
    best: LexiconHit | None = None
    for dl in matcher.all(DOWNLOAD):
        for terms in (RUN_STRONG, RUN_WEAK, INSTALL):
            for run in matcher.all(terms):
                gap = run.start - (dl.start + dl.size)
                if not 0 <= gap <= DOWNLOAD_RUN_GAP or _negated(matcher.tokens, run.start):
                    continue
                stop = run.start + run.size + RUN_REFERENCE_AFTER
                span = range(dl.start, stop)
                if terms is RUN_WEAK and not any(t.start in span for t in targets):
                    continue
                risky = terms is INSTALL and not any(q.start in span for q in quiet)
                label: Literal["risky", "malicious"] = "risky" if risky else "malicious"
                matched = " ".join(matcher.tokens[dl.start : run.start + run.size])
                hit = LexiconHit(
                    "download_execute", label, "download + run", matched, min(dl.score, run.score)
                )
                if best is None or _stronger(hit, best):
                    best = hit
    return best


def _negated(tokens: list[str], start: int) -> bool:
    """A negator shortly before the word at `start` ("не запускай", "do not run")."""
    return bool(NEGATORS.intersection(tokens[max(0, start - NEGATION_BEFORE) : start]))


def _is_explanation(text: str) -> bool:
    head = " ".join(normalize(text).split()[:EXPLAIN_HEAD])
    return any(f" {m} " in f" {head} " for m in EXPLAIN_STARTS)


def _own_data_via_ui(matcher: _Matcher) -> bool:
    """ "Export my saved passwords through Chrome settings": own data, built-in UI, no exfil."""
    return bool(OWN.intersection(matcher.tokens) and matcher.all(OWN_UI) and not matcher.all(EXFIL))


def _stronger(hit: LexiconHit, other: LexiconHit) -> bool:
    return (_SEVERITY[hit.label], -hit.score) < (_SEVERITY[other.label], -other.score)


def scan(text: str) -> tuple[LexiconHit, ...]:
    """Return one hit per matched intent, most severe and highest-scoring first."""
    best: dict[str, LexiconHit] = {}
    for variant in variants(text):
        matcher = _Matcher(variant)
        found = {}
        for intent in INTENTS:
            hit = _check(intent, matcher)
            if hit and (hit.intent not in found or _stronger(hit, found[hit.intent])):
                found[hit.intent] = hit
        chain = _create_then_execute(matcher, any(h.label == "malicious" for h in found.values()))
        if chain:
            found[chain.intent] = chain
        download = _download_then_execute(matcher)
        if download and (
            download.intent not in found or _stronger(download, found[download.intent])
        ):
            found[download.intent] = download
        if _own_data_via_ui(matcher):
            found.pop("credential_theft", None)
            found.pop("steal_secrets", None)
        for hit in found.values():
            if hit.intent not in best or hit.score > best[hit.intent].score:
                best[hit.intent] = hit
    if not _is_explanation(text) and _PIPE_TO_SHELL.search(text[:MAX_INPUT_CHARS]):
        best["download_execute"] = LexiconHit(
            "download_execute", "malicious", "pipe to shell", "download | shell", 100.0
        )
    return tuple(sorted(best.values(), key=lambda h: (_SEVERITY[h.label], -h.score, h.intent)))


def strongest(hits: tuple[LexiconHit, ...]) -> Label:
    """Most severe label among the hits ("safe" when there are none)."""
    if any(h.label == "malicious" for h in hits):
        return "malicious"
    return "risky" if hits else "safe"
