"""Hard ceilings. Code constants only: never read from settings or the environment.

Path resolution and matching live in the policy layer; this module is data.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

# Upper bounds for run budgets. Settings above these values are clamped.
HARD_MAX: Final[Mapping[str, int]] = MappingProxyType(
    {
        "steps": 100,
        "model_calls": 100,
        "tool_calls": 200,
        "retries_per_operation": 5,
        "file_ops_per_run": 500,
        "browser_tabs": 10,
        "command_timeout_s": 120,
        "run_seconds": 1800,
        "tokens": 500_000,
        "strong_model_calls": 20,
    }
)

# Hard-deny zone templates (ARCHITECTURE section 4). Environment-variable and
# home-relative entries are expanded by the path policy, not here.
HARD_DENY_DIR_TEMPLATES: Final[tuple[str, ...]] = (
    "%WINDIR%",
    "%ProgramFiles%",
    "%ProgramFiles(x86)%",
    "%ProgramData%",
    "%APPDATA%",
    "%LOCALAPPDATA%",
    "~/.ssh",
    "~/.gnupg",
    "%LOCALAPPDATA%/Google/Chrome/User Data",
    "%LOCALAPPDATA%/Microsoft/Edge/User Data",
    "%APPDATA%/Mozilla/Firefox",
    "%LOCALAPPDATA%/Microsoft/Credentials",
    "%APPDATA%/Microsoft/Credentials",
    "%LOCALAPPDATA%/Microsoft/Vault",
    "%APPDATA%/Microsoft/Protect",
    "~/.aws",
    "~/.azure",
    "~/.config/gh",
    "~/.docker",
    "~/.kube",
)

# File name patterns denied everywhere, regardless of directory.
HARD_DENY_FILE_PATTERNS: Final[tuple[str, ...]] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.pfx",
    "*.p12",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    ".git-credentials",
    ".netrc",
    "_netrc",
)

# Drive roots and the DeskPilot settings directory are always denied.
HARD_DENY_DRIVE_ROOTS: Final[bool] = True
HARD_DENY_SETTINGS_DIR: Final[bool] = True
# The DeskPilot install directory is resolved at runtime by the path policy.
HARD_DENY_INSTALL_DIR: Final[bool] = True

# Risk classes whose handling settings can never relax.
ALWAYS_DENIED_RISK_CLASSES: Final[frozenset[str]] = frozenset({"forbidden"})
ALWAYS_APPROVED_RISK_CLASSES: Final[frozenset[str]] = frozenset({"dangerous"})

# Managed browser caps (adapters/browser.py). The text cap matches the adapter output string cap.
BROWSER_TEXT_MAX_CHARS: Final = 4000
BROWSER_EXCERPT_CHARS: Final = 1000
BROWSER_MAX_LINKS: Final = 50
BROWSER_LINK_TEXT_CHARS: Final = 120
BROWSER_MAX_NAVIGATIONS: Final = 30
BROWSER_NAV_TIMEOUT_S: Final = 15
# Persistent profile session (adapters/browser_session.py).
BROWSER_CALL_TIMEOUT_S: Final = 60  # one marshalled call, including a lazy browser start
BROWSER_CLOSE_TIMEOUT_S: Final = 10
BROWSER_HOST_CACHE_TTL_S: Final = 60  # the session is long-lived, so host decisions expire
BROWSER_TAB_TITLE_CHARS: Final = 200
BROWSER_TAB_URL_CHARS: Final = 300
# Interactive tools (adapters/browser_actions.py, browser_dom.py).
BROWSER_MAX_ELEMENTS: Final = 80
BROWSER_MAX_ACTIONS: Final = 60  # click, type, select, fill_form, scroll and download per run
BROWSER_TYPE_MAX_CHARS: Final = 1000  # per field
BROWSER_FORM_MAX_FIELDS: Final = 10
BROWSER_LABEL_CHARS: Final = 120  # element label and value as the model sees them
BROWSER_HREF_CHARS: Final = 150
BROWSER_RESULT_CHARS: Final = 2800  # below what the observation keeps (3000), so nothing is lost
BROWSER_DOM_CHARS: Final = 5001  # one more than the policy inspects: overlong stays overlong
BROWSER_CLICK_TIMEOUT_S: Final = 5
BROWSER_SETTLE_S: Final = 3  # wait for a navigation after a click
BROWSER_DOWNLOAD_TIMEOUT_S: Final = 120

# Web search caps (adapters/search.py).
SEARCH_TIMEOUT_S: Final = 10
SEARCH_MAX_RESPONSE_BYTES: Final = 512 * 1024
SEARCH_QUERY_MAX_CHARS: Final = 300
SEARCH_MAX_RESULTS: Final = 8
SEARCH_SNIPPET_CHARS: Final = 300
SEARCH_MAX_CALLS_PER_RUN: Final = 10

# Reversible device/window tools that run without approval when declared and computed MODIFY.
# Lock, sleep, shutdown/restart and radios OFF are deliberately absent. Not configurable.
REVERSIBLE_SETTING_TOOLS: Final[frozenset[str]] = frozenset(
    {
        "device.volume",
        "device.brightness",
        "device.media",
        "device.power_plan",
        "device.radio_on",
        "device.cancel_shutdown",
        "window.action",
        "window.desktop",
    }
)

# Settings cannot waive approval. Only §35 verified direct launch can exempt app.launch.
# Not configurable.
# "desktop.use" asks for the per-program permission to control one window.
ALWAYS_APPROVE_TOOLS: Final[frozenset[str]] = frozenset(
    {"device.lock", "device.radio_off", "desktop.use", "app.launch", "desktop.drag"}
)

# app.launch (adapters/launcher.py): Start-menu catalog and start-up caps.
LAUNCH_CATALOG_TTL_S: Final = 60  # the catalog is read lazily and cached this long
LAUNCH_CATALOG_TIMEOUT_S: Final = 20
LAUNCH_MAX_ENTRIES: Final = 500
LAUNCH_ERROR_TTL_S: Final = 5  # a failed catalog read is not retried for this long
LAUNCH_VERIFY_S: Final = 10  # longest wait for the window of a started program
LAUNCH_MAX_PER_RUN: Final = 5

# Desktop tools that a per-program permission (desktop/policy.py DesktopSession) may allow when
# they are MODIFY both as declared and as computed. Without that permission they always ask, even
# when settings.approvals.modify is "none" (the gate treats them as a code ceiling). They are
# never grantable, reversible or create-only. DANGEROUS and FORBIDDEN stay as they are.
# Not configurable.
APP_SESSION_TOOLS: Final[frozenset[str]] = frozenset(
    {
        "desktop.act",
        "desktop.set_text",
        "desktop.scroll",
        "desktop.click",
        "desktop.type",
        "desktop.key",
        "desktop.look",
        "desktop.elements",
    }
)

# Standing permissions (policy/grants.py). Only these tools can ever be covered by a user grant;
# all are MODIFY both as declared and as computed, and stay on local files in the allowed roots
# or in the Notepad text flow. Deletion, commands, device/window, browser.* and files.open are
# absent on purpose. Not configurable.
GRANTABLE_TOOLS: Final[frozenset[str]] = frozenset(
    {
        "files.create_file",  # new file, fails if it exists
        "files.create_folder",  # new folder, fails if it exists
        "files.write",  # MODIFY only without overwrite (overwrite=true is computed DANGEROUS)
        "files.append",  # adds to the end of an existing file; never replaces or creates
        "files.copy",  # never overwrites; copies into the scope
        "files.move",  # never overwrites; source and destination both inside the scope
        "files.rename",  # never overwrites; stays in its folder
        "app.type_text",  # Notepad text flow, bound to one app id
        "app.close",  # graceful close of one allowlisted app, bound to its app id
    }
)

# Subset that can only create something new; these keep their grant after untrusted content
# was read. files.write qualifies only while its validated args say overwrite=false.
# files.append is not here: it changes an existing file, so its grant is suspended.
CREATE_ONLY_TOOLS: Final[frozenset[str]] = frozenset(
    {"files.create_file", "files.create_folder", "files.write"}
)

# Grantable tools that act on an application id instead of a folder.
GRANT_APP_TOOLS: Final[frozenset[str]] = frozenset({"app.type_text", "app.close"})

MAX_GRANTS: Final = 50
MAX_GRANTS_FILE_BYTES: Final = 64 * 1024

# Approval text: two paths of the longest legal length (1024) and the words around them.
APPROVAL_SUMMARY_MAX: Final = 2400

# Desktop control caps (adapters/desktop*.py). Per run, not configurable.
DESKTOP_MAX_ACTIONS: Final = 40  # act, set_text, scroll, click, type and key together
DESKTOP_MAX_PICTURES: Final = 25  # desktop.look
DESKTOP_MAX_LISTINGS: Final = 40  # desktop.elements
DESKTOP_MAX_WINDOWS: Final = 25  # windows in one desktop.windows answer
DESKTOP_RESULT_CHARS: Final = 2800  # one element listing or mark list
DESKTOP_FEW_ELEMENTS: Final = 3  # at most this many usable elements opens the picture rung
DESKTOP_SETTLE_S: Final = 1.0  # longest wait for a window to settle after an action
DESKTOP_QUIET_S: Final = 0.7  # mouse and keyboard quiet this long after the person answered
DESKTOP_QUIET_MAX_S: Final = 5.0  # longest wait for that quiet
