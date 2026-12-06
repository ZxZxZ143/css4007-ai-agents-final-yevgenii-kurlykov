# DeskPilot project map

Read after `AGENTS.md`. Updated December 6, 2026 (semester Week 14).

- **Objective:** CSS 4007 Level A. DeskPilot is a voice- and text-controlled autonomous Windows desktop agent. It plans multi-step goals, uses adapter tools, replans on observations, verifies outcomes and reports. Each action passes a Python policy gate.
- **Architecture:** Python 3.12, uv, Pydantic, LangGraph, OpenAI GPT via `langchain-openai` (configurable, default `gpt-5.6-luna`).
  - Two policy layers: a pre-filter that may refuse or flag but never grants, and an action gate (zones, risk classes, approvals, budgets; callable-risk tools gated at max(min_risk, computed risk)).
  - Adapters: files, apps, sysinfo, `command.run` (restricted PowerShell, §21), Playwright browser, Tavily search.
  - UI: pywebview island plus tray and settings window (§20).
  - Voice is local: sherpa-onnx streaming + GigaAM, mic toggle, voice approval by on-screen code (§22).
- **Safety invariants:**
  - Hard-deny zones and file names (keys, `.env*`, credentials), forbidden command classes and mandatory approval for dangerous actions are code constants.
  - Approvals are action-bound, single-use and expiring; the approval text shows the full command first.
  - Voice approval needs a confirm word, the exact code and confidence ≥0.8; anything else falls back to buttons.
  - All tool output and transcripts are untrusted.
- **Workflow:**
  - The orchestrator delegates micro-tasks to Sonnet subagents in worktrees and logs each run in `docs/orchestration-log.md`.
  - Security and policy code always gets a review; docs-only and test-only work may be orchestrator-checked.
  - Worktrees can start from an old base; briefs must say `git merge --ff-only main` first.
- **State:**
  - M0–M3, M5 and the M6 browser/search work are CI-green up to cfca01f.
  - Local only, not pushed (CI pending): the UI island, tray and settings (U-01); SY-05; SY-03 (command layer); C-02 (`docs/TEST_MAP.md`, 15 of 16 proposal tests covered); and voice V-02a/b/c + V-04.
  - About 3100 pytest pass; ruff is clean.
  - Models (335 MB) are in `E:\css-final\models` (git-ignored).
- **Blockers:**
  - `uv sync --extra voice` is blocked by a stale island process from the morning that locks `deskpilot.exe`. The student must close it; the voice packages are not yet in the main venv.
  - D-04 (user-browser method) is still open.
  - Real-microphone accuracy is unmeasured.
- **Next:**
  1. The student's home test: `uv sync --extra ui --extra voice --extra browser`, `deskpilot voice status`, `deskpilot ui`, with a mic goal and a voice approval.
  2. A live real-model run (SY-05, `command.run`).
  3. C-03 evaluation, the demo, the PACE explanation and the reports.
  4. Low-severity voice review notes.
  - Push and CI only when asked.
- **Fixed dates:** Paper selected (PACE, arXiv 2610.01349, `reports/paper-selection.md`); Week 14 report written. Final deadline December 22, 2026 23:59 UTC+05.
