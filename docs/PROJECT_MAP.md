# DeskPilot project map

Read after `AGENTS.md`. Updated December 21, 2026 (semester Week 17).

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
  - [Spoken commands](audits/2026-12-20-spoken-windows.md) and [local Windows requests](audits/2026-12-20-local-windows.md) passed independent review. Three scripted passes of eight recorded requests needed no model calls.
  - M11 (§26) includes standing permissions, questions, wake phrase "Джарвис" (off by default), emergency stop `ctrl+shift+backspace` and Russian approvals. §32 adds quieter speech, Russian Irina at 0.95 by default, and one-window UIA button permission for the current run.
  - December 19 voice checks succeeded for Notepad, drive, Bluetooth settings and a research file. Calculator was interrupted.
  - C-03 recorded 74/75 attainable tasks, zero false successes and 9/30 guards exercised on December 21. The original rows and scoring remain unchanged.
  - M12 (§27) includes UI elements, window pictures, per-program permission and takeover pause. Picture handling and sign-in persistence still need live evidence.
  - MT-1 through MT-7 (§29) locally reviewed. Matched sample used 245,266 then 118,640 tokens, 6/6 attainable on each side. Only one guard was exercised. See evaluation/results/2026-12-19-token-comparison/.
  - CI passed for faa4f52. Local work includes mic-check isolation, optional PowerShell alias handling and reviewed download/ZIP recovery (§30, 178 focused tests passed).
- **Local verification:** §43 passed review and 1,757 focused tests. Offline replay completed all seven commands without model calls and asked twice. [7,919 Python and 10 Node tests passed](TEST_RESULTS.md), six skipped and ten live tests excluded. The subsequent prompt trim passed 10 long-path tests. Course validation passed through Week 17.
- **Next:**
  1. [Live desktop retest](../evaluation/results/2026-12-21-desktop/summary.md) covered 21 checklist items. Investigate Steam launch and focus, and Notepad recovery after a missing window. Discord passed.
  2. UC-07 Paint recorded five takeover events. Confirm the intended edit and test deliberate interruption during a square stroke. The circle was cancelled.
  3. The [111 model trials](../evaluation/results/2026-12-21-local/comparison.md) predate §42. The §43 live file checks passed including declined deletion.
  4. Rehearse the [demo](DEMO.md) and [PACE talk](../reports/pace-defense.md) with a timer. See [Russian quickstart](DEFENSE_QUICKSTART_RU.md), [setup](DESKPILOT.md) and [evidence](DEFENSE_EVIDENCE.md).
  5. Match the submitted SHA to GitHub Actions. Submit the fork URL and full SHA with the [final report](../reports/final-report.md).
- **Fixed dates:** Final deadline December 22, 2026 23:59 UTC+05.
