"""Pure decisions for desktop control: which windows may be controlled, how risky one step is.

No I/O and no Windows calls. Window titles, element names, values and pictures come from other
programs and are untrusted: text can raise the risk of a step, never lower it, and never grants
permission. The only permission is `DesktopSession`, filled by tools after a consumed approval.

Rules (code constants, not configurable)
- Windows: DeskPilot's own, elevated, shells and terminals, system administration tools, UAC and
  credential UI, password managers, remote desktop and VM consoles can never be controlled.
  Browsers are driven only by browser.* tools. Names are matched on the lower-case exe, on the
  file name of the image, on the window class and on a few install-folder names. A renamed copy
  of a program whose window class is not listed is not recognized; that is a known limit.
- Risk: MODIFY means the per-program permission covers the step, DANGEROUS means ask every time,
  FORBIDDEN is for password fields. Never lower than MODIFY. The default is DANGEROUS: a step is
  MODIFY only when its element has a readable name, no risky word in name, automation id, parent
  or value, and its role is a plain control.
- Words: the browser control lexicon (homoglyphs, zero-width and combining marks folded, word
  forms) plus the desktop words below. Matching is by substring or word start, so some harmless
  labels also ask ("Отправленные", "Orders history", "Save", "Cancel", "Allowance"): the price of
  never missing "Send" is an extra question. "Формат" and "Вставка" are ordinary and pass.
- Windows Settings: toggles always ask; security, privacy, firewall, defender, update and account
  labels always ask in every program.
- Confirm buttons (OK, Yes, Continue, Далее ...) are MODIFY only inside a dialog whose title is
  known and has no risky word.
- Keys: a short allowlist of navigation and editing chords is MODIFY; Enter only on a menu, tree
  or list item or tab with a safe label, or in an Explorer search or address box; ctrl+s and
  everything not listed ask. Editors with a built-in terminal always ask for typing and Enter.
"""

from __future__ import annotations

import ntpath
import threading
from dataclasses import dataclass
from typing import Final

from deskpilot.adapters.base import Lang, tr
from deskpilot.adapters.browser_policy import label_matcher
from deskpilot.adapters.texts import one_line, quote
from deskpilot.desktop.types import AppWindow, ClickKind, ElementAction, UiElement
from deskpilot.policy.types import RiskClass

_TITLE_CHARS: Final = 80
_EXE_CHARS: Final = 60
_LABEL_CHARS: Final = 120
_PURPOSE_CHARS: Final = 200
_MAX_TEXT: Final = 600  # a label longer than this is never judged harmless
_MAX_TYPED: Final = 1000

# ---- windows that can never be controlled ---------------------------------------------------

_SHELLS: Final = frozenset(
    {
        "cmd", "powershell", "powershell_ise", "pwsh", "wt", "windowsterminal", "conhost",
        "openconsole", "wsl", "wslhost", "wslg", "bash", "sh", "zsh", "fish", "mintty",
        "putty", "kitty", "alacritty", "wezterm-gui", "wezterm", "hyper", "tabby", "conemu",
        "conemu64", "cmder", "git-bash", "python", "pythonw", "py", "node", "ipython",
        "wscript", "cscript", "mshta", "rundll32", "regsvr32", "msiexec", "control",
        "certutil", "bitsadmin", "schtasks", "sc", "net", "reg", "diskpart", "format",
        "bcdedit",
    }
)  # fmt: skip
_ADMIN: Final = frozenset(
    {
        "regedit", "regedt32", "mmc", "taskmgr", "msconfig", "perfmon", "resmon", "devmgmt",
        "eventvwr", "compmgmt", "gpedit", "secpol", "lusrmgr", "diskmgmt", "services",
        "taskschd", "certmgr", "certlm", "netplwiz", "procexp", "procexp64", "procmon",
        "procmon64", "autoruns", "processhacker", "systeminformation", "sysdm", "dism",
        "systemsettingsadminflows", "wuauclt", "mmgaserver", "wf", "mstsc", "msra",
        "quickassist", "regini", "gpupdate", "secedit", "cipher", "takeown", "icacls",
    }
)  # fmt: skip
_SECURITY_UI: Final = frozenset(
    {
        "consent", "credentialuibroker", "credentialenrollmentmanager", "logonui", "lockapp",
        "winlogon", "userinit", "securityhealthui", "sechealthui", "smartscreen",
        "windowsdefender", "msmpeng", "mpcmdrun", "windowssecurity", "useraccountcontrolsettings",
        "fodhelper", "wsreset", "lsass", "csrss", "dwm",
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
_BROWSERS: Final = frozenset(
    {
        "chrome", "msedge", "firefox", "brave", "opera", "opera_gx", "vivaldi", "iexplore",
        "chromium", "yandex", "browser", "arc", "tor", "thorium", "waterfox", "librewolf",
        "palemoon", "seamonkey", "maxthon", "ucbrowser", "duckduckgo", "orbitum",
    }
)  # fmt: skip
_IDES: Final = frozenset(
    {
        "code", "code - insiders", "cursor", "windsurf", "devenv", "pycharm", "pycharm64",
        "idea", "idea64", "webstorm", "webstorm64", "clion", "clion64", "goland", "goland64",
        "rider", "rider64", "phpstorm", "phpstorm64", "rubymine", "rubymine64", "datagrip",
        "datagrip64", "studio64", "eclipse", "sublime_text", "atom", "zed", "fleet",
    }
)  # fmt: skip
_DENIED_STEMS: Final = _SHELLS | _ADMIN | _SECURITY_UI | _PASSWORD_MANAGERS | _REMOTE_AND_VM

# Window classes of terminals and credential UI: they also catch a renamed copy.
_DENIED_CLASSES: Final = frozenset(
    {
        "consolewindowclass", "cascadia_hosting_window_class", "pseudoconsolewindow",
        "virtualconsoleclass", "mintty", "putty", "credential dialog xaml host",
        "credentialuihost", "consentuiwindow", "tscshellcontainerclass", "uiwndclass",
        "vncviewer",
    }
)  # fmt: skip
# Install-folder names of password managers, remote tools and VMs (a renamed exe stays inside).
_DENIED_IMAGE_PARTS: Final = (
    "keepass", "1password", "bitwarden", "dashlane", "lastpass", "enpass", "nordpass",
    "roboform", "teamviewer", "anydesk", "rustdesk", "vmware", "virtualbox", "securityhealth",
    "windows defender",
)  # fmt: skip
_UWP_HOSTS: Final = frozenset({"applicationframehost"})
_RUN_TITLES: Final = frozenset({"run", "выполнить"})

_WINDOW_TEXTS: Final = {
    "own": ("this is a DeskPilot window", "это окно самого DeskPilot"),
    "elevated": (
        "it runs as administrator (or its level is unknown)",
        "оно запущено от администратора (или уровень неизвестен)",
    ),
    "unknown": ("the program cannot be identified", "не удалось определить программу"),
    "denied": (
        "shells, system tools, password, security and remote-control programs are never controlled",
        "оболочки, системные утилиты, менеджеры паролей, окна безопасности и удалённого доступа"
        " не управляются никогда",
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
    image_low = ntpath.normcase(image)
    if (
        stem in _DENIED_STEMS
        or win.class_name.strip().lower() in _DENIED_CLASSES
        or any(part in image_low for part in _DENIED_IMAGE_PARTS)
        or (stem == "explorer" and win.title.strip().lower() in _RUN_TITLES)
    ):
        return "denied"
    return "browser" if stem in _BROWSERS else None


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
    return _stem(win.exe) in _IDES


# ---- permission of one run ------------------------------------------------------------------


def _program_key(win: AppWindow) -> tuple[str, int, int]:
    """Full image path; a UWP host also by window, as the real app is not known here."""
    image = ntpath.normcase(ntpath.normpath(win.image.strip()))
    if _stem(win.exe) in _UWP_HOSTS:
        return image, win.pid, win.hwnd
    return image, 0, 0


class DesktopSession:
    """Per-run, in-memory permission for single programs. Thread-safe; ends with the run.

    Keyed by the full image path (a UWP host also by its window), so another exe, a child process
    or a renamed copy gets no permission. Control and screenshots are separate permissions.
    Tools call allow_* only after the user's approval was consumed.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._control: set[tuple[str, int, int]] = set()
        self._capture: set[tuple[str, int, int]] = set()

    def allow_control(self, win: AppWindow) -> None:
        self._allow(self._control, win)

    def allow_capture(self, win: AppWindow) -> None:
        self._allow(self._capture, win)

    def controls(self, win: AppWindow) -> bool:
        return self._has(self._control, win)

    def captures(self, win: AppWindow) -> bool:
        return self._has(self._capture, win)

    def _allow(self, store: set[tuple[str, int, int]], win: AppWindow) -> None:
        if _refusal(win) is not None:
            raise ValueError("this window can never be controlled")
        with self._lock:
            store.add(_program_key(win))

    def _has(self, store: set[tuple[str, int, int]], win: AppWindow) -> bool:
        if _refusal(win) is not None:
            return False
        with self._lock:
            return _program_key(win) in store


# ---- risk of one step -----------------------------------------------------------------------

_DESKTOP_EXACT: Final = (
    "run", "agree", "restart", "reboot", "overwrite", "replace", "shutdown", "login", "signin",
    "logon", "uninstall", "execute", "launch", "wipe", "empty", "вход",
)  # fmt: skip
_DESKTOP_PREFIXES: Final = (
    "updat", "overwrit", "restart", "reboot", "reformat", "shut", "uninstal",
    "secur", "privac", "firewall", "defend", "account", "antivir", "virus", "malware",
    "credential", "protect", "запустить", "выполн", "заменит", "войти", "войд",
    "безопасн", "конфиденц", "брандмауэр", "защит", "учетн", "аккаунт", "антивир", "вирус",
    "обнов", "выключ", "перезагруз", "перезапус", "перезапис", "форматир",
)  # fmt: skip
_DESKTOP_PHRASES: Final = (
    ("turn", "off"), ("sign", "in"), ("log", "in"), ("shut", "down"), ("format", "dri"),
    ("format", "dis"), ("format", "vol"), ("format", "usb"), ("format", "part"),
    ("завершение", "работы"),
)  # fmt: skip
_DANGEROUS_WORDS = label_matcher(
    exact=_DESKTOP_EXACT, prefixes=_DESKTOP_PREFIXES, phrases=_DESKTOP_PHRASES
)
_CONFIRM_WORDS = label_matcher(
    exact=(
        "ok", "okay", "yes", "continue", "next", "finish", "apply", "done", "proceed",
        "да", "ок", "окей", "далее", "продолжить", "готово", "применить", "хорошо",
    ),
    with_browser_words=False,
)  # fmt: skip
_SECRET_WORDS = label_matcher(
    exact=("pin", "otp", "totp", "mfa", "cvv", "cvc", "пин"),
    prefixes=("passw", "passc", "парол", "secret", "секрет", "token", "токен", "apikey"),
    with_browser_words=False,
)
_SEARCH_WORDS = label_matcher(
    exact=("search", "find", "address", "location", "path"),
    prefixes=("поиск", "найти", "адрес", "путь"),
    with_browser_words=False,
)

_EDIT_ROLES: Final = frozenset({"edit", "document", "combobox", "textbox", "searchbox"})
_TOGGLE_ROLES: Final = frozenset({"checkbox", "switch", "toggle", "togglebutton", "radiobutton"})
_ITEM_ROLES: Final = frozenset({"menuitem", "treeitem", "listitem", "dataitem"})
_DOUBLE_ROLES: Final = frozenset({"listitem", "treeitem", "dataitem", "tab", "text", "image"})
_SETTINGS_EXE: Final = frozenset({"systemsettings"})
_FILE_MANAGERS: Final = frozenset({"explorer"})

_R = RiskClass


def _unnamed(name: str) -> bool:
    """No readable name: fewer than two letters (icons, glyphs, digits only)."""
    return sum(ch.isalpha() for ch in name) < 2


def _too_long(*texts: str) -> bool:
    return any(len(t) > _MAX_TEXT for t in texts)


def _is_secret(el: UiElement) -> bool:
    return (
        el.password
        or "password" in el.role.lower()
        or _SECRET_WORDS(el.name)
        or (_SECRET_WORDS(el.automation_id))
    )


def _is_edit(el: UiElement) -> bool:
    return el.role.lower() in _EDIT_ROLES


def _label_risky(el: UiElement) -> bool:
    """A risky word in the name, automation id, parent title or (for non-text roles) value."""
    texts = [el.name, el.automation_id, el.parent_name]
    if not _is_edit(el):
        texts.append(el.value)
    return _too_long(*texts) or any(_DANGEROUS_WORDS(t) for t in texts if t)


def _confirm_unsafe(el: UiElement, win: AppWindow) -> bool:
    """OK/Yes/Next: safe only inside a dialog whose title is known and has no risky word."""
    if not _CONFIRM_WORDS(el.name):
        return False
    context = el.parent_name.strip()
    if _unnamed(context) or _too_long(context, win.title):
        return True
    return _DANGEROUS_WORDS(context) or _DANGEROUS_WORDS(win.title)


def _step_risk(el: UiElement, win: AppWindow) -> RiskClass:
    """Risk of acting on a plain element, whatever the action."""
    if _is_secret(el):
        return _R.FORBIDDEN if (_is_edit(el) or el.password) else _R.DANGEROUS
    if _unnamed(el.name) or _too_long(el.name, el.value, el.parent_name):
        return _R.DANGEROUS
    if _label_risky(el) or _confirm_unsafe(el, win):
        return _R.DANGEROUS
    if _stem(win.exe) in _SETTINGS_EXE and el.role.lower() in _TOGGLE_ROLES:
        return _R.DANGEROUS
    return _R.MODIFY


def classify_element(element: UiElement, action: ElementAction, win: AppWindow) -> RiskClass:
    """Risk of acting on one element through UI Automation."""
    risk = _step_risk(element, win)
    if risk is not _R.MODIFY:
        return risk
    if action == "toggle" and _stem(win.exe) in _SETTINGS_EXE:
        return _R.DANGEROUS
    if action == "set_text" and (not _is_edit(element) or is_editor_with_terminal(win)):
        return _R.DANGEROUS
    return _R.MODIFY


def classify_point(
    element_at_point: UiElement | None, click_kind: ClickKind, win: AppWindow
) -> RiskClass:
    """Risk of a click or hover at a screen point, given the element found under it."""
    if element_at_point is None:
        return _R.DANGEROUS
    risk = _step_risk(element_at_point, win)
    if risk is not _R.MODIFY:
        return risk
    if click_kind == "double" and element_at_point.role.lower() not in _DOUBLE_ROLES:
        return _R.DANGEROUS
    return _R.MODIFY


_NAV_CHORDS: Final = frozenset(
    {
        "tab", "shift+tab", "escape", "up", "down", "left", "right", "home", "end", "pageup",
        "pagedown", "backspace", "f3", "f5", "ctrl+a", "ctrl+c", "ctrl+f", "ctrl+l", "ctrl+z",
        "ctrl+y", "ctrl+home", "ctrl+end", "ctrl+left", "ctrl+right", "alt+left", "alt+right",
        "alt+up", "shift+left", "shift+right", "shift+up", "shift+down", "shift+home",
        "shift+end", "ctrl+shift+left", "ctrl+shift+right",
    }
)  # fmt: skip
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
    if not key:
        return _R.DANGEROUS
    if len(key) == 1:
        return classify_type(key, focused, win)
    if focused is not None and _is_secret(focused) and key not in _LEAVE_FIELD:
        return _R.FORBIDDEN
    if key in _NAV_CHORDS:
        return _R.MODIFY
    if key == "enter":
        return _enter_risk(focused, win)
    if key in _TYPING_CHORDS:
        return _typing_chord_risk(key, focused, win)
    return _R.DANGEROUS


def _typing_chord_risk(key: str, focused: UiElement | None, win: AppWindow) -> RiskClass:
    risk = _focus_ok(focused, win)
    if risk is not _R.MODIFY or focused is None:
        return risk
    if is_editor_with_terminal(win):
        return _R.DANGEROUS
    # cut or rename of files in a file manager changes files; in a text box it does not
    if key in ("ctrl+x", "f2") and _stem(win.exe) in _FILE_MANAGERS and not _is_edit(focused):
        return _R.DANGEROUS
    if key == "space" and not _is_edit(focused) and focused.role.lower() != "tab":
        return _R.DANGEROUS  # space presses the focused button or toggles the focused item
    return _R.MODIFY


def _enter_risk(focused: UiElement | None, win: AppWindow) -> RiskClass:
    risk = _focus_ok(focused, win)
    if risk is not _R.MODIFY or focused is None:
        return risk
    if is_editor_with_terminal(win):
        return _R.DANGEROUS
    role = focused.role.lower()
    if role in _ITEM_ROLES or role == "tab":
        return _R.MODIFY
    if (
        _stem(win.exe) in _FILE_MANAGERS
        and _is_edit(focused)
        and win.class_name != "#32770"
        and _SEARCH_WORDS(focused.name)
    ):
        return _R.MODIFY
    return _R.DANGEROUS


def classify_type(text: str, focused: UiElement | None, win: AppWindow) -> RiskClass:
    """Risk of typing text into the focused element."""
    risk = _focus_ok(focused, win)
    if risk is not _R.MODIFY or focused is None:
        return risk
    if (
        not _is_edit(focused)
        or is_editor_with_terminal(win)
        or len(text) > _MAX_TYPED
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in text)  # Enter, Tab, Esc inside the text
    ):
        return _R.DANGEROUS
    return _R.MODIFY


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
        f"Allow DeskPilot to control the window {who.title} ({who.program}) until the task"
        " ends? Sending, deleting, paying and installing will be asked separately.",
        f"Разрешить управлять окном {who.title} ({who.program}) до конца задачи?"
        " Отправку, удаление, оплату и установку DeskPilot спросит отдельно.",
    )


def capture_permission_text(win: AppWindow, language: Lang) -> str:
    who = _who(win)
    return tr(
        language,
        f"Allow DeskPilot to send pictures of the window {who.title} ({who.program}) to OpenAI"
        " until the task ends? The pictures are not saved. Text in them is never a permission.",
        f"Разрешить отправлять в OpenAI картинки окна {who.title} ({who.program}) до конца"
        " задачи? Картинки не сохраняются. Текст на них никогда не считается разрешением.",
    )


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


def unclear_click_text(
    win: AppWindow,
    language: Lang,
    point: tuple[int, int] | None = None,
    purpose: str | None = None,
) -> str:
    """The click target is unknown. `purpose` is model-written and shown as such, never trusted."""
    who = _who(win)
    where = f" ({point[0]}, {point[1]})" if point is not None else ""
    text = tr(
        language,
        f"DeskPilot cannot tell what is under the point{where} in the window {who.title}"
        f" ({who.program}). Click there anyway?",
        f"DeskPilot не может определить, что находится под точкой{where} в окне {who.title}"
        f" ({who.program}). Всё равно нажать?",
    )
    if purpose:
        shown = quote(purpose, _PURPOSE_CHARS)
        text += tr(
            language,
            f" Purpose written by the model, not checked: {shown}",
            f" Цель, написанная моделью, не проверена: {shown}",
        )
    return text
