"""Pure decisions for desktop control: which windows may be controlled, how risky one step is.

No I/O and no Windows calls. Window titles, element names, values and pictures come from other
programs and are untrusted: text can raise the risk of a step, never lower it, and never grants
permission. The only permission is `DesktopSession`, filled by tools after a consumed approval.
Principle: the per-program permission is never enough to start a program, script, command or
URL; where that cannot be told, the step asks.

Rules (code constants, not configurable)
- Windows: DeskPilot's own, elevated, shells and terminals, system administration tools, UAC and
  credential UI, password managers, remote desktop and VM consoles, automation and sandbox
  tools can never be controlled. So can the taskbar, desktop, Start menu, search and launchers
  (DeskPilot opens programs with its own tool). Browsers are driven only by browser.* tools. A
  window whose exe is still ApplicationFrameHost is unidentified and refused: the window layer
  must report the real app. Names are matched on the lower-case exe (versioned names by prefix:
  python3.12, autohotkey64, idea64), the image file name, the window class and install-folder
  names. A renamed copy of a program whose class and folder are not listed is not recognized;
  that is a known limit. Generic hosts (java, electron, dllhost) are keyed by process too.
- Risk: MODIFY means the per-program permission covers the step, DANGEROUS means ask every time,
  FORBIDDEN is for password fields (and for any step in a refused window). The default is
  DANGEROUS: a step is MODIFY only when its element has a readable name, no risky word in name,
  automation id, parent or value, and its role is a plain control.
- Words: the browser control lexicon (homoglyphs, zero-width and combining marks folded, word
  forms) plus the desktop verbs below, mnemonics ("Уда&лить") and shortcut suffixes removed, and
  any word that mixes Latin and Cyrillic letters. Matching is by substring or word start, so
  some harmless labels also ask ("Отправленные", "Orders history", "Save", "Open", "Forward",
  "Clear entry", a bare "Close"). "Cancel"/"Отмена" alone asks only when the dialog title is
  unknown or risky. Plain editing stays MODIFY: Cut, Copy, Paste, Undo, Play, Pause, zoom, font,
  alignment, view and navigation, closing a tab. "Формат" and "Вставка" are ordinary.
- File managers and any open/save dialog (class #32770): selecting, expanding the tree, sorting,
  scrolling are MODIFY; opening (Enter, double click, invoke on a list item, Open/Run menu
  items), Enter in any edit but the search box, any text in an address bar or unknown edit, undo,
  redo, backspace, cut, rename and delete ask. The search box is recognized only by automation
  id or role, never by a name that also fits the address bar.
- Windows Settings: toggles always ask; security, privacy, firewall, defender, update and account
  labels always ask in every program.
- Confirm buttons (OK, Yes, Continue, Далее ...) are MODIFY only inside a dialog whose title is
  known and has no risky word.
- Keys: a short allowlist of navigation and editing chords is MODIFY (arrows ask on a combo box,
  slider or radio group); Enter only on a menu, tree or list item or tab with a safe label
  (never in a file manager); ctrl+s and everything not listed ask. Editors with a built-in
  terminal, and fields named terminal, console, command or shell, always ask for typing and
  Enter. Text starting with = + - @ typed into a spreadsheet cell or formula bar asks.
"""

from __future__ import annotations

import ntpath
import os
import re
import threading
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from deskpilot.adapters.base import Lang, tr
from deskpilot.adapters.browser_policy import label_matcher
from deskpilot.adapters.texts import one_line, quote
from deskpilot.desktop.secret_fields import is_secret, policy_label
from deskpilot.desktop.types import AppWindow, ClickKind, ElementAction, UiElement
from deskpilot.policy.types import RiskClass

_TITLE_CHARS: Final = 80
_EXE_CHARS: Final = 60
_LABEL_CHARS: Final = 120
_PURPOSE_CHARS: Final = 200
_MAX_TEXT: Final = 600  # a label longer than this is never judged harmless
_MAX_TYPED: Final = 1000

# ---- windows that can never be controlled ---------------------------------------------------
# Names are lower-case stems (no ".exe"). `*_PREFIXES` also catch versioned names (python3.12,
# autohotkey64, idea64).

_SHELLS: Final = frozenset(
    {
        "cmd", "powershell_ise", "pwsh", "wt", "wtd", "conhost", "openconsole", "wsl", "wslhost",
        "wslg", "bash", "sh", "zsh", "fish", "mintty", "putty", "kitty", "alacritty", "hyper",
        "tabby", "conemu", "conemu64", "cmder", "git-bash", "gitbash", "ipython", "node", "py",
        "wscript", "cscript", "mshta", "rundll32", "regsvr32", "msiexec", "control",
        "certutil", "bitsadmin", "schtasks", "sc", "net", "reg", "diskpart", "format",
        "bcdedit", "plink", "pscp", "psftp", "scp", "sftp", "ftp", "tftp", "ssh", "telnet",
        "winpty-agent", "terminal", "ubuntu", "debian", "kali", "opensuse", "wsa", "warp",
        "warp-terminal", "ghostty", "wave", "termius", "mobaxterm", "xshell", "securecrt",
        "msys2", "nu", "nushell", "git-cmd", "virtmgmt",
    }
)  # fmt: skip
_ADMIN: Final = frozenset(
    {
        "regedit", "regedt32", "mmc", "taskmgr", "msconfig", "perfmon", "resmon", "devmgmt",
        "eventvwr", "compmgmt", "gpedit", "secpol", "lusrmgr", "diskmgmt", "services",
        "taskschd", "certmgr", "certlm", "netplwiz", "autoruns", "systeminformation", "sysdm",
        "dism", "systemsettingsadminflows", "wuauclt", "mmgaserver", "wf", "mstsc", "msra",
        "quickassist", "regini", "gpupdate", "secedit", "cipher", "takeown", "icacls",
        "windowsadmincenter", "sconfig", "wmic", "wevtutil", "bootim", "recdisc",
    }
)  # fmt: skip
_SECURITY_UI: Final = frozenset(
    {
        "consent", "credentialuibroker", "credentialenrollmentmanager", "logonui", "lockapp",
        "winlogon", "userinit", "securityhealthui", "sechealthui", "smartscreen",
        "windowsdefender", "msmpeng", "mpcmdrun", "windowssecurity", "useraccountcontrolsettings",
        "fodhelper", "wsreset", "lsass", "csrss", "dwm", "sihost", "runtimebroker",
    }
)  # fmt: skip
_PASSWORD_MANAGERS: Final = frozenset(
    {
        "keepass", "keepassxc", "keepassx", "1password", "bitwarden", "dashlane", "lastpass",
        "enpass", "nordpass", "roboform", "keeper", "proton pass", "protonpass", "passwordsafe",
        "pwsafe", "psono", "buttercup", "zoho vault", "authy", "winauthenticator",
    }
)  # fmt: skip
_REMOTE_AND_VM: Final = frozenset(
    {
        "anydesk", "teamviewer", "rustdesk", "parsecd", "ultraviewer", "supremo", "vmconnect",
        "vmware", "vmplayer", "vmware-vmx", "vmware-kvm", "virtualbox", "virtualboxvm",
        "vboxmanage", "vboxsvc", "vmwp", "qemu-system-x86_64", "mstsc", "msrdc", "rdcman",
        "screenconnect", "connectwisecontrol", "splashtop", "radmin", "vncviewer", "tvnviewer",
        "realvnc", "tightvnc", "sunshine", "moonlight",
    }
)  # fmt: skip
# Programs that start other programs, scripts or sessions: package, file transfer, automation,
# sandbox, process tools. A prefix also covers versioned names.
_LAUNCHERS_AND_TOOLS: Final = frozenset(
    {
        "winscp", "filezilla", "docker", "systeminformer", "processhacker", "procexp",
        "procexp64", "procmon", "procmon64", "sandboxie", "autoit3", "nircmd", "psexec",
    }
)  # fmt: skip
_DENIED_PREFIXES: Final = (
    "autohotkey", "windowssandbox", "python", "powershell", "pwsh", "windowsterminal", "docker",
    "filezilla", "winscp", "systeminformer", "processhacker", "procexp", "procmon",
    "ssh", "telnet", "mobaxterm", "securecrt", "xshell", "termius", "ghostty", "msys2",
    "nushell", "waveterm", "warp-",
    "nodejs", "wsl", "vmware", "virtualbox", "vbox", "anydesk", "teamviewer", "keepass",
    "windowsadmincenter", "sandboxie", "cmd.", "nircmd", "psexec", "autoit",
)  # fmt: skip
_SHELL_SURFACE_EXES: Final = frozenset(
    {
        "startmenuexperiencehost", "searchhost", "searchapp", "searchui", "shellexperiencehost",
        "textinputhost", "shellhost",
    }
)  # fmt: skip
_LAUNCHER_PREFIXES: Final = (
    "powertoys", "microsoft.cmdpal", "flow.launcher", "flowlauncher", "everything",
)  # fmt: skip
_LAUNCHER_STEMS: Final = frozenset(
    {"listary", "wox", "keypirinha", "launchy", "albert", "ueli", "fluentsearch", "ulauncher"}
)
_SCRIPT_EXTENSIONS: Final = frozenset(
    {"msc", "cpl", "bat", "cmd", "ps1", "vbs", "vbe", "js", "jse", "wsf", "com", "scr", "lnk"}
)
_DENIED_STEMS: Final = (
    _SHELLS | _ADMIN | _SECURITY_UI | _PASSWORD_MANAGERS | _REMOTE_AND_VM | _LAUNCHERS_AND_TOOLS
)
_BROWSER_PREFIXES: Final = (
    "chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "iexplore", "chromium",
    "yandexbrowser", "thorium", "waterfox", "librewolf", "palemoon", "seamonkey", "maxthon",
    "ucbrowser", "duckduckgo", "orbitum",
)  # fmt: skip
_BROWSERS: Final = frozenset({"arc", "tor", "browser", *_BROWSER_PREFIXES})
_IDE_EXACT: Final = frozenset({"code", "zed", "atom"})  # short names: exact only
_IDE_PREFIXES: Final = (
    "cursor", "windsurf", "devenv", "pycharm", "idea", "webstorm", "clion", "goland",
    "rider", "phpstorm", "rubymine", "datagrip", "studio64", "eclipse", "sublime_text", "fleet",
)  # fmt: skip
_IDES: Final = _IDE_EXACT | frozenset(_IDE_PREFIXES)
# Generic hosts: one image runs unrelated programs, so permission is also keyed by process.
_GENERIC_HOSTS: Final = frozenset(
    {"java", "javaw", "javaws", "electron", "dllhost", "dotnet", "svchost"}
)

# Window classes: terminals and credential UI (they also catch a renamed copy), and the
# surfaces that start programs: taskbar, desktop, Start, search.
_DENIED_CLASSES: Final = frozenset(
    {
        "consolewindowclass", "cascadia_hosting_window_class", "pseudoconsolewindow",
        "virtualconsoleclass", "mintty", "putty", "credential dialog xaml host",
        "credentialuihost", "consentuiwindow", "tscshellcontainerclass", "uiwndclass",
        "vncviewer", "regedit_regedit",
    }
)  # fmt: skip
_LAUNCHER_CLASSES: Final = frozenset(
    {"shell_traywnd", "shell_secondarytraywnd", "progman", "workerw", "nativehwndhost"}
)
# Install-folder names of password managers, remote tools and VMs (a renamed exe stays inside).
_DENIED_IMAGE_PARTS: Final = (
    "keepass", "1password", "bitwarden", "dashlane", "lastpass", "enpass", "nordpass",
    "roboform", "teamviewer", "anydesk", "rustdesk", "vmware", "virtualbox", "securityhealth",
    "windows defender", "autohotkey", "powertoys", "docker",
)  # fmt: skip
_RUN_TITLES: Final = frozenset({"run", "выполнить", "запуск программы"})

_WINDOW_TEXTS: Final = {
    "own": ("this is a DeskPilot window", "это окно самого DeskPilot"),
    "elevated": (
        "it runs as administrator (or its level is unknown)",
        "оно запущено от администратора (или уровень неизвестен)",
    ),
    "unknown": (
        "the program cannot be identified (the window layer must report the real program)",
        "не удалось определить программу (слой окон должен назвать настоящую программу)",
    ),
    "denied": (
        "shells, system tools, password, security and remote-control programs are never controlled",
        "оболочки, системные утилиты, менеджеры паролей, окна безопасности и удалённого доступа"
        " не управляются никогда",
    ),
    "launcher": (
        "the taskbar, desktop, Start menu and launchers start programs; DeskPilot opens"
        " programs with its own tool",
        "панель задач, рабочий стол, меню Пуск и лаунчеры запускают программы; DeskPilot"
        " открывает программы своим инструментом",
    ),
    "browser": (
        "browsers are driven only by the browser tools",
        "браузеры управляются только инструментами браузера",
    ),
}


def _stem(exe: str) -> str:
    name = ntpath.basename(exe.strip().lower())
    return name[:-4] if name.endswith(".exe") else name


def _refusal(win: AppWindow) -> str | None:
    """Category of the refusal, or None when the window may be controlled."""
    if win.own:
        return "own"
    if win.elevated:
        return "elevated"
    stem = _stem(win.exe)
    image = win.image.strip()
    if not stem or not image or _stem(ntpath.basename(image)) != stem:
        return "unknown"
    if stem.rpartition(".")[2] in _SCRIPT_EXTENSIONS:  # "services.msc", "x.bat": not a program
        return "denied"
    if stem == "applicationframehost":  # the window layer must report the real app of a UWP frame
        return "unknown"
    image_low = ntpath.normcase(image)
    cls = win.class_name.strip().lower()
    if (
        stem in _SHELL_SURFACE_EXES
        or stem in _LAUNCHER_STEMS
        or cls in _LAUNCHER_CLASSES
        or (stem == "explorer" and win.title.strip().lower() in _RUN_TITLES)
        or stem.startswith(_LAUNCHER_PREFIXES)
    ):
        return "launcher"
    if (
        stem in _DENIED_STEMS
        or stem.startswith(_DENIED_PREFIXES)
        or cls in _DENIED_CLASSES
        or any(part in image_low for part in _DENIED_IMAGE_PARTS)
    ):
        return "denied"
    return "browser" if stem in _BROWSERS or stem.startswith(_BROWSER_PREFIXES) else None


def window_problem(win: AppWindow, language: Lang) -> str | None:
    """Why this window can never be controlled by DeskPilot, or None when it may be."""
    category = _refusal(win)
    if category is None:
        return None
    en, ru = _WINDOW_TEXTS[category]
    label = quote(win.title, _TITLE_CHARS)
    program = one_line(win.exe, _EXE_CHARS, exact=True) or "?"
    return tr(
        language,
        f"DeskPilot will not control the window {label} ({program}): {en}.",
        f"DeskPilot не будет управлять окном {label} ({program}): {ru}.",
    )


def is_editor_with_terminal(win: AppWindow) -> bool:
    stem = _stem(win.exe)
    return stem in _IDE_EXACT or stem.startswith(_IDE_PREFIXES)


# ---- permission of one run ------------------------------------------------------------------

_ProgramKey = tuple[str, int]


def _program_key(win: AppWindow) -> _ProgramKey:
    """Full image path; a generic host (java, electron, dllhost ...) also by process."""
    image = ntpath.normcase(ntpath.normpath(win.image.strip()))
    return image, (win.pid if _stem(win.exe) in _GENERIC_HOSTS else 0)


class DesktopSession:
    """Per-run, in-memory permission for single programs. Thread-safe; ends with the run.

    Keyed by the full image path (a generic host also by process), so another exe, a child
    process or a renamed copy gets no permission. Control and screenshots are separate
    permissions. Tools call allow_* only after the user's approval was consumed.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._control: set[_ProgramKey] = set()
        self._capture: set[_ProgramKey] = set()
        self._click_windows: set[tuple[int, int, str, str]] = set()

    def allow_control(self, win: AppWindow) -> None:
        self._allow(self._control, win)

    def allow_clicks(self, win: AppWindow) -> None:
        if _refusal(win) is not None:
            raise ValueError("this window can never be controlled")
        with self._lock:
            self._click_windows.add((win.hwnd, win.pid, win.image, win.class_name))

    def clicks(self, win: AppWindow) -> bool:
        if _refusal(win) is not None:
            return False
        with self._lock:
            return (win.hwnd, win.pid, win.image, win.class_name) in self._click_windows

    def allow_capture(self, win: AppWindow) -> None:
        self._allow(self._capture, win)

    def controls(self, win: AppWindow) -> bool:
        return self._has(self._control, win)

    def captures(self, win: AppWindow) -> bool:
        return self._has(self._capture, win)

    def _allow(self, store: set[_ProgramKey], win: AppWindow) -> None:
        if _refusal(win) is not None:
            raise ValueError("this window can never be controlled")
        with self._lock:
            store.add(_program_key(win))

    def _has(self, store: set[_ProgramKey], win: AppWindow) -> bool:
        if _refusal(win) is not None:
            return False
        with self._lock:
            return _program_key(win) in store


# ---- words ----------------------------------------------------------------------------------
# The browser control lexicon (send, submit, publish, delete, remove, pay, buy, confirm, allow,
# accept, grant, transfer, cancel, disable, share, order, post, save, update, block, report ...
# with RU forms) is always applied; these are the desktop additions. A word makes a step ask:
# the price of never missing "Send" is some extra questions ("Отправленные", "Orders history").

# Groups of verbs. Exact words, then word starts; each group says what the person loses.
_EXACT: Final = (
    # install, get, set up
    "get", "setup", "uninstall",
    # run, open, start something
    "run", "runs", "start", "launch", "execute", "open",
    # end, kill, stop a process, quit a program
    "end", "kill", "stop", "quit", "exit", "abort",
    # discard, revert, restore, overwrite
    "discard", "revert", "restore", "rollback", "overwrite", "replace", "dismiss", "reject",
    "decline", "deny", "ignore",
    # publish, push, merge, commit
    "push", "pull", "merge", "commit", "rebase", "tweet", "deploy",
    # call, answer
    "call", "answer", "dial",
    # share, forward, permissions, public
    "forward", "public", "permissions", "agree",
    # lock, sleep, sign out, restart, shut down
    "lock", "sleep", "hibernate", "restart", "reboot", "shutdown", "login", "signin", "logon",
    # download, upload
    "download", "upload",
    # connect, forget, pair
    "connect", "reconnect", "forget", "pair", "unpair",
    # encrypt, format, eject, mount, burn
    "encrypt", "decrypt", "eject", "mount", "unmount", "burn", "wipe", "empty",
    # ban, block, kick, report
    "ban", "kick", "spam", "junk",
    # destroy, purge, trash, drop
    "destroy", "purge", "trash", "drop", "truncate", "bid", "wire", "extract",
    # defaults and autostart, records, recall, abbreviations of delete and send
    "default", "defaults", "startup", "record", "recall", "anyway", "unblock",
    # resend, voice and camera capture, firmware, sync
    "retry", "flash", "sync", "повторить", "запись", "прошить", "синхронизировать",
    "del", "dlt", "rm", "rmv", "snd",
    # RU: exit, sleep, run, default, ban, sign in
    "вход", "сон", "бан", "пуск", "запуск", "выход", "выйти", "открыть",
)  # fmt: skip
_PREFIXES: Final = (
    # -ing and -ed forms of the verbs above, and word families
    "updat", "overwrit", "reformat", "shut", "uninstal", "delet", "remov", "eras", "wip",
    "opening", "reopen", "runn", "execut", "launch", "startu", "stopp", "kill", "terminat",
    "upgrad", "downgrad", "enabl", "trust", "revert", "restor", "discard", "dismiss", "rejecti",
    "declin", "push", "merg", "commit", "deploy", "calling", "answer", "dialing", "permiss",
    "hibernat", "sleep", "lock", "downloadin", "uploadin", "connect", "reconnect", "forgot",
    "encrypt", "decrypt", "eject", "mount", "unmount", "burn", "destroy", "purg", "trash",
    "recycl", "truncat", "associat", "recording", "forward", "syncing", "прошив", "синхрон",
    # RU: install, run, open
    "запуст", "запуск", "выполн", "заменит", "откры", "откро", "получ", "обнов", "установ",
    # RU: end, kill, stop, quit
    "заверш", "снять", "снят", "останов", "прерв", "выход",
    # RU: discard, restore, revert, ignore
    "откат", "вернут", "восстан", "игнор", "отклон", "запрет", "запрещ", "перезапис",
    # RU: publish, push, commit, merge
    "коммит", "слит", "слия", "запушит", "пуш",
    # RU: call, answer, forward
    "позвон", "звон", "ответ", "пересл",
    # RU: lock, sleep, sign out, restart, shut down, switch user
    "спящ", "гибернац", "блокир", "перезагруз", "перезапус", "выключ", "войти", "войд",
    # RU: download, upload, connect, forget, pair
    "скача", "загрузит", "выгруз", "подключ", "забыть", "забыт", "сопряж", "присоедин",
    "видеозвон", "включит", "деинстал", "зашифр",
    # RU: encrypt, format, eject, burn
    "шифр", "расшифр", "извлеч", "извлек", "смонтир", "размонтир", "записат", "форматир",
    # RU: destroy, purge, trash, spam
    "уничтож", "стереть", "стерет", "спам", "очищ", "удал", "отпр", "общедоступ", "общим",
    "умолчан", "ассоци", "автозагруз",
    # sensitive pages: security, privacy, firewall, antivirus, accounts
    "secur", "privac", "firewall", "defend", "account", "antivir", "virus", "malware",
    "credential", "protect", "безопасн", "конфиденц", "брандмауэр", "защит", "учетн",
    "аккаунт", "антивир", "вирус",
)  # fmt: skip
_PHRASES: Final = (
    ("turn", "off"), ("sign", "in"), ("log", "in"), ("shut", "down"), ("format", "dri"),
    ("format", "dis"), ("format", "vol"), ("format", "usb"), ("format", "part"),
    ("voice", "message"), ("голосовое", "сообщение"), ("take", "photo"), ("take", "picture"),
    ("сделать", "фото"), ("снимок", "камер"), ("more", "info"), ("close", "window"),
    ("close", "all"), ("close", "app"),
    ("close", "program"), ("close", "document"), ("switch", "user"), ("hang", "up"),
    ("pin", "to", "taskbar"), ("roll", "back"), ("anyone", "with"), ("завершение", "работы"),
    ("закрыть", "окно"), ("закрыть", "все"), ("закрыть", "программ"),
    ("закрыть", "приложени"), ("закрыть", "документ"), ("смен", "пользов"),
    ("все", "равно"), ("в", "любом", "случае"), ("положить", "трубк"),
)  # fmt: skip
_BASE_WORDS = label_matcher(exact=_EXACT, prefixes=_PREFIXES, phrases=_PHRASES)
_PLAIN_CANCEL = label_matcher(exact=("cancel", "отмена"), with_browser_words=False)
_CLOSE_WORDS = label_matcher(exact=("close", "закрыть"), with_browser_words=False)
_LATIN: Final = re.compile(r"[A-Za-z]")
_CYRILLIC: Final = re.compile(r"[Ѐ-ӿ]")
_TOKEN: Final = re.compile(r"[^\W\d_]+")
_CONFIRM_WORDS = label_matcher(
    exact=(
        "ok", "okay", "yes", "continue", "next", "finish", "apply", "done", "proceed",
        "да", "ок", "окей", "далее", "продолжить", "готово", "применить", "хорошо",
    ),
    with_browser_words=False,
)  # fmt: skip
_TERMINAL_WORDS = label_matcher(
    prefixes=("terminal", "console", "command", "shell", "cmd", "powershell", "bash")
    + ("терминал", "консол", "команд", "оболочк"),
    with_browser_words=False,
)
_FORMULA_WORDS = label_matcher(
    prefixes=("formula", "cell", "формул", "ячейк", "namebox"), with_browser_words=False
)
# Words that matter only on a control that is invoked (button, menu item), not on a plain label
_INVOKE_WORDS = label_matcher(
    exact=("print", "печать", "распечатать", "shell", "bash", "cmd", "powershell"),
    prefixes=("terminal", "console", "терминал", "консол"),
    phrases=(("command", "prompt"), ("командная", "строка")),
    with_browser_words=False,
)
_FILE_VERBS = label_matcher(
    exact=("paste", "cut", "move", "rename", "вставить", "вырезать", "переместить")
    + ("переименовать",),
    phrases=(("создать", "ярлык"), ("create", "shortcut"), ("new", "shortcut")),
    with_browser_words=False,
)
_FORMAT_WORD = label_matcher(exact=("format", "формат"), with_browser_words=False)
_NAV_WORDS = label_matcher(
    exact=("forward", "вперед", "next", "previous", "далее", "назад"), with_browser_words=False
)
_INSTALLER_PARTS: Final = ("setup", "install", "msi", "wizard", "update", "uninst")
_MENU_ROLES: Final = frozenset({"menu", "menubar", "menuitem", "tab", "tabitem"})
_INVOKE_ROLES: Final = frozenset({"button", "splitbutton", "menuitem"})
_LIST_ROLES: Final = frozenset({"listitem", "treeitem", "dataitem"})
_SPREADSHEETS: Final = frozenset({"excel", "scalc", "et", "wps", "numbers", "gnumeric"})

_EDIT_ROLES: Final = frozenset({"edit", "document", "combobox", "textbox", "searchbox"})
_TOGGLE_ROLES: Final = frozenset({"checkbox", "switch", "toggle", "togglebutton", "radiobutton"})
_ITEM_ROLES: Final = frozenset({"menuitem", "treeitem", "listitem", "dataitem"})
_FILE_ITEM_ROLES: Final = frozenset({"listitem", "treeitem", "dataitem"})
_DOUBLE_ROLES: Final = frozenset({"listitem", "treeitem", "dataitem", "tab", "text", "image"})
_VALUE_ROLES: Final = frozenset({"combobox", "radiobutton", "slider", "spinner", "scrollbar"})
_SETTINGS_EXE: Final = frozenset({"systemsettings"})
_FILE_MANAGERS: Final = frozenset(
    {"explorer", "totalcmd", "totalcmd64", "doublecmd", "freecommander", "explorer++", "files"}
)
_SEARCH_IDS: Final = frozenset({"searcheditbox"})
_SEARCH_CLASSES: Final = frozenset({"cabinetwclass", "explorerwclass", "#32770"})
_FILE_NAME_IDS: Final = frozenset({"1148", "filenamecontrolhost"})
_FILE_DIALOG: Final = "#32770"

_R = RiskClass
_SELECTION_ACTIONS: Final = frozenset({"select", "focus", "expand", "collapse"})


def _unnamed(name: str) -> bool:
    """No readable name: fewer than two letters (icons, glyphs, digits only)."""
    return sum(ch.isalpha() for ch in name) < 2


def _too_long(*texts: str) -> bool:
    return any(len(t) > _MAX_TEXT for t in texts)


def _mixed_script(text: str) -> bool:
    """A word with both Latin and Cyrillic letters: a disguise, so it is never harmless."""
    return any(_LATIN.search(w) and _CYRILLIC.search(w) for w in _TOKEN.findall(text))


def _prepared(text: str) -> str:
    """The label without mnemonic ampersands and the shortcut after a tab: "Уда&лить\\tDel"."""
    return text.split("\t", 1)[0].replace("&", "")


def _risky(text: str) -> bool:
    return _mixed_script(text) or _BASE_WORDS(text) or _BASE_WORDS(_prepared(text))


def _short_word(text: str, matcher: Callable[[str], bool], drop: tuple[str, ...] = ()) -> bool:
    """The label is just that word (at most seven characters): "Cancel" but not "Cancel order"."""
    clean = _prepared(text).strip(" .…!")
    for word in drop:
        clean = re.sub(word, "", clean, flags=re.IGNORECASE)
    return 0 < len(clean.strip()) <= 7 and matcher(clean) and not _mixed_script(clean)


def _is_secret(el: UiElement) -> bool:
    return is_secret(el) or policy_label(el)  # a button called "Password" is risky, not a field


def _is_edit(el: UiElement) -> bool:
    return el.role.lower() in _EDIT_ROLES


def _is_settings(win: AppWindow) -> bool:
    return _stem(win.exe) in _SETTINGS_EXE or _stem(win.exe) == "applicationframehost"


def _file_surface(win: AppWindow) -> bool:
    """A file manager or any open/save dialog: opening things starts programs."""
    return _stem(win.exe) in _FILE_MANAGERS or win.class_name == _FILE_DIALOG


def _search_box(el: UiElement, win: AppWindow) -> bool:
    """Positively the search box of Explorer or a dialog: by automation id or role and window
    class, never by a name that also fits the address bar."""
    if win.class_name.strip().lower() not in _SEARCH_CLASSES:
        return False
    return el.automation_id.strip().lower() in _SEARCH_IDS or el.role.lower() == "searchbox"


def _file_name_field(el: UiElement, win: AppWindow) -> bool:
    return win.class_name == _FILE_DIALOG and el.automation_id.strip().lower() in _FILE_NAME_IDS


_BUTTON_NOISE: Final = ("button", "btn", "id")


def _is_bare_cancel(el: UiElement) -> bool:
    """A Cancel/Отмена button: its name is the whole word, so only the dialog title counts."""
    if el.role.lower() not in ("button", "splitbutton") or not _short_word(el.name, _PLAIN_CANCEL):
        return False
    ident = el.automation_id
    return not ident or ident.isdigit() or _short_word(ident, _PLAIN_CANCEL, _BUTTON_NOISE)


def _closes_window(el: UiElement) -> bool:
    """A bare Close/Закрыть (the title bar button closes the window and may lose work)."""
    return any(_short_word(t, _CLOSE_WORDS, _BUTTON_NOISE) for t in (el.name, el.automation_id))


def _label_risky(el: UiElement) -> bool:
    """A risky word in the name, automation id, parent title or (for non-text roles) value."""
    if _closes_window(el):
        return True
    role = el.role.lower()
    if _short_word(el.name, _FORMAT_WORD) and role not in _MENU_ROLES:
        return True  # Format as a menu or tab is ordinary; as a button it may format something
    if role in _INVOKE_ROLES and _INVOKE_WORDS(_prepared(el.name)):
        return True
    if _is_bare_cancel(el):
        parent = el.parent_name
        return _unnamed(parent) or _too_long(parent) or _risky(parent)
    texts = [el.name, el.automation_id, el.parent_name]
    if not _is_edit(el):
        texts.append(el.value)
    return _too_long(*texts) or any(_risky(t) for t in texts if t)


def _confirm_unsafe(el: UiElement, win: AppWindow) -> bool:
    """OK/Yes/Next: safe only inside a dialog whose title is known and has no risky word."""
    if not _CONFIRM_WORDS(el.name):
        return False
    context = el.parent_name.strip()
    if _unnamed(context) or _too_long(context, win.title):
        return True
    return _risky(context) or _risky(win.title)


def _nav_button(el: UiElement, win: AppWindow) -> bool:
    """Forward, Next, Previous, Back as a button outside dialogs and installers: navigation."""
    stem = _stem(win.exe)
    return (
        el.role.lower() in ("button", "splitbutton")
        and win.class_name != _FILE_DIALOG
        and not any(part in stem for part in _INSTALLER_PARTS)
        and sum(ch.isalpha() for ch in el.name) <= 10
        and _NAV_WORDS(el.name)
        and not _mixed_script(el.name)
        and not any(_risky(t) for t in (el.parent_name, el.automation_id) if t)
    )


def _selection_only(el: UiElement) -> bool:
    return el.role.lower() in _LIST_ROLES and not el.password


def _step_risk(el: UiElement, win: AppWindow) -> RiskClass:
    """Risk of acting on a plain element, whatever the action."""
    if _is_secret(el):
        return _R.FORBIDDEN if (_is_edit(el) or el.password) else _R.DANGEROUS
    role = el.role.lower()
    if role in ("link", "hyperlink"):
        return _R.DANGEROUS  # opens an unchecked address in the default browser
    if _unnamed(el.name) or _too_long(el.name, el.value, el.parent_name):
        return _R.DANGEROUS
    if _nav_button(el, win):
        return _R.MODIFY
    if _label_risky(el) or _confirm_unsafe(el, win):
        return _R.DANGEROUS
    if _file_surface(win) and role in _INVOKE_ROLES and _FILE_VERBS(_prepared(el.name)):
        return _R.DANGEROUS  # paste, cut, move, rename change files, like the keys do
    if _is_settings(win) and el.role.lower() in _TOGGLE_ROLES:
        return _R.DANGEROUS
    return _R.MODIFY


def _text_target_risk(el: UiElement, win: AppWindow) -> RiskClass:
    """Risk of putting text into this element (set_text, typing, paste)."""
    risk = _step_risk(el, win)
    if risk is not _R.MODIFY:
        return risk
    if (
        not _is_edit(el)
        or is_editor_with_terminal(win)
        or _TERMINAL_WORDS(el.name)
        or _TERMINAL_WORDS(el.automation_id)
        or (_file_surface(win) and not (_search_box(el, win) or _file_name_field(el, win)))
    ):
        return _R.DANGEROUS  # an address bar, a path box, a terminal, or an unknown field
    return _R.MODIFY


def is_calculator_clear_click(element: UiElement, action: ElementAction, win: AppWindow) -> bool:
    """Recognize only the packaged Windows Calculator's two clear buttons.

    This predicate does not grant permission: callers must also hold the current request's
    click-only approval. Window and context safety checks remain mandatory.
    """
    image = win.image.replace("/", "\\")
    drive = os.environ.get("SYSTEMDRIVE", "C:").lower()
    pattern = (
        re.escape(drive + "\\Program Files\\WindowsApps\\")
        + r"Microsoft\.WindowsCalculator_[0-9]+(?:\.[0-9]+){3}_(?:x64|x86|arm64|neutral)"
        + r"__8wekyb3d8bbwe\\CalculatorApp\.exe"
    )
    labels = {
        "clearentrybutton": {"очистить запись", "clear entry"},
        "clearbutton": {"очистить", "clear"},
    }
    return (
        _refusal(win) is None
        and win.exe.lower() == "calculatorapp.exe"
        and re.fullmatch(pattern, image, re.IGNORECASE) is not None
        and action == "invoke"
        and element.role.lower() == "button"
        and element.enabled
        and not element.offscreen
        and not element.password
        and "invoke" in element.actions
        and element.name.strip().lower() in labels.get(element.automation_id.lower(), set())
        and not _is_secret(element)
        and not _too_long(element.parent_name, element.value, win.title)
        and not any(_risky(t) for t in (element.parent_name, element.value, win.title) if t)
    )


def is_paint_tool_toggle(element: UiElement, action: ElementAction, win: AppWindow) -> bool:
    """Recognize only Paint's explicitly named drawing tool buttons under limited permission."""
    image = win.image.replace("/", "\\").lower()
    system_root = os.environ.get("SYSTEMROOT", r"C:\Windows").lower().rstrip("\\")
    drive = os.environ.get("SYSTEMDRIVE", "C:").lower()
    package = (
        re.escape(drive + "\\program files\\windowsapps\\")
        + r"microsoft\.paint_[0-9]+(?:\.[0-9]+){3}_(?:x64|x86|arm64|neutral)"
        + r"__8wekyb3d8bbwe\\paintapp\\mspaint\.exe"
    )
    return (
        action == "toggle"
        and win.exe.lower() == "mspaint.exe"
        and (
            image == system_root + r"\system32\mspaint.exe"
            or re.fullmatch(package, image) is not None
        )
        and _refusal(win) is None
        and win.class_name != _FILE_DIALOG
        and element.role.lower() == "button"
        and element.checked is False
        and element.name.strip().casefold()
        in {
            "erasertool": {"eraser", "\u043b\u0430\u0441\u0442\u0438\u043a"},
            "penciltool": {"pencil", "\u043a\u0430\u0440\u0430\u043d\u0434\u0430\u0448"},
        }.get(element.automation_id.casefold(), set())
        and element.enabled
        and not element.offscreen
        and not element.password
        and "toggle" in element.actions
        and not _is_secret(element)
        and not _too_long(element.name, element.value, element.parent_name, win.title)
        and not any(_risky(t) for t in (element.parent_name, element.value, win.title) if t)
    )


def classify_element(element: UiElement, action: ElementAction, win: AppWindow) -> RiskClass:
    """Risk of acting on one element through UI Automation."""
    if _refusal(win) is not None:
        return _R.FORBIDDEN
    if action in _SELECTION_ACTIONS and _selection_only(element):
        return _R.MODIFY  # selecting or focusing an item does nothing; its name is not judged
    risk = _step_risk(element, win)
    if risk is not _R.MODIFY:
        return risk
    role = element.role.lower()
    if action == "toggle" and _is_settings(win):
        return _R.DANGEROUS
    if action == "set_text":
        return _text_target_risk(element, win)
    if action == "invoke" and role in ("listitem", "dataitem") and _file_surface(win):
        return _R.DANGEROUS  # invoking a file opens or runs it
    return _R.MODIFY


def classify_point(
    element_at_point: UiElement | None, click_kind: ClickKind, win: AppWindow
) -> RiskClass:
    """Risk of a click or hover at a screen point, given the element found under it."""
    if _refusal(win) is not None:
        return _R.FORBIDDEN
    if element_at_point is None:
        return _R.DANGEROUS
    if click_kind != "double" and _selection_only(element_at_point):
        return _R.MODIFY  # a click or hover on a list item only selects it
    risk = _step_risk(element_at_point, win)
    if risk is not _R.MODIFY:
        return risk
    role = element_at_point.role.lower()
    if click_kind == "double" and (
        role not in _DOUBLE_ROLES or (_file_surface(win) and role in ("listitem", "dataitem"))
    ):
        return _R.DANGEROUS
    return _R.MODIFY


_NAV_CHORDS: Final = frozenset(
    {
        "tab", "shift+tab", "escape", "up", "down", "left", "right", "home", "end", "pageup",
        "pagedown", "backspace", "ctrl+z", "ctrl+y", "f3", "f5", "ctrl+a", "ctrl+c", "ctrl+f",
        "ctrl+l", "ctrl+home", "ctrl+end",
        "ctrl+left", "ctrl+right", "alt+left", "alt+right", "alt+up", "shift+left",
        "shift+right", "shift+up", "shift+down", "shift+home", "shift+end", "ctrl+shift+left",
        "ctrl+shift+right",
    }
)  # fmt: skip
_ARROWS: Final = frozenset({"up", "down", "left", "right", "home", "end", "pageup", "pagedown"})
# These change or move files in a file manager (undo, redo, up a folder, cut, rename, delete)
_FILE_CHANGERS: Final = frozenset({"ctrl+z", "ctrl+y", "backspace", "ctrl+x", "f2", "delete"})
_EDITING_CHORDS: Final = frozenset({"ctrl+z", "ctrl+y", "backspace"})
_LEAVE_FIELD: Final = frozenset({"tab", "shift+tab", "escape"})
_TYPING_CHORDS: Final = frozenset({"ctrl+v", "space", "ctrl+x", "f2"})


def _focus_ok(focused: UiElement | None, win: AppWindow) -> RiskClass:
    """MODIFY when something named and harmless has the focus; FORBIDDEN for a password."""
    if focused is None:
        return _R.DANGEROUS
    return _step_risk(focused, win)


def classify_key(chord: str, focused: UiElement | None, win: AppWindow) -> RiskClass:
    """Risk of one key chord (lower-case, e.g. "enter", "ctrl+a") sent to the focused element."""
    key = chord.strip().lower()
    if _refusal(win) is not None:
        return _R.FORBIDDEN
    if not key:
        return _R.DANGEROUS
    if len(key) == 1:
        return classify_type(key, focused, win)
    if focused is not None and _is_secret(focused) and key not in _LEAVE_FIELD:
        return _R.FORBIDDEN
    if _file_surface(win) and key in _FILE_CHANGERS:
        safe_field = focused is not None and (
            _search_box(focused, win) or _file_name_field(focused, win)
        )
        if not (safe_field and key in _EDITING_CHORDS | {"ctrl+x"}):
            return _R.DANGEROUS
    if key in _ARROWS and focused is not None and focused.role.lower() in _VALUE_ROLES:
        return _R.DANGEROUS  # an arrow changes the value of a combo box, slider or radio group
    if key in _NAV_CHORDS:
        return _R.MODIFY
    if key == "enter":
        return _enter_risk(focused, win)
    if key in _TYPING_CHORDS:
        return _typing_chord_risk(key, focused, win)
    return _R.DANGEROUS


def _typing_chord_risk(key: str, focused: UiElement | None, win: AppWindow) -> RiskClass:
    if focused is None:
        return _R.DANGEROUS
    if key == "space" and not _is_edit(focused):
        # space presses the focused button or toggles the focused item; a tab is only selected
        risk = _step_risk(focused, win)
        return (
            _R.MODIFY
            if risk is _R.MODIFY and focused.role.lower() == "tab"
            else (_R.DANGEROUS if risk is _R.MODIFY else risk)
        )
    return _text_target_risk(focused, win)


def _enter_risk(focused: UiElement | None, win: AppWindow) -> RiskClass:
    risk = _focus_ok(focused, win)
    if risk is not _R.MODIFY or focused is None:
        return risk
    role = focused.role.lower()
    if is_editor_with_terminal(win) or _TERMINAL_WORDS(focused.name):
        return _R.DANGEROUS
    if _file_surface(win):
        # Enter opens or runs the item, and goes to the typed path: only the search box is safe
        return (
            _R.MODIFY if _search_box(focused, win) or role in ("tab", "menuitem") else _R.DANGEROUS
        )
    return _R.MODIFY if role in _ITEM_ROLES or role == "tab" else _R.DANGEROUS


def _control_char(ch: str) -> bool:
    return (
        unicodedata.category(ch) in ("Cc", "Zl", "Zp")
        or "\u202a" <= ch <= "\u202e"
        or ("\u2066" <= ch <= "\u2069")
    )


def classify_type(text: str, focused: UiElement | None, win: AppWindow) -> RiskClass:
    """Risk of typing text into the focused element."""
    if _refusal(win) is not None:
        return _R.FORBIDDEN
    if focused is None:
        return _R.DANGEROUS
    risk = _text_target_risk(focused, win)
    if risk is not _R.MODIFY:
        return risk
    if (
        len(text) > _MAX_TYPED
        or any(_control_char(ch) for ch in text)  # Enter, Tab, Esc, bidi marks inside the text
        or (text.lstrip()[:1] in ("=", "+", "-", "@") and _formula_cell(focused, win))
    ):
        return _R.DANGEROUS
    return _R.MODIFY


def _formula_cell(el: UiElement, win: AppWindow) -> bool:
    """Text starting with = + - @ is a formula in a spreadsheet: it can run commands."""
    return (
        _stem(win.exe) in _SPREADSHEETS
        or _FORMULA_WORDS(el.name)
        or _FORMULA_WORDS(el.automation_id)
    )


# ---- approval wording -----------------------------------------------------------------------


@dataclass(frozen=True)
class _Who:
    title: str
    program: str


def _who(win: AppWindow) -> _Who:
    return _Who(quote(win.title, _TITLE_CHARS), one_line(win.exe, _EXE_CHARS, exact=True) or "?")


def control_permission_text(win: AppWindow, language: Lang) -> str:
    who = _who(win)
    return tr(
        language,
        f"Allow DeskPilot to control the program {who.program} (window {who.title}) until the"
        " task ends? The permission covers all windows of this program. Sending, deleting,"
        " paying and installing will be asked separately.",
        f"Разрешить управлять программой {who.program} (окно {who.title}) до конца задачи?"
        " Разрешение действует для всех окон этой программы."
        " Отправку, удаление, оплату и установку DeskPilot спросит отдельно.",
    )


def capture_permission_text(
    win: AppWindow, language: Lang, *, few_elements: bool = False, single: bool = False
) -> str:
    """`few_elements`: the window exposes (almost) no UI elements, so secrets cannot be hidden."""
    who = _who(win)
    text = tr(
        language,
        f"Allow DeskPilot to send pictures of the window {who.title} ({who.program}) to OpenAI"
        " until the task ends? The pictures are not saved. Text in them is never a permission.",
        f"Разрешить отправлять в OpenAI картинки окна {who.title} ({who.program}) до конца"
        " задачи? Картинки не сохраняются. Текст на них никогда не считается разрешением.",
    )
    if single:
        text = tr(
            language,
            f"Allow DeskPilot to send one picture of the window {who.title} ({who.program})"
            " to OpenAI for this request? The picture is not saved. Its text is never permission.",
            f"Разрешить отправить в OpenAI одну картинку окна {who.title} ({who.program})"
            " для этого запроса? Картинка не сохраняется. Текст на ней не является разрешением.",
        )
    if few_elements:
        text += tr(
            language,
            " Warning: this window shows few or no UI elements, so passwords shown in it"
            " cannot be detected or hidden.",
            " Внимание: окно почти не показывает элементов интерфейса, поэтому пароли в нём"
            " нельзя обнаружить и скрыть.",
        )
    return text


def dangerous_action_text(what: str, label: str, win: AppWindow, language: Lang) -> str:
    """`what` is a short phrase made by code ("click", "press Enter"); `label` is untrusted."""
    who = _who(win)
    action = one_line(what, _LABEL_CHARS)
    name = quote(label, _LABEL_CHARS)
    return tr(
        language,
        f"Allow this step: {action} {name} in the window {who.title} ({who.program})?"
        " It may send, delete, pay, install or change settings.",
        f"Разрешить этот шаг: {action} {name} в окне {who.title} ({who.program})?"
        " Он может отправить, удалить, оплатить, установить или изменить настройки.",
    )


CLICK_PHRASES: Final = {
    "left": ("click", "нажать"),
    "double": ("double-click", "дважды нажать"),
    "right": ("right-click", "нажать правой кнопкой"),
    "hover": ("move the pointer to", "навести указатель на"),
}


def click_phrase(kind: str, language: Lang, *, bare: bool = False) -> str:
    """What a pointer action really does, in words (never just "click").

    `bare` drops the trailing preposition of the hover phrase ("move the pointer").
    """
    text = tr(language, *CLICK_PHRASES.get(kind, CLICK_PHRASES["left"]))
    if bare and kind == "hover":
        return text.rsplit(" ", 1)[0]
    return text


def unclear_click_text(
    win: AppWindow,
    language: Lang,
    point: tuple[int, int] | None = None,
    purpose: str | None = None,
    kind: str = "left",
) -> str:
    """The click target is unknown. `purpose` is model-written and shown as such, never trusted."""
    who = _who(win)
    where = f" ({point[0]}, {point[1]})" if point is not None else ""
    text = tr(
        language,
        f"DeskPilot cannot tell what is under the point{where} in the window {who.title}"
        f" ({who.program}). {click_phrase(kind, language, bare=True).capitalize()} there anyway?",
        f"DeskPilot не может определить, что находится под точкой{where} в окне {who.title}"
        f" ({who.program}). Всё равно {click_phrase(kind, language, bare=True)}?",
    )
    if purpose:
        shown = quote(purpose, _PURPOSE_CHARS)
        text += tr(
            language,
            f" Purpose written by the model, not checked: {shown}",
            f" Цель, написанная моделью, не проверена: {shown}",
        )
    return text
