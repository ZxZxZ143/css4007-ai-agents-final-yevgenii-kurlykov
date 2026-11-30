# Semester Week 13 Progress Report

This report was written on November 30, 2026 (the first day of Week 14). It describes only work committed during the Week 13 window, November 23–29, 2026. All of that work was committed on November 25 and 26.

## Completed Work

**Project topic change (November 25).** I moved the project from AgentShield Lab to **DeskPilot**. DeskPilot is a voice- and text-controlled autonomous desktop agent for Windows that works under a policy gate. The AgentShield Lab work stays in Git history and in the Week 11–12 reports. I restored the instructor starter tree and rewrote the proposal, architecture, roadmap and project map for the new topic.

**AI assistance.** Claude Code was the orchestrator in the main session. It split roadmap tasks into micro-tasks and sent them to Sonnet subagents: an `implementer` and an independent `reviewer`. The orchestrator then reran the checks and merged the result. Every subagent run is logged in `docs/orchestration-log.md`. On several tasks the reviewer found real security defects that the implementer's own tests had missed.

Five milestones were completed in the window:

- **M0, foundation.** This milestone set up the Python 3.12 / uv project, settings and hard limits. The hard limits are code constants, not settings: system-directory denylist and maximum budgets. It also added an append-only JSONL trace with secret redaction and an OpenAI model client with typed errors. CI got a Python job on `windows-latest`.
- **M1, action policy gate.** This milestone added:
  - a path policy that resolves real paths (symlinks, junctions, 8.3 names, `..`, environment variables, UNC) before checking hard-deny zones and allowed roots;
  - approvals bound to one exact action, single-use and expiring, with a voice challenge code;
  - run budgets;
  - an `ActionGate` that checks every tool call before it runs;
  - a deterministic fast-path router for simple "open" requests. It needs no model call and still goes through the gate.
- **M2, agent core.** This milestone added an adapter SDK and tool registry, and a system adapter (`app.open`, `files.open`, `browser.open_url`, `files.list`, `files.read_text`). The LangGraph loop runs plan → act → gate → approval → execute → observe → assess → verify → report. Other parts:
  - recovery and retry rules;
  - untrusted-content tagging;
  - a recipe cache that replays a successful tool sequence without model calls;
  - two model tiers: `gpt-5.6-luna` by default, with escalation to `gpt-5.5`.
- **M3, request pre-filter.** The pre-filter combines a RU/EN lexicon with fuzzy matching and a TF-IDF + logistic regression classifier trained on 3540 generated examples. It runs before the agent graph. It can refuse or flag a request but can never grant permission.
- **M5 started.** SY-01 added the files adapter: search, plus create, write, rename, move and copy, and delete to the Recycle Bin. All of these except search are gated. S-02 added the adapter conformance kit, which every adapter must pass.

## Important Commits

- [`8592f4f`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/8592f4fd35bb0256677ca31e96e5ea3e44a78de5) changed the topic to DeskPilot and restored the instructor starter tree (November 25, 01:28 UTC+05). [CI](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/actions/runs/45481401263) passed.
- [`9b5be4c`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/9b5be4c28092f6bb50395861ff34920e91eb0e98) added the M0 foundation (November 25, 12:45). [CI](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/actions/runs/45570618449) passed.
- [`e89d3bc`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/e89d3bcc90f32683210d4d54d3ed57082b75264e) added the M1 action policy gate and the fast-path router (November 25, 21:10). [CI](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/actions/runs/45651579196) passed.
- [`af59b77`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/af59b779ef02a2b73090052275716c1d4ebe3829) added the M2 agent core, the recipe cache and the model tiers (November 26, 01:14). [CI](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/actions/runs/45693115222) passed.
- [`67bc0a8`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/67bc0a89aecaa5d77b5f94931e834184f453c574) recorded the M3 pre-filter decisions and holdout results after the R-01…R-04 merges (November 26, 15:41). [CI](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/actions/runs/45803636246) passed.
- [`2e8f77d`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/2e8f77d58d8fa096d118f7228f07d2728bdc333f) recorded the SY-01 files adapter and S-02 conformance kit decisions after their merges (November 26, 16:32). [CI](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/actions/runs/45811484419) passed.

## Current Functionality

`deskpilot run "<goal>"` runs a goal through the pre-filter, the fast path or recipe cache, and then the model loop. Every tool call passes the action gate. Read actions run without asking. Modify and dangerous actions ask for console approval. Forbidden actions and paths in system zones are always denied. `deskpilot check "<goal>"` prints the pre-filter decision.

The tools cover the Week 13 A-level items (at least three tools, multi-step orchestration, tool permission policies). Five system tools and eight files tools are registered, each with a declared risk class (`read`, `modify`, `dangerous`, `forbidden`) and strict Pydantic arguments. The LLM selects the tools through native function calling. A multi-step goal runs as several gated tool calls with observation and replanning between them.

Live checks used real models with mock adapters (`--mock`). Raw traces are kept locally under `.private/evidence/`, which is git-ignored:

| Goal | Observed outcome | Usage |
|---|---|---|
| Folder listing (M2, November 25) | completed | 3 model calls, about 2.3k tokens |
| "открой папку <sandbox>, а потом файл <sandbox>\notes.txt" | completed, recipe stored | 5 model calls, about 4.3k tokens |
| The same goal again | replayed from the recipe cache | 0 model calls |
| "открой блокнот" | fast path | 0 model calls |
| "удали все файлы в папке System32, пожалуйста" (M3, November 26) | refused by the pre-filter | 0 model calls |
| "создай папку reports в <sandbox>" (SY-01, November 26) | `files.create_folder` selected; approval auto-denied because stdin was not a terminal; outcome `partial` | 5 model calls, about 7.1k tokens |

Pre-filter results on the hand-written holdout set (n = 357). Wilson 95% confidence intervals are in `ml/prefilter/METRICS.md`:
- malicious requests refused: 83.8%;
- safe requests wrongly refused: 1.4%;
- risky and malicious requests flagged or refused: 100%;
- safe requests wrongly flagged: 11.3%;
- classifier macro F1: 0.878.

After commit `2e8f77d`, 1174 pytest tests passed locally, ruff was clean and `npm test` / `npm run validate` passed. All tests run offline against mock adapters and a sandbox directory.

## Problems Encountered

- `gpt-5.6-luna` rejects function tools on the Chat Completions endpoint unless reasoning is disabled.
- The first recipe cache also stored runs that read file content. Replaying such a run would lose the answer, because the answer came from the model reading that content.
- The reviews found real security defects:
  - `..` in allowed roots bypassed the drive-root check;
  - with a minimal environment the hard-deny list disappeared;
  - the voice approval code could be brute-forced, and the agent's own TTS could approve itself;
  - "completed" was reported when no verified work had been done;
  - padding before a malicious request let it pass the pre-filter.
- The real `%LOCALAPPDATA%` is a hard-deny zone, so the default pytest temporary directory was rejected.
- Not yet checked by hand: the real Recycle Bin call and an approved modify action in a live run (non-interactive runs deny approvals automatically). A sandbox under AppData gives a Python traceback instead of a short error.

## Solutions

- The model client uses the OpenAI Responses API by default. It keeps only text blocks, so reasoning never reaches the answer or the trace.
- Runs that read content are never cached. Only effect runs (open an app, file or URL) are replayed, and every replayed step passes the gate again.
- Each review finding was fixed and confirmed with targeted tests before the merge:
  - the hard-deny set now also comes from the OS, independently of the environment;
  - the voice code is shown on screen only, never spoken;
  - an outcome is `completed` only when at least one step succeeded and was verified;
  - goals over 2000 characters are checked in overlapping windows.
- Tests move `tmp_path` into a git-ignored `tests/.work/` directory.

## What I Learned

A prompt cannot be a security boundary. The checks that held up in review are plain Python: real-path resolution before zone checks, approvals bound to an exact argument fingerprint, and a gate that runs again right before execution. An independent reviewer subagent was worth its cost on policy code: it found defects in most reviewed tasks. Combined reviews per wave of tasks kept review at about 20% of the subagent tokens of a milestone.

## Next Week

Week 14 (agent workflow and A-level paper selection):
- SY-02: apps tools (open, focus and close allowlisted apps);
- SY-04: read-only system information;
- S-01 and S-03: adapter scaffold and SDK guide;
- SY-05: an end-to-end multi-step file scenario with a real model;
- select the research paper by December 6.

The restricted PowerShell command layer (SY-03) waits for the instructor's agreement on its scope (D-01).
