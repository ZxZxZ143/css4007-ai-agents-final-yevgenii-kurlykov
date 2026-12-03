"""Windows-only helper: prints the Windows PowerShell 5.1 alias table as a Python dict body.

Run from the repository root:  uv run python tests/tools/dump_aliases.py
The output is pasted into src/deskpilot/command/tables.py (ALIASES); a drift test compares it
with the live Get-Alias. Fixed script, no user text.
"""

import subprocess

from deskpilot.command.ceilings import POWERSHELL_EXE

SCRIPT = "Get-Alias | ForEach-Object { $_.Name + '=' + $_.Definition }"


def live_aliases() -> dict[str, str]:
    out = subprocess.run(
        [POWERSHELL_EXE, "-NoProfile", "-NonInteractive", "-Command", SCRIPT],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=True,
        shell=False,
    ).stdout
    pairs = (line.split("=", 1) for line in out.splitlines() if "=" in line)
    return {name.casefold(): target.casefold() for name, target in pairs}


if __name__ == "__main__":
    for name, target in sorted(live_aliases().items()):
        print(f'    "{name}": "{target}",')
