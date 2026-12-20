# DeskPilot: instructor guide

DeskPilot is a Windows desktop agent for typed and Russian spoken goals. It plans and observes tool results through a policy gate. The course README is retained separately. For the scope and evidence of the defense demonstration, see [DEFENSE_EVIDENCE.md](DEFENSE_EVIDENCE.md).

## Requirements and installation

Use Windows, Python 3.12 or newer, [uv](https://docs.astral.sh/uv/), Node.js 22 or newer for the course checks, and Microsoft Edge WebView2 for the desktop window. A microphone and speakers are needed for voice. Open PowerShell and change to the root directory of the clean checkout (the directory containing pyproject.toml). Then run:

```powershell
uv sync --locked --extra ui --extra voice --extra browser --extra desktop
.\.venv\Scripts\python.exe -m playwright install chromium
Copy-Item .env.example .env
```

Package and browser installation require network access. The commands below use the installed virtual environment directly so a later `uv run` sync does not remove optional extras. Verify setup with `.\.venv\Scripts\deskpilot.exe --version`. Edit `.env` locally and set `OPENAI_API_KEY` for goals that require the model. The fast model defaults to `gpt-5.6-luna` and the strong model to `gpt-5.5`. Configure both in the UI settings or pass `--model MODEL` and `--strong-model MODEL` to `run` or `ui`. Choose models available to your account. Never commit the key. Set `TAVILY_API_KEY` in `.env` for live Tavily search. Model calls can incur charges.

For a key-free setup, leave the example values blank. Offline tests and `deskpilot check` do not require a key. Mock adapters avoid desktop actions, but a general mock goal can still require a model. A missing key therefore does not imply that every arbitrary goal can run offline.

## Voice setup and launch

Voice recognition runs locally and the supplied recognition models cover Russian, not English. Download the pinned models once (approximately 238 MB of archives, plus extracted files):

```powershell
.\.venv\Scripts\deskpilot.exe voice download
.\.venv\Scripts\deskpilot.exe voice status
.\.venv\Scripts\deskpilot.exe voice mic-check
.\.venv\Scripts\deskpilot.exe ui
```

The downloader verifies the pinned checksums and extracts into `models/` by default. Set `DESKPILOT_MODELS_DIR` before downloading to use another location. Models are not committed. Allow microphone access in Windows. `mic-check` accepts `--seconds` for the speech phase and `--settings` for a TOML settings file. The island has a microphone control. Speak a goal in Russian and inspect the transcript. By default speech is submitted after a pause. For typed-only use, launch `.\.venv\Scripts\deskpilot.exe ui --no-voice`. The chat hotkey is Ctrl+Shift+Space. Ctrl+Shift+Backspace is the emergency stop. The wake phrase is off by default. Use `.\.venv\Scripts\deskpilot.exe ui --help` for overrides.

## Using the agent

Type a goal in the island, or run one in PowerShell:

```powershell
.\.venv\Scripts\deskpilot.exe check "Open Notepad"
.\.venv\Scripts\deskpilot.exe run "Open Notepad"
.\.venv\Scripts\deskpilot.exe run --mock "Open Notepad"
```

`check` only displays the request pre-filter decision and executes nothing. `run` uses real adapters unless `--mock` is supplied. Other examples include asking in Russian to open Bluetooth settings, or to research a problem and leave a relevant page open. Review any action prompt and approve only the displayed action. Voice approval requires the confirmation word and the on-screen challenge code. In ordinary approval, low confidence falls back to text. A hands-free voice-only request instead retries with a new code and cannot be approved by a text button. A refusal or an unverified result is not a successful completion. Use `--trace PATH` to write a JSONL trace and protect it as potentially sensitive.

## Verification

From the repository root, the standard offline suite excludes tests marked `live`:

```powershell
.\.venv\Scripts\python.exe -m pytest
npm test
npm run validate
```

For a targeted live Windows UI Automation check, with an interactive Windows desktop available:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_desktop_uia.py -m live -s -q -p no:cacheprovider
```

Live checks interact with the real environment. Review their fixtures first. The full model evaluation uses real model calls and costs tokens: `.\.venv\Scripts\deskpilot.exe eval --help` describes its options. Offline mock results do not establish that microphone, browser sign-in, desktop controls, or external services work on a particular machine. See [PROJECT_MAP.md](PROJECT_MAP.md) for current evidence and open checks.

## Architecture and boundaries

```mermaid
flowchart LR
    U[Text or local voice] --> P[Request pre-filter]
    P --> G[LangGraph planner and verifier]
    G --> A[Python action policy gate]
    A -->|approval when required| T[Adapters: files, apps, commands, browser, system]
    T --> O[Bounded untrusted observations]
    O --> G
    G --> R[Outcome and trace]
```

In Settings, choose the automatic filter for ordinary changes and save. It allows creating a new file or folder in an allowed directory in a clean run. Other changes can still require a button press. Switch back to button or voice confirmation to turn this mode off. The dangerous-action setting remains separate.

The pre-filter can block or flag. It cannot authorize an action. The Python gate checks tool calls, enforces hard restrictions and budgets, and binds approval to an exact action. External content and tool output are untrusted. Runs report completed, partial, failed, or unverified outcomes. The persistent browser uses a separate DeskPilot profile. Sign in manually when needed. Real desktop, voice and web behavior depends on the machine, permissions, network, and model availability. Some live evidence remains outstanding. Consult the project map rather than assuming that all paths have been demonstrated.
