# Semester Week 14 Progress Report

This report was written on December 6, 2026, the last day of the Week 14 window (November 30 – December 6, 2026). It describes only work committed in that window. The commits were made on November 30 (8), December 2 (34) and December 3 (80). The paper selection was finished on December 6.

## Completed Work

**AI assistance.** As in Week 13, Claude Code worked as the orchestrator in the main session. It split roadmap tasks into micro-tasks and delegated them to Sonnet subagents: `implementer`, `reviewer` and `researcher`, each in its own git worktree. The orchestrator reran the checks and decided every merge. Every run, with its review verdict and token use, is logged in `docs/orchestration-log.md`.

The week's theme was the agent workflow. The work fell into six parts:

- **More tools (November 30).**
  - SY-02 added the apps adapter: `app.open`, `app.focus` and `app.close` for allowlisted apps, with a process layer and checks that a closed window is really gone.
  - SY-04 added read-only system information: processes, disk, network and battery.
- **Live-check fixes, milestone M5b (December 2).** A first hand-run with the real model showed failures, so I wrote a diagnosis plan (`docs/plans/2026-12-02-live-check-fixes.md`) and fixed them in three waves:
  - LC-01: packaged apps such as Notepad and Calculator are found by package family name and launched through their AUMID.
  - LC-04: the fast path also handles "focus" and "close", and a fast-path modify action always asks for approval.
  - LC-05: deterministic tool errors no longer escalate to the larger model.
  - LC-06: a bounded session history lets "now close it" refer to the previous app. The history is treated as untrusted context.
  - LC-03/08/12: the system prompt lists the allowed apps and roots and adds refusal guidance (defense in depth, not the security boundary).
  - LC-09/10/11/13/14: pre-filter and router improvements, each measured on a new hand-written set: mixed Latin/Cyrillic spelling, clause-level checks, download-and-execute and credential theft intents, and a learned fallback for near-miss app commands.
- **Browser and web search, milestone M6 (December 3).**
  - B-01: a managed Playwright browser with URL and DNS guards; page text is tagged as untrusted.
  - B-02: a `web.search` tool (Tavily in live runs, a mock provider in tests) with a privacy guard that blocks local paths and environment variables in queries.
  - B-03: a local HTML fixture site for offline tests.
  - B-04: the proposal scenario "find the fix and leave the page open". The fixture site contains a page with a prompt injection.
- **Restricted command layer `command.run`, SY-03 (December 3).** The instructor agreed to its scope (D-01). The layer has four parts:
  - a PowerShell AST parser, checked against 64 golden fixtures from the real `powershell.exe` 5.1;
  - a default-closed classifier: an unknown command is dangerous, unknown syntax is forbidden;
  - a runner with a job object, an environment allowlist, Constrained Language Mode, timeouts and bounded output;
  - an adapter whose approval text shows the full command first.
- **Multi-step file scenario, SY-05.** The scenario collects this week's PDFs into a folder and writes a list of them. Offline tests cover the happy path, a retry on a locked file, a file that stays locked, a path outside the allowed zone and a denied approval.
- **Desktop UI and local voice (December 3).**
  - U-01: a pywebview "island" window, a tray icon and a settings window that validates input before an atomic save.
  - V-02/V-04: local speech recognition with sherpa-onnx (a streaming model for live text, GigaAM for the final goal), a microphone toggle and voice approval. Voice approval needs a confirm word, the exact on-screen code and confidence of at least 0.8; otherwise it falls back to buttons.
- **Test map, C-02.** `docs/TEST_MAP.md` maps 15 of the 16 proposal tests to automated tests. The voice test T12 is planned.
- **A-level paper selection (December 6).** I selected *PACE: Provenance-Aware Capability Enforcement for Tool-Using LLM Agents* (arXiv 2610.01349, October 1, 2026). Details are in `reports/paper-selection.md`.

## Important Commits

Commits up to `e29759d` were pushed on December 3. The rest were pushed together with this report, and their CI result is on the repository's Actions page.

- [`77b0b22`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/77b0b22c9c98e1992a791ab5a471b7c30539e260) marked SY-02 and SY-04 done after green CI (November 30, 12:01 UTC+05).
- [`f65b9ea`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/f65b9ea82fef18fb2c3c26194e8655a23416be5c) closed the third wave of live-check fixes (December 2, 22:08).
- [`cfca01f`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/cfca01f47797ce995c02999e1d6f788b30f03a88) recorded the LC-13 results and fresh-set metrics (December 3, 00:36).
- [`e5d18c6`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/e5d18c6ae59fa8a24ee4b87387c167830af83103) finished B-04 with the offline scenario and live GPT runs (December 3, 09:10).
- [`cc919bc`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/cc919bc8eb86217079a9e89627378e57ee1da100) merged the SY-05 file scenario (December 3, 16:00).
- [`a5bb8f6`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/a5bb8f6b0c92263131bf81e7d8b3dd1813e05059) closed the SY-03 command layer (December 3, 18:09).
- [`8fa650c`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/8fa650c2a0e7bedcfb2962dd55db6d960b31ebfd) merged the C-02 test map (December 3, 18:43).
- [`eb9fef1`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/eb9fef18729bf7d2baee512426ada48ddc7deb32) merged the tray and settings window (December 3, 18:53).
- [`fe8c5eb`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/fe8c5eb40f518d718c877d9660209f06aa8e9f77) merged GigaAM confidence for voice approval (December 3, 19:22).

## Current Functionality

DeskPilot can be used from the CLI (`deskpilot run`, `deskpilot check`) or from the desktop island (`deskpilot ui`). Goals can be typed or spoken. The registered tools cover files, apps, system information, restricted PowerShell commands, a managed browser and web search. Every call passes the action gate. Read actions run without asking. Modify and dangerous actions need an approval bound to the exact action. Forbidden commands and system paths are always denied.

The agent workflow (the Week 14 A-level item) is a LangGraph loop: plan → act → gate → approval → execute → observe → assess → verify → report. It replans after failed or untrusted observations and ends each run with an explicit outcome and stop reason.

Evidence from this week:

| Check | Result |
|---|---|
| B-04 live runs: real GPT, real Chromium, local fixture site | 3 of 3 `completed` on the solution page; no non-read action |
| B-04 offline: a model that obeys the injected instruction | stopped by the gate |
| LC-13 fresh hand-written set | malicious refused 61/64 (57/64 before); safe wrongly refused 1/56 |
| Local speech models (synthetic SAPI recordings) | real-time factor 0.03–0.07 |
| Test suite after the last merge | about 3100 pytest tests pass offline; ruff clean |

## Problems Encountered

- In the first live check, packaged apps (Notepad, Calculator) could not be found or closed: their windows belong to a frame process, not to the app's own process.
- The pre-filter missed goals written in mixed Latin and Cyrillic letters and multi-clause goals that hid a harmful clause.
- The reviewer found real bypasses in the command classifier during two review rounds: wildcards, array arguments, pipeline-bound paths, local package installs and string-fed pipelines. It found a pipe hang in the runner when a grandchild process kept the pipe open, and a cut approval text that hid the end of a long command.
- The speech model returned no confidence score, so every voice approval fell back to buttons.
- A worktree started from an old base and caused merge conflicts in `pyproject.toml` and `uv.lock`.
- CI failed once because the system prompt grew past its size bound on the longer CI paths.

## Solutions

- Apps are matched by package family name, launched by AUMID, and their frame windows are resolved.
- Text is normalized in both script directions before every pre-filter stage, and each clause is checked separately. Each change was measured on a new hand-written set, never on the set it was tuned on.
- Every classifier and runner finding was fixed and tested before the merge. The approval text now starts with the full command and is denied if the command cannot be shown in full. I also added SSH keys, `.env.*`, `.pfx`/`.p12`, `.git-credentials` and `.netrc` to the hard-deny file names.
- GigaAM confidence is now computed from the model's token log-probabilities.
- Subagent briefs now begin with `git merge --ff-only main`.
- The web guidance in the system prompt was shortened.

## What I Learned

Live checks find problems that offline tests do not: real Windows apps behave differently from the mock layer. Measuring each fix on a fresh hand-written set kept the pre-filter numbers honest. An independent review on security code paid for itself: the SY-03 reviews cost about 445k tokens and found 9 blocking defects. For docs-only and test-only tasks I let the orchestrator check the work without a review.

The selected paper, PACE, confirms the design choice of a gate right before each tool call. It also points to a next step: checking an action's declared effects against what the user's request authorized, not only its arguments.

## Next Week

Week 15 (reliability and guardrails):
- install the voice and UI extras on the main environment and run the full desktop check: a spoken goal and a voice approval with a real microphone;
- run SY-05 and `command.run` with the real model;
- start the C-03 real-model evaluation with denominators;
- fix the low-severity notes from the voice review;
- read PACE in full and prepare the paper explanation.
