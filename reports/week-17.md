# Semester Week 17 Progress Report

## Completed Work

On December 21, 2026, I integrated the Windows routing, approval and verification changes from the preceding development sessions. I reviewed the desktop results and prepared the [final report](final-report.md), [demo guide](../docs/DEMO.md) and [PACE presentation](pace-defense.pptx). Claude Code, Codex and AI subagents assisted with development, review, tests and documentation.

## Important Commits

[6b0547e6ab2a30cdd2ca5d26ef6bae28182585c9](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/6b0547e6ab2a30cdd2ca5d26ef6bae28182585c9) contains the integrated DeskPilot code and regression tests. The delivery commit also includes the reports and evidence.

## Current Functionality

DeskPilot accepts spoken and typed goals. It can route simple requests locally, delegate multi-step tasks to the model and check actions in Python. In the [desktop retest](../evaluation/results/2026-12-21-desktop/summary.md), six matched requests took 22.06 seconds in total compared with 66.88 seconds previously. Model usage fell from 52,631 to 11,033 tokens and confirmation prompts from three to two.

## Problems Encountered

Steam launch and focus remained partial. The Paint run recorded five takeover events. A missing Notepad window required recovery. The model evaluation used an earlier build, so its scores cannot establish performance of the final code.

## Solutions

I separated controlled trials from physical desktop results, documented recovery and retained incomplete outcomes. The file requests used the local route and the declined deletion did not proceed. See the [test record](../docs/TEST_RESULTS.md) and [guardrail evidence](../docs/DEFENSE_EVIDENCE.md).

## What I Learned

An action returning successfully does not establish that the user’s goal was met. Checking the resulting window or file and comparing matched tasks made the limits of the speed measurements clear.

## Next Week

This is the final reporting window. The remaining student steps are to rehearse, demonstrate the agent, present the paper and submit the fork URL with the exact delivery commit hash.
