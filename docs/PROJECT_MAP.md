# DeskPilot project map

Read after `AGENTS.md`. Updated December 16, 2026 (semester Week 16).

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
  - M5c (device control, Notepad) and M6b (interactive browser profile, BR-01..BR-05, BR-07) are merged and pushed; the Week 15 report is written.
  - Local only, not pushed: BR-08 (`browser.close`, checkboxes and radios in `fill_form`); real GPT headless 3 of 3 for each goal; C-03a (evaluation harness `deskpilot eval`, 37 scenarios, see `evaluation/README.md`), tested with scripted models only.
  - Full local suite: 4629 passed, 14 skipped (December 16). Live PowerShell parser tests and real-browser tests are skipped on the GitHub runner, so run them locally.
  - Live browser test (December 13): 8 of 10 goals completed. The failed PDF download was fixed in BR-07 and reran 3 of 3 headless with real GPT.
- **Blockers:** none for code; real-microphone accuracy and sign-in persistence are not yet checked.
- **Next:**
  1. Student reruns the PDF goal in the visible window and checks sign-in (BR-06).
  2. C-03: small paid pilot of `deskpilot eval`, then the full run (needs the student's OK for token cost; `--out` must not be under AppData). Then a live run of SY-05 and `command.run`.
  3. Demo (C-04), PACE explanation, Week 16 and final reports.
  4. Optional: Russian approval texts, a CI job with a real browser.
- **Fixed dates:** Final deadline December 22, 2026 23:59 UTC+05.
