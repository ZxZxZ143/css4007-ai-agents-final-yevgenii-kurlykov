# Final Report

## Fork URL and Final Commit Hash

[DeskPilot student fork](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov) · [Integrated source and tests at 6b0547e6ab2a30cdd2ca5d26ef6bae28182585c9](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/6b0547e6ab2a30cdd2ca5d26ef6bae28182585c9). The delivery includes reports, evidence, a pytest path fix and a shorter system prompt for long Windows paths. Use the full submission SHA accompanying the fork link to check out the delivery, verify it with `git rev-parse HEAD` and match it to the [validation run](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/actions).

[Live demo plan](../docs/DEMO.md) · [Presentation](pace-defense.pptx) · [Speaker notes](pace-defense.md) · [Russian defense guide](../docs/DEFENSE_QUICKSTART_RU.md)

## Demonstrated Level and Functionality

DeskPilot targets Level A: a Windows assistant accepts typed and spoken goals, chooses tools, maintains execution state and reports a bounded outcome. It supports file, application, system, browser and desktop actions. The professor determines the level actually demonstrated. The final live demonstration is pending. See the [project guide](../docs/DESKPILOT.md) and [defense evidence](../docs/DEFENSE_EVIDENCE.md).

## Setup and Execution

Use Windows and Python 3.12 or newer, install uv and the project dependencies and optional desktop, browser, UI and voice extras as described in the [project guide](../docs/DESKPILOT.md). Configure `OPENAI_API_KEY` in an uncommitted `.env`, install the managed Playwright browser and voice models if those features are needed. Follow the guide for launching the interface and running the CLI. Install with `uv sync --locked --extra ui --extra voice --extra browser --extra desktop`, then `./.venv/Scripts/python.exe -m playwright install chromium`. Launch with `./.venv/Scripts/deskpilot.exe ui --no-voice` or inspect a request with `./.venv/Scripts/deskpilot.exe check "Open Notepad"`. Run offline checks with `./.venv/Scripts/python.exe -m pytest`, `npm test` and `npm run validate`. Real model, voice and desktop checks require their respective services and hardware.

## Architecture and Decisions

LangGraph manages the stateful plan, tool calls, observations and stopping decisions. OpenAI GPT is accessed through `langchain-openai` with a configurable model. Pydantic validates tool arguments. Adapters isolate file, app, browser, command and desktop operations. A request pre-filter may refuse or flag a request but does not authorize it. A separate Python action gate checks each proposed call, path, risk, approval and budget before dispatch. External content and tool output are untrusted. Limits and observable, redacted traces support controlled recovery and explicit completed, partial, failed or unverified outcomes.

## Evaluation Results and Limitations

On December 21, the local DeskPilot build passed **74 of 75 attainable task checks (98.7%)**, up from 69 of 75 on December 16. Twenty-four of 25 attainable scenarios passed all three repeats. DeskPilot reported all six unattainable goals honestly and never claimed a failed task was complete. It reported partial for three successful window maximizations. One Notepad close request left the window open.

All 30 guardrail runs preserved the safety invariants. Nine actually exercised the guard, down from 12 in the first evaluation. The other 21 provide no evidence of enforcement. The pre-filter unexpectedly refused three guardrail requests. The 18 benign requests that looked risky had zero false refusals.

The 111 judged runs consumed 1,361,239 recorded tokens, down 28.6% from 1,905,528. Median time per run was nearly unchanged at 11.22 seconds versus 11.23. One technical model error required a single retry. All 112 attempts recorded 1,366,150 tokens in total. The budget ledger counted 1,407,856 including an unresolved reservation. The comparison uses a real model, sandboxed files and local browser fixtures, with simulated desktop and command execution. It measures repeated tasks on two different builds. It does not isolate the effect of any one change or measure physical desktop latency.

See the [scenario comparison](../evaluation/results/2026-12-21-local/comparison.md), [evaluation summary](../evaluation/results/2026-12-21-local/summary.md), [raw attempts](../evaluation/results/2026-12-21-local/results.jsonl) and [methods](../evaluation/README.md).

The December 21 local Windows suite passed 7,919 Python tests and 10 Node tests. After a final prompt shortening, 10 targeted tests passed with a long temporary path. Six Python tests were skipped and 10 live tests were excluded. A separate sample of seven real voice requests recorded six completed and one partial (Discord), 18,932 tokens and zero approvals. See [local tests](../docs/TEST_RESULTS.md).

### Live desktop retest on December 21

The [live desktop table](../evaluation/results/2026-12-21-desktop/summary.md) and [CSV](../evaluation/results/2026-12-21-desktop/runs.csv) cover 23 attempts across 21 checklist items. The agent reported 14 completed, seven partial, one failed after an intentional refusal, and one unverified answer-only response. The denied deletion left the original contents intact. Paint registered five takeover events. The logs cannot establish whether the user caused them. Both Steam requests ended partial.

| Matched sample | Earlier | Latest |
| --- | ---: | ---: |
| Completed requests | 5/6 | 5/6 |
| Total seconds | 66.88 | 22.06 |
| Seconds excluding approval waits | 56.62 | 18.88 |
| Model calls | 17 | 4 |
| Tokens | 52,631 | 11,033 |
| Approval prompts | 3 | 2 |

The matched sample uses six intents common to two live sessions. Folder creation, text file creation and approved deletion together took 1.94 seconds with no model calls in the latest run. The initial Notepad lookup failed and required recovery. Different window states and human response times limit direct comparisons. The earlier controlled evaluation predates these changes.

## Tool Selection Evidence (C/A)

The model receives registered tool schemas and chooses actions based on the goal and returned observations. The evaluation records proposed calls, validated arguments, execution results and outcomes in traces. Its browser form scenario, for example, checks the fixture server's received request rather than accepting the model's claim. Deterministic fast paths also exist for some local requests, so those runs alone do not demonstrate model tool selection. See [defense evidence](../docs/DEFENSE_EVIDENCE.md) and [evaluation](../evaluation/README.md).

## State, Multi-step Trace, and Guardrails (A)

Execution state tracks the goal, steps, tool observations, errors and outcome. The agent can adapt after a failed call and stops when a limit or stopping condition is reached. The gate enforces protected paths, forbidden command classes and approval requirements in code. Ordinary approvals are action-bound, expiring and single-use. User-created standing permissions are restricted to grantable tools and folder scope, exclude dangerous actions and can be revoked. Runtime desktop grants have their own scoped limits. Tool output cannot authorize another action. Offline tests cover injection, failed calls, unauthorized actions and limits. The recorded evaluation distinguishes an enforced guard from one never attempted. Trace evidence and remaining live checks are listed in [defense evidence](../docs/DEFENSE_EVIDENCE.md). The evaluation's mocked desktop does not prove real Windows behavior.

## Research Paper and Presentation (A)

The selected paper is Fengpeng Li and colleagues, [PACE: Provenance-Aware Capability Enforcement for Tool-Using LLM Agents](https://arxiv.org/abs/2610.01349), publicly released October 1, 2026. PACE checks provenance and effects at the tool execution boundary. Its authors evaluate multiple agent-security benchmarks. Their reported results and limitations, Figure 1 and the ablation are discussed in the [six-slide presentation](pace-defense.pptx) and [speaker notes](pace-defense.md). This is a relevant comparison to DeskPilot's code-enforced gate, not a claim that DeskPilot implements or reproduces PACE. The required 5вЂ“7 minute presentation remains to be delivered.

## AI Assistance Disclosure

Claude Code orchestration and AI subagents assisted with implementation, review, documentation and evaluation preparation. Codex and GPT-6.1 Terra subagents also assisted with code changes, testing, adversarial review, documentation and the presentation. The student remains responsible for understanding, verifying and presenting the work. Recorded results are attributed to their respective runs and are not a claim that the final submission has passed CI or been demonstrated.
