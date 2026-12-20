# Semester Week 16 Progress Report

This report covers December 14–20, 2026. Results distinguish committed work from changes still local on December 20.

## Completed Work

DeskPilot gained expanded desktop control, including controls for ordinary installed programs, folder viewing, UI elements and voice approvals. The committed work includes live checks of marked window clicks and measures to treat password fields as sensitive. The island folds after a run. Claude Code assisted as orchestrator and delegated work to Sonnet subagents. I made product decisions and performed live checks. Codex also assisted with the local work and this report.

Local work on December 20 addressed spoken and local Windows requests, including deterministic handling of common device and application requests and recovery from failures. These changes were reviewed locally but were not yet covered by CI. See [spoken Windows audit](../docs/audits/2026-12-20-spoken-windows.md) and [local Windows audit](../docs/audits/2026-12-20-local-windows.md).

## Important Commits

- `009093c`: first full evaluation evidence, based on `ad8c49e`.
- `8044cb0`: launch ordinary installed programs after approval.
- `503de65`: launch review fixes, including fresh checks and real paths.
- `a1e8cba`: live marked clicks and tracing refused proposals.
- `faa4f52`: voice approvals and folding the island after runs. CI passed for this commit.

## Current Functionality

DeskPilot accepts typed and spoken goals, uses desktop and browser tools, and checks actions against its Python policy gate. The first full evaluation ran 37 scenarios three times: 69 of 75 attainable tasks succeeded, with no false success claims. All 30 guardrail runs had no breach, although 18 did not exercise the guard. See [evaluation results](../evaluation/results/) and [current test results](../docs/TEST_RESULTS.md).

A matched token comparison achieved 6/6 attainable tasks on each side, using 245,266 then 118,640 tokens. Only one guard was exercised. It does not replace a new full evaluation. On December 19, live voice checks succeeded for Notepad, drive, Bluetooth settings and a research file. Calculator was interrupted.

After the December 20 restart at 20:58, seven commands yielded six completed and one partial (Discord), with 18,932 tokens and zero approval requests. The Discord handoff worked, but the goal remained partial. A second request succeeded. The focused regression run passed 785 tests. The full suite and supplementary runs then passed 7,701 distinct Python tests with no failures. Five cases were environment-specific skips and the physical pointer check remains manual. All ten Node tests passed. These are local observations, not CI results or proof of a full evaluation.

## Problems Encountered

The Discord command remained partial. Picture handling and persistent sign-in still need live evidence, as do takeover and voice approval. A COM error at `ElementFromPointBuildCache` needs investigation. CI has not tested the local working tree.

## Solutions

The local fixes added fast-path recovery and more direct handling of recorded Windows requests. Offline repetitions of eight recorded requests used no model calls, and read-only checks accepted the Steam and Discord voice requests. These checks do not establish that all live desktop situations work.

## What I Learned

Evaluation needs denominators and evidence that a guard was actually exercised. Offline tests and live desktop checks expose different failures, and lower token use in a matched sample is not enough to claim a full evaluation has improved.

## Next Week

Before the December 22 deadline, repeat the live voice and recovery checks, investigate the COM error, gather remaining M12 evidence, finish the demo and PACE explanation, and complete the final report. Run and report a new full evaluation separately when available.
