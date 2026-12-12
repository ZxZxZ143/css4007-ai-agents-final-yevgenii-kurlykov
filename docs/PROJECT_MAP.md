# DeskPilot project map

Read after `AGENTS.md`. Updated December 12, 2026 (semester Week 15).

- **Objective:** CSS 4007 Level A. DeskPilot is a voice- and text-controlled autonomous Windows desktop agent. It plans multi-step goals, uses adapter tools, replans on observations, verifies outcomes and reports. Each action passes a Python policy gate.
- **Architecture:** Python 3.12, uv, Pydantic, LangGraph, OpenAI GPT via `langchain-openai` (configurable, default `gpt-5.6-luna`).
  - Two policy layers: a pre-filter that may refuse or flag but never grants (the classifier alone only flags), and an action gate (zones, risk classes, approvals, budgets).
  - Adapters: files, apps (+ Notepad typing/reading), sysinfo, device and window control (§23), `command.run` (§21), Playwright browser with its own persistent profile, page actions and downloads (§24), Tavily search.
  - UI: pywebview island, tray, settings window (§20). Voice is local: sherpa-onnx + GigaAM (§22).
- **Safety invariants:**
  - Hard-deny zones and file names, forbidden command classes, mandatory approval for dangerous actions, `REVERSIBLE_SETTING_TOOLS` and `ALWAYS_APPROVE_TOOLS` are code constants.
  - Approvals are action-bound, single-use and expiring; voice approval needs confirm word + on-screen code + confidence ≥0.8.
  - All tool output, typed/read window text and transcripts are untrusted.
- **Workflow:** orchestrator + Sonnet subagents in worktrees, logged in `docs/orchestration-log.md`; security/policy code always reviewed; briefs start with `git merge --ff-only main`. `uv` is not on PATH here: use `.venv\Scripts\python.exe` (all extras are installed).
- **State:**
  - Pushed up to 5ac2605 (Week 14 report, PACE, M5c device control and live-test fixes). CI there: `python` red, live-PowerShell parser tests time out (`parse_timeout`) on the runner.
  - Local only, not pushed: M6b BR-01..BR-05, the interactive browser profile (default `browser = "profile"`). Full suite on merged main: 4464 passed, 11 skipped.
  - In progress: BR-04b (PDF links must download; only the approved download is stored).
- **Blockers:** none for code; real-microphone accuracy and the visible browser window are not yet checked live.
- **Next:**
  1. Merge BR-04b, restart DeskPilot, student's live browser test (BR-06).
  2. Skip live-PowerShell tests on CI; push when asked; get CI green.
  3. Live run of SY-05 and `command.run`; C-03 evaluation; demo; PACE explanation; Week 15 report.
- **Fixed dates:** Final deadline December 22, 2026 23:59 UTC+05.
