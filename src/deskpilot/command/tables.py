"""Static tables of the restricted command layer. Hard lists are code constants, not settings.

Names are casefolded. Parameter names are matched by prefix (PowerShell accepts abbreviations).
`ALIASES` is a snapshot of Windows PowerShell 5.1 `Get-Alias` (tests/tools/dump_aliases.py);
a Windows-only test compares it with the live table.
"""

import re
from dataclasses import dataclass
from types import MappingProxyType

from deskpilot.policy.types import RiskClass

READ, MODIFY, DANGEROUS = RiskClass.READ, RiskClass.MODIFY, RiskClass.DANGEROUS

# --- hard denials ---------------------------------------------------------------------------

FORBIDDEN_NAMES = frozenset(
    {
        # code execution, remoting, jobs, aliases, modules
        "invoke-expression", "iex", "invoke-command", "icm", "invoke-history", "r", "ihy",
        "add-type", "new-object", "invoke-wmimethod", "iwmi", "invoke-cimmethod", "start-job",
        "sajb", "register-scheduledjob", "set-alias", "sal", "new-alias", "nal", "import-module",
        "ipmo", "enter-pssession", "etsn", "new-pssession", "nsn", "enable-psremoting",
        "foreach-object",  # -MemberName calls arbitrary methods
        # interpreters and LOLBins
        "powershell", "powershell_ise", "pwsh", "cmd", "wscript", "cscript", "mshta", "rundll32",
        "regsvr32", "msiexec", "wmic", "bash", "wsl", "forfiles", "installutil", "msbuild",
        "regasm", "odbcconf", "cmstp", "certutil", "bitsadmin", "start-bitstransfer", "runas",
        "psexec", "conhost", "wt", "ssh", "sh",
        # system configuration
        "reg", "regedit", "bcdedit", "bootrec", "set-executionpolicy", "set-mppreference",
        "add-mppreference", "remove-mppreference", "netsh", "schtasks", "at", "sc", "new-service",
        "set-service", "format", "format-volume", "diskpart", "clear-disk", "initialize-disk",
        "manage-bde", "vssadmin", "wbadmin", "takeown", "icacls", "cacls", "net", "net1",
        "shutdown", "restart-computer", "stop-computer", "cmdkey", "vaultcmd", "get-credential",
    }
)  # fmt: skip
FORBIDDEN_NAME_PATTERNS = (
    "*-netfirewall*",
    "*-partition",
    "*-mppreference",
    "*-scheduledtask*",
    "*-scheduledjob",
)

FORBIDDEN_PROVIDERS = (
    "hklm", "hkcu", "hkcr", "hku", "hkcc", "registry", "cert", "wsman", "env", "variable",
    "function", "alias",
)  # fmt: skip
PROVIDER_RE = re.compile(r"(?:^|[\\/])(?:" + "|".join(FORBIDDEN_PROVIDERS) + r"):", re.IGNORECASE)

SCRIPT_SUFFIXES = (
    ".ps1", ".psm1", ".psd1", ".bat", ".cmd", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh",
    ".hta", ".msi", ".msp", ".lnk", ".scr", ".reg", ".cpl", ".com", ".pif",
)  # fmt: skip
WRITE_SUFFIXES = (
    *SCRIPT_SUFFIXES, ".exe", ".dll", ".sys", ".ocx", ".drv", ".jar", ".msix", ".url", ".chm",
    ".settingcontent-ms", ".application", ".psc1", ".ps1xml", ".msc", ".inf", ".sct", ".wsc",
    ".xll", ".pth", ".scf", ".library-ms", ".website", ".theme", ".themepack", ".rdp",
    ".gadget", ".appref-ms", ".diagcab", ".iqy", ".slk", ".docm", ".xlsm", ".pptm",
)  # fmt: skip
WRITE_TARGET_DIRS = frozenset({".git", ".vscode", ".husky", ".githooks"})
ARCHIVE_SUFFIXES = (
    ".whl",
    ".tar.gz",
    ".tgz",
    ".zip",
    ".tar.bz2",
    ".tar.xz",
    ".tbz",
    ".txz",
    ".tar",
    ".egg",
)
# Files that influence what runs later (tool config, startup hooks); never written by READ/MODIFY.
WRITE_TARGET_NAMES = frozenset(
    {".gitconfig", "pip.ini", "pip.conf", ".npmrc", ".pypirc", "sitecustomize.py",
     "usercustomize.py"}
)  # fmt: skip

DOWNLOAD_CMDLETS = frozenset({"invoke-webrequest", "invoke-restmethod"})
DOWNLOAD_SINKS = frozenset({"select-object", "convertfrom-json", "out-string"})  # and format-*
LINK_ITEM_TYPES = frozenset({"symboliclink", "junction", "hardlink"})
ARGLIST_ALLOWED_EXES = frozenset({"notepad", "explorer"})
DASHES = frozenset("‐‑‒–—―−﹘﹣－")

# Forbidden parameters on every cmdlet and unlisted exe (prefix matched: -e, -en, -enc ...).
GLOBAL_FORBIDDEN_PARAMS = frozenset({"credential", "encodedcommand", "executionpolicy", "ec", "ep"})

# --- cmdlets --------------------------------------------------------------------------------

COMMON_SWITCHES = frozenset({"verbose", "debug", "whatif", "confirm", "vb", "db", "wi", "cf"})
COMMON_VALUES = frozenset(
    {
        "erroraction", "warningaction", "informationaction", "errorvariable", "warningvariable",
        "informationvariable", "outvariable", "outbuffer", "pipelinevariable", "ea", "wa", "ia",
        "ev", "wv", "iv", "ov", "ob", "pv",
    }
)  # fmt: skip


@dataclass(frozen=True)
class CmdSpec:
    risk: RiskClass
    path: frozenset[str] = frozenset()  # parameters whose value is a path
    pos: tuple[str, ...] = ()  # positional parameter names in order
    sw: frozenset[str] = frozenset()  # switches
    val: frozenset[str] = frozenset()  # other value parameters
    forbid: frozenset[str] = frozenset()  # forbidden parameters (prefix matched)
    forbid_values: frozenset[str] = frozenset()
    target: bool = False  # path argument is something that gets executed

    @property
    def known(self) -> frozenset[str]:
        return self.path | self.sw | self.val | COMMON_SWITCHES | COMMON_VALUES

    @property
    def switches(self) -> frozenset[str]:
        return self.sw | COMMON_SWITCHES


def _s(
    risk: RiskClass,
    *,
    path: str = "",
    pos: str = "",
    sw: str = "",
    val: str = "",
    forbid: str = "",
    forbid_values: str = "",
    target: bool = False,
) -> CmdSpec:
    return CmdSpec(
        risk,
        frozenset(path.split()),
        tuple(pos.split()),
        frozenset(sw.split()),
        frozenset(val.split()),
        frozenset(forbid.split()),
        frozenset(forbid_values.split()),
        target,
    )


_P = "path literalpath pspath lp"
_FILTERS = "filter include exclude"
_WEB_FORBID = (
    "outfile infile usedefaultcredentials proxycredential proxyusedefaultcredentials "
    "certificate certificatethumbprint skipcertificatecheck proxy"
)

CMDLETS: dict[str, CmdSpec] = {
    # READ
    "get-childitem": _s(
        READ, path=_P, pos="path filter", val=f"{_FILTERS} depth attributes",
        sw="recurse force name file directory hidden readonly system followsymlink",
    ),
    "get-content": _s(
        READ, path=_P, pos="path", sw="raw force asbytestream",
        val=f"{_FILTERS} totalcount tail head first last readcount delimiter encoding",
    ),
    "get-item": _s(READ, path=_P, pos="path", sw="force", val=_FILTERS),
    "test-path": _s(
        READ, path=_P, pos="path", sw="isvalid", val=f"{_FILTERS} pathtype olderthan newerthan"
    ),
    "resolve-path": _s(READ, path=f"{_P} relativebasepath", pos="path", sw="relative"),
    "get-location": _s(READ, sw="stack", val="psprovider psdrive stackname"),
    "select-string": _s(
        READ, path="path literalpath", pos="pattern path",
        sw="simplematch casesensitive list quiet notmatch allmatches noemphasis raw",
        val="pattern include exclude encoding context inputobject",
    ),
    "get-filehash": _s(READ, path=_P, pos="path", val="algorithm inputstream"),
    "get-date": _s(
        READ, pos="date",
        val="date year month day hour minute second millisecond format uformat displayhint",
    ),
    "get-process": _s(
        READ, pos="name", sw="includeusername module fileversioninfo",
        val="name id inputobject", forbid="computername cn",
    ),
    "get-service": _s(
        READ, pos="name", val="name displayname include exclude inputobject",
        forbid="computername cn",
    ),
    "get-psdrive": _s(READ, pos="name", val="name psprovider scope"),
    "get-volume": _s(READ, val="driveletter filesystemlabel"),
    "get-command": _s(
        READ, pos="name", sw="syntax all",
        val="name module commandtype verb noun totalcount",
    ),
    "get-help": _s(
        READ, pos="name", sw="full detailed examples", val="name category component",
        forbid="online showwindow",
    ),
    "measure-object": _s(
        READ, pos="property", val="property inputobject",
        sw="sum average maximum minimum line word character ignorewhitespace",
    ),
    "select-object": _s(
        READ, pos="property", sw="unique",
        val="property first last skip skiplast index expandproperty exclude inputobject",
    ),
    "sort-object": _s(
        READ, pos="property", sw="descending unique casesensitive stable",
        val="property inputobject culture",
    ),
    "group-object": _s(
        READ, pos="property", sw="noelement ashashtable asstring casesensitive",
        val="property inputobject culture",
    ),
    "where-object": _s(
        READ, pos="property value", sw="not",
        val="property value inputobject eq ne gt ge lt le like notlike match notmatch contains "
        "notcontains in notin is isnot ceq cne cgt cge clt cle clike cnotlike cmatch cnotmatch "
        "ccontains cnotcontains",
    ),
    "format-table": _s(
        READ, pos="property", sw="autosize wrap force hidetableheaders",
        val="property groupby view inputobject",
    ),
    "format-list": _s(READ, pos="property", sw="force", val="property groupby view inputobject"),
    "out-string": _s(READ, sw="stream", val="width inputobject"),
    "convertto-json": _s(READ, sw="compress", val="depth inputobject"),
    "convertfrom-json": _s(READ, val="inputobject"),
    "write-output": _s(READ, pos="inputobject", val="inputobject"),
    # MODIFY (-Force escalates to DANGEROUS)
    "new-item": _s(
        MODIFY, path=f"{_P} name", pos="path", sw="force", val="itemtype type value",
        forbid_values=" ".join(sorted(LINK_ITEM_TYPES)),
    ),
    "copy-item": _s(
        MODIFY, path=f"{_P} destination", pos="path destination", sw="recurse force passthru",
        val=f"{_FILTERS} container", forbid="tosession fromsession",
    ),
    "move-item": _s(
        MODIFY, path=f"{_P} destination", pos="path destination", sw="force passthru",
        val=_FILTERS,
    ),
    "rename-item": _s(
        MODIFY, path=f"{_P} newname", pos="path newname", sw="force passthru"
    ),
    "set-content": _s(
        MODIFY, path="path literalpath", pos="path value", sw="force passthru nonewline",
        val=f"{_FILTERS} value encoding",
    ),
    "add-content": _s(
        MODIFY, path="path literalpath", pos="path value", sw="force passthru nonewline",
        val=f"{_FILTERS} value encoding",
    ),
    "out-file": _s(
        MODIFY, path="filepath literalpath path pspath", pos="filepath",
        sw="append force noclobber nonewline", val="encoding width inputobject",
    ),
    "tee-object": _s(
        MODIFY, path="filepath literalpath", pos="filepath", sw="append",
        val="variable inputobject",
    ),
    "compress-archive": _s(
        MODIFY, path="path literalpath destinationpath", pos="path destinationpath",
        sw="update force passthru", val="compressionlevel",
    ),
    "expand-archive": _s(
        MODIFY, path="path literalpath destinationpath", pos="path destinationpath",
        sw="force passthru",
    ),
    # DANGEROUS
    "remove-item": _s(
        DANGEROUS, path=_P, pos="path", sw="recurse force", val=_FILTERS
    ),
    "clear-content": _s(DANGEROUS, path=_P, pos="path", sw="force", val=_FILTERS),
    "stop-process": _s(DANGEROUS, pos="name", sw="force passthru", val="name id inputobject"),
    "start-service": _s(DANGEROUS, pos="name", sw="passthru", val="name displayname inputobject"),
    "stop-service": _s(
        DANGEROUS, pos="name", sw="force passthru nowait", val="name displayname inputobject"
    ),
    "restart-service": _s(
        DANGEROUS, pos="name", sw="force passthru", val="name displayname inputobject"
    ),
    "start-process": _s(
        DANGEROUS,
        path="filepath workingdirectory redirectstandardinput redirectstandardoutput "
        "redirectstandarderror",
        pos="filepath argumentlist",
        sw="wait passthru nonewwindow usenewenvironment loaduserprofile",
        val="argumentlist verb windowstyle credential",
        forbid="verb args",
        target=True,
    ),
    "invoke-item": _s(DANGEROUS, path=_P, pos="path", val=_FILTERS, target=True),
    "invoke-webrequest": _s(
        DANGEROUS, pos="uri", sw="usebasicparsing passthru",
        val="uri method headers body contenttype timeoutsec useragent maximumredirection",
        forbid=_WEB_FORBID,
    ),
    "invoke-restmethod": _s(
        DANGEROUS, pos="uri", sw="usebasicparsing",
        val="uri method headers body contenttype timeoutsec useragent maximumredirection",
        forbid=_WEB_FORBID,
    ),
    "set-item": _s(DANGEROUS, path="path literalpath", pos="path value", sw="force passthru"),
    "set-itemproperty": _s(
        DANGEROUS, path="path literalpath", pos="path name value", sw="force passthru",
        val="name value type",
    ),
    "get-clipboard": _s(DANGEROUS, sw="raw"),
    "set-clipboard": _s(DANGEROUS, pos="value", sw="append passthru", val="value"),
}  # fmt: skip

# --- native executables -------------------------------------------------------------------


@dataclass(frozen=True)
class SubSpec:
    risk: RiskClass
    flags: frozenset[str] = frozenset()
    value_risk: RiskClass | None = None  # risk when extra values follow the subcommand
    local_install: bool = False  # a path, archive or requirements file argument -> DANGEROUS
    require_flag: str | None = None  # without this flag the subcommand is DANGEROUS
    danger_values: frozenset[str] = frozenset()  # extra values that make it DANGEROUS


@dataclass(frozen=True)
class NativeSpec:
    risk: RiskClass  # bare invocation (no subcommand) with listed flags only
    flags: frozenset[str] = frozenset()
    subs: tuple[tuple[str, SubSpec], ...] = ()
    values_ok: bool = True
    url_ok: bool = False
    slash_flags: bool = False  # Windows tools: /x flags (and +r / -r for attrib)
    forbid_flags: frozenset[str] = frozenset()  # casefolded; -> FORBIDDEN
    bounded: tuple[tuple[str, int], ...] = ()  # numeric flag: one use, value <= limit
    file_args: bool = False  # every non-flag value is a file path (checked, wildcards escalate)
    pattern_first: bool = False  # the first value is a search pattern, not a file (findstr)
    value_flags: frozenset[str] = frozenset()  # flags whose next value is not a path

    def sub(self, name: str) -> SubSpec | None:
        return dict(self.subs).get(name)


def _f(text: str) -> frozenset[str]:
    return frozenset(text.split())


def _subs(risk: RiskClass, names: str, flags: str = "", **kw: object) -> list[tuple[str, SubSpec]]:
    return [(n, SubSpec(risk, _f(flags), **kw)) for n in names.split()]


_GIT_READ = (
    "--oneline -n --stat --short -s -b --branch --porcelain --name-only --name-status --graph "
    "--decorate --no-pager --cached --staged -p --patch --all --format --pretty --max-count "
    "--since --until --author --abbrev-commit --shortstat --numstat --no-color --first-parent "
    "--merges --no-merges -N --"
)
_PIP_FLAGS = "--quiet -q --verbose -v --disable-pip-version-check --no-color"

# Plain `pip install NAME` stays MODIFY: it runs setup code of the named package, which the
# user asked for by name. Paths, archives and requirements files are DANGEROUS (local_install).
PIP = NativeSpec(
    READ,
    _f(f"--version -V --help -h {_PIP_FLAGS}"),
    (
        *_subs(
            READ, "list", "--outdated -o --uptodate -u --format --not-required --local -l --user"
        ),
        *_subs(READ, "show", "--files"),
        *_subs(READ, "freeze", "--local -l --user --all"),
        *_subs(READ, "check"),
        *_subs(
            MODIFY,
            "install",
            "--upgrade -U --user --no-deps --pre --no-cache-dir --dry-run --force-reinstall "
            "--no-input",
            local_install=True,
        ),
        *_subs(MODIFY, "uninstall", "-y --yes"),
        *_subs(MODIFY, "download", "--no-deps -d --dest --only-binary", local_install=True),
    ),
)
# npm lifecycle scripts run code: without --ignore-scripts the install family is DANGEROUS.
NPM = NativeSpec(
    READ,
    _f("--version -v"),
    (
        *_subs(READ, "ls list view outdated"),
        *_subs(
            MODIFY,
            "install i ci uninstall update",
            "--save-dev -D --save -S --dry-run --ignore-scripts",
            local_install=True,
            require_flag="--ignore-scripts",
        ),
    ),
)
GIT = NativeSpec(
    READ,
    _f("--version --no-pager"),
    (
        *_subs(READ, "status log diff show", _GIT_READ),
        ("branch", SubSpec(READ, _f("--list -a -r -v -vv --all --remotes --show-current"), MODIFY)),
        ("remote", SubSpec(READ, _f("-v --verbose"), DANGEROUS)),
        *_subs(MODIFY, "add", "-A --all -u"),
        *_subs(MODIFY, "commit", "-m -a --all -q --quiet"),
        *_subs(MODIFY, "checkout", "-b -B -q --", danger_values=_f(". :/")),
        *_subs(MODIFY, "switch", "-c --create -q"),
        *_subs(MODIFY, "pull", "--ff-only --no-rebase -q"),
        *_subs(MODIFY, "fetch", "--all -p --prune -q"),
        *_subs(MODIFY, "clone", "--depth -b --branch -q --quiet --single-branch"),
        *_subs(MODIFY, "stash", "-u -m", danger_values=_f("drop clear")),
    ),
    file_args=True,
    value_flags=_f("-m -n --max-count --since --until --author --depth -b -B --branch -c --create"),
)
WINGET = NativeSpec(
    READ,
    _f("--version"),
    _subs(
        READ,
        "list show search",
        "--id --exact -e --name --source --count --query -q --versions --moniker --tag "
        "--accept-source-agreements --disable-interactivity",
    ),
)
_SYS = {"slash_flags": True}
NATIVES: dict[str, NativeSpec] = {
    "pip": PIP,
    "pip3": PIP,
    "git": GIT,
    "node": NativeSpec(READ, _f("--version -v"), values_ok=False),
    "npm": NPM,
    "winget": WINGET,
    "hostname": NativeSpec(READ, values_ok=False),
    "whoami": NativeSpec(READ, _f("/upn /fqdn /logonid"), values_ok=False, **_SYS),
    "systeminfo": NativeSpec(READ, _f("/fo /nh"), **_SYS),
    "ipconfig": NativeSpec(READ, _f("/all"), values_ok=False, **_SYS),
    "where": NativeSpec(READ, _f("/q /f /t /r"), file_args=True, **_SYS),
    "tasklist": NativeSpec(READ, _f("/fo /nh /v /fi /svc"), **_SYS),
    "ping": NativeSpec(
        READ, _f("-n -4 -6 -a -w -l"), bounded=(("-n", 10), ("-w", 5000), ("-l", 1500))
    ),
    "nslookup": NativeSpec(READ),
    "tracert": NativeSpec(READ, _f("-d -h -w -4 -6"), bounded=(("-h", 30), ("-w", 5000))),
    "findstr": NativeSpec(
        READ, _f("/i /n /s /r /v /b /l /x /m /c /e"), file_args=True, pattern_first=True, **_SYS
    ),
    "tree": NativeSpec(READ, _f("/f /a"), file_args=True, **_SYS),
    "more": NativeSpec(READ, file_args=True, **_SYS),
    "attrib": NativeSpec(MODIFY, _f("+r -r +a -a +h -h /s /d"), file_args=True, **_SYS),
    "robocopy": NativeSpec(
        MODIFY, _f("/e /s /xo /r /w /njh /njs /np /nfl /ndl /l"), file_args=True, **_SYS
    ),
    "xcopy": NativeSpec(MODIFY, _f("/s /e /i /y /q"), file_args=True, **_SYS),
    "taskkill": NativeSpec(DANGEROUS, **_SYS),
    "curl": NativeSpec(
        DANGEROUS, url_ok=True, forbid_flags=_f("-o --output --output-dir -t --upload-file"),
    ),
    "wget": NativeSpec(
        DANGEROUS, url_ok=True,
        forbid_flags=_f("-o --output-document --directory-prefix -p --output-file"),
    ),
}  # fmt: skip
PYTHON_NAMES = frozenset({"python", "python3", "py"})
PYTHON_READ_FLAGS = frozenset({"--version", "-V"})

# --- aliases (Windows PowerShell 5.1 Get-Alias) ----------------------------------------------

ALIASES = MappingProxyType(
    {
        "%": "foreach-object",
        "?": "where-object",
        "ac": "add-content",
        "asnp": "add-pssnapin",
        "cat": "get-content",
        "cd": "set-location",
        "cfs": "convertfrom-string",
        "chdir": "set-location",
        "clc": "clear-content",
        "clear": "clear-host",
        "clhy": "clear-history",
        "cli": "clear-item",
        "clp": "clear-itemproperty",
        "cls": "clear-host",
        "clv": "clear-variable",
        "cnsn": "connect-pssession",
        "compare": "compare-object",
        "copy": "copy-item",
        "cp": "copy-item",
        "cpi": "copy-item",
        "cpp": "copy-itemproperty",
        "curl": "invoke-webrequest",
        "cvpa": "convert-path",
        "dbp": "disable-psbreakpoint",
        "del": "remove-item",
        "diff": "compare-object",
        "dir": "get-childitem",
        "dnsn": "disconnect-pssession",
        "ebp": "enable-psbreakpoint",
        "echo": "write-output",
        "epal": "export-alias",
        "epcsv": "export-csv",
        "epsn": "export-pssession",
        "erase": "remove-item",
        "etsn": "enter-pssession",
        "exsn": "exit-pssession",
        "fc": "format-custom",
        "fhx": "format-hex",
        "fl": "format-list",
        "foreach": "foreach-object",
        "ft": "format-table",
        "fw": "format-wide",
        "gal": "get-alias",
        "gbp": "get-psbreakpoint",
        "gc": "get-content",
        "gci": "get-childitem",
        "gcm": "get-command",
        "gcs": "get-pscallstack",
        "gdr": "get-psdrive",
        "ghy": "get-history",
        "gi": "get-item",
        "gjb": "get-job",
        "gl": "get-location",
        "gm": "get-member",
        "gmo": "get-module",
        "gp": "get-itemproperty",
        "gps": "get-process",
        "gpv": "get-itempropertyvalue",
        "group": "group-object",
        "gsn": "get-pssession",
        "gsnp": "get-pssnapin",
        "gsv": "get-service",
        "gu": "get-unique",
        "gv": "get-variable",
        "gwmi": "get-wmiobject",
        "h": "get-history",
        "history": "get-history",
        "icm": "invoke-command",
        "iex": "invoke-expression",
        "ihy": "invoke-history",
        "ii": "invoke-item",
        "ipal": "import-alias",
        "ipcsv": "import-csv",
        "ipmo": "import-module",
        "ipsn": "import-pssession",
        "irm": "invoke-restmethod",
        "ise": "powershell_ise.exe",
        "iwmi": "invoke-wmimethod",
        "iwr": "invoke-webrequest",
        "kill": "stop-process",
        "lp": "out-printer",
        "ls": "get-childitem",
        "man": "help",
        "md": "mkdir",
        "measure": "measure-object",
        "mi": "move-item",
        "mount": "new-psdrive",
        "move": "move-item",
        "mp": "move-itemproperty",
        "mv": "move-item",
        "nal": "new-alias",
        "ndr": "new-psdrive",
        "ni": "new-item",
        "nmo": "new-module",
        "npssc": "new-pssessionconfigurationfile",
        "nsn": "new-pssession",
        "nv": "new-variable",
        "ogv": "out-gridview",
        "oh": "out-host",
        "popd": "pop-location",
        "ps": "get-process",
        "pushd": "push-location",
        "pwd": "get-location",
        "r": "invoke-history",
        "rbp": "remove-psbreakpoint",
        "rcjb": "receive-job",
        "rcsn": "receive-pssession",
        "rd": "remove-item",
        "rdr": "remove-psdrive",
        "ren": "rename-item",
        "ri": "remove-item",
        "rjb": "remove-job",
        "rm": "remove-item",
        "rmdir": "remove-item",
        "rmo": "remove-module",
        "rni": "rename-item",
        "rnp": "rename-itemproperty",
        "rp": "remove-itemproperty",
        "rsn": "remove-pssession",
        "rsnp": "remove-pssnapin",
        "rujb": "resume-job",
        "rv": "remove-variable",
        "rvpa": "resolve-path",
        "rwmi": "remove-wmiobject",
        "sajb": "start-job",
        "sal": "set-alias",
        "saps": "start-process",
        "sasv": "start-service",
        "sbp": "set-psbreakpoint",
        "sc": "set-content",
        "select": "select-object",
        "set": "set-variable",
        "shcm": "show-command",
        "si": "set-item",
        "sl": "set-location",
        "sleep": "start-sleep",
        "sls": "select-string",
        "sort": "sort-object",
        "sp": "set-itemproperty",
        "spjb": "stop-job",
        "spps": "stop-process",
        "spsv": "stop-service",
        "start": "start-process",
        "sujb": "suspend-job",
        "sv": "set-variable",
        "swmi": "set-wmiinstance",
        "tee": "tee-object",
        "trcm": "trace-command",
        "type": "get-content",
        "wget": "invoke-webrequest",
        "where": "where-object",
        "wjb": "wait-job",
        "write": "write-output",
    }
)
