# DeskPilot project map

Read after `AGENTS.md`. Updated December 10, 2026 (semester Week 15).

- **Objective:** CSS 4007 Level A. DeskPilot is a voice- and text-controlled autonomous Windows desktop agent. It plans multi-step goals, uses adapter tools, replans on observations, verifies outcomes and reports. Each action passes a Python policy gate.
- **Architecture:** Python 3.12, uv, Pydantic, LangGraph, OpenAI GPT via `langchain-openai` (configurable, default `gpt-5.6-luna`).
  - Two policy layers: a pre-filter that may refuse or flag but never grants (the classifier alone only flags), and an action gate (zones, risk classes, approvals, budgets).
  - Adapters: files, apps (+ Notepad typing/reading), sysinfo, device and window control (§23), `command.run` (§21), Playwright browser, Tavily search.
  - UI: pywebview island, tray, settings window (§20). Voice is local: sherpa-onnx + GigaAM (§22).
- **Safety invariants:**
  - Hard-deny zones and file names, forbidden command classes, mandatory approval for dangerous actions, `REVERSIBLE_SETTING_TOOLS` and `ALWAYS_APPROVE_TOOLS` are code constants.
  - Approvals are action-bound, single-use and expiring; voice approval needs confirm word + on-screen code + confidence ≥0.8.
  - All tool output, typed/read window text and transcripts are untrusted.
- **Workflow:** orchestrator + Sonnet subagents in worktrees, logged in `docs/orchestration-log.md`; security/policy code always reviewed; briefs start with `git merge --ff-only main`. `uv` is not on PATH here: use `.venv\Scripts\python.exe` (all extras are installed).
- **State:**
  - Pushed: everything up to 65b9769 (Week 14 report, PACE). Its CI: `validate` green, `python` red — 283 live-PowerShell parser tests time out (`parse_timeout`, 5 s) on the GitHub runner and the live alias table differs.
  - Local, not pushed: M5c (LV-01…LV-04b, §23): pre-filter false-refusal fix, working-file history, Notepad typing, device/window tools, gate sets.
  - Student's live test (December 9–10) ran in the island with real GPT; its findings drove M5c.
- **Blockers:** D-04 (user-browser method) open; real-microphone accuracy unmeasured.
- **Next:**
  1. LV-05: the student reruns the live scenario (Notepad typing, "допиши", md conversion, mute, brightness, windows).
  2. Mark live-PowerShell tests to skip on CI, push when asked, get CI green.
  3. Live real-model run of SY-05 and `command.run`; C-03 evaluation; demo; PACE explanation; Week 15 report.
- **Fixed dates:** Final deadline December 22, 2026 23:59 UTC+05.
