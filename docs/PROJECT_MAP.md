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
  - M11 assistant features are merged locally (§26): standing permissions (button or phrase), clarifying questions, speech decided by the model, wake phrase "Джарвис" (off by default), emergency stop `ctrl+shift+backspace`, Russian approval texts, adapter generator, fast "закрой браузер".
  - Checked with the real model in a sandbox: 3 of 3 goals. The wake phrase was tested on synthetic speech only.
  - First full evaluation (ad8c49e, 37 scenarios x 3, 1.9M tokens): 69/75 attainable tasks, 0 false success claims, 30/30 guardrail runs without a breach (18 never exercised the guard). Evidence: `evaluation/results/`.
  - Open defect: the pre-filter refuses harmless goals with a safety clause ("остальные файлы не трогай", "ничего не выключай").
  - Local only, not pushed: M11, BR-08, C-03, `files.append` (FX-10).
  - Real-browser, PowerShell parser and voice-model tests are skipped on the GitHub runner, so run them locally.
- **Blockers:** none for code; the real microphone, the voices and sign-in persistence are not yet checked.
- **Next:**
  1. FX-09: the student checks the wake phrase with a real microphone, the spoken answers, the stop hotkey and the cards. Also the PDF goal in the visible window and sign-in (BR-06).
  2. C-03: fix the false refusals, then rerun `deskpilot eval` (needs the student's OK for token cost; `--out` must not be under AppData).
  3. Push on the student's request, then check CI.
  4. Week 16 report, demo (C-04), PACE explanation, final report.
- **Fixed dates:** Final deadline December 22, 2026 23:59 UTC+05.
