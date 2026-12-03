# DeskPilot project map

Read after `AGENTS.md`. Updated December 3, 2026 (semester Week 14).

- **Objective:** CSS 4007 Level A. DeskPilot is a voice- and text-controlled autonomous Windows desktop agent. It plans multi-step goals, uses adapter tools, replans on observations, verifies outcomes and reports. Each action passes a Python policy gate.
- **Architecture:** Python 3.12, uv, Pydantic, LangGraph, OpenAI GPT via `langchain-openai` (configurable, default `gpt-5.6-luna`).
  - Two policy layers: a request pre-filter (lexicon, fuzzy matching, TF-IDF + LR), which may refuse or flag but never grants; and the action gate (zones, risk classes, approvals, budgets). Callable-risk tools are gated at max(min_risk, computed risk).
  - Adapters: files, apps, sysinfo, the restricted command layer (`command.run`), Playwright browser and Tavily search.
  - UI: a pywebview island window driven by `ui/protocol.py` events.
  - Details are in `docs/ARCHITECTURE.md`; the command layer is in §21.
- **Safety invariants:** Hard-deny zones and file names (keys, `.env*`, credentials), forbidden command classes and mandatory approval for dangerous actions are code constants. Paths are checked after real-path resolution. Approvals are action-bound, single-use and expiring; the approval text always shows the full command first. All tool output is untrusted.
- **Workflow:** The orchestrator delegates micro-tasks to Sonnet subagents (implementer → reviewer, researcher) in worktrees. Briefs and reports are in English, JSON per `docs/agent-report.schema.json`. Each run is logged in `docs/orchestration-log.md`. Security code gets bypass-hunt reviews; they caught real defects in SY-03.2 and SY-03.4.
- **State:**
  - M0–M3, M5 (SY-01/02/04, S-02), the LC waves and the M6 browser/search work are DONE and CI-green up to cfca01f.
  - Local only, not pushed (CI pending):
    - the UI island (U-01.1–.3);
    - the SY-05 file-scenario tests;
    - SY-03 complete: the PowerShell AST parser, the default-closed classifier and the job-object runner (2 review rounds each), and the `command.run` adapter (merge 7612200).
  - 2999 pytest passed; ruff clean. `uv` is in `.venv-tools/bin`, not on PATH.
- **Blockers and decisions:**
  - D-01 is resolved (restricted command layer approved).
  - Still open:
    - D-02 STT engine (V-01 recommends sherpa-onnx streaming + GigaAM final + Vosk digits; the 450 MB download waits for the student's permission);
    - D-04 user-browser method.
  - Known limits:
    - 8.3 short-name tests are skipped on this host;
    - the UI has a minor busy/outcome ordering gap;
    - Google Fonts load remotely.
- **Next:**
  1. The student's live check of `deskpilot ui` with a real model, including a `command.run` goal (`pip --version`, approval for `pip install`).
  2. The SY-05 real-model run.
  3. A C-02 test map (`docs/TEST_MAP.md`).
  4. U-01 tray and settings.
  5. Voice (V-02/V-04) after the download is allowed.
  6. C-03 evaluation, the demo and the reports.
  - Push and run CI only when asked.
- **Fixed dates:** Paper selection (PACE, `reports/paper-selection.md`) by December 6. Final deadline December 22, 2026 23:59 UTC+05.
