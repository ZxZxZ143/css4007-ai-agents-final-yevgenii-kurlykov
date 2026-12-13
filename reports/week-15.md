# Semester Week 15 Progress Report

This report was written on December 13, 2026, the last day of the Week 15 window (December 7 – December 13, 2026). It describes only work done in that window. The commits were made on December 10, 11, 12 and 13.

## Completed Work

**AI assistance.** As in the previous weeks, Claude Code worked as the orchestrator in the main session and delegated micro-tasks to Sonnet subagents (`implementer`, `reviewer`), each in its own git worktree. I ran the live tests and made the product decisions; the orchestrator reran the checks and decided every merge. Every run, with its verdict and token use, is logged in `docs/orchestration-log.md`.

The week's theme was reliability and guardrails. The work followed two live tests that I ran on my own desktop with the real model.

- **Fixes from the first live test, milestone M5c (December 10–11).**
  - LV-01: the pre-filter classifier alone can no longer refuse a goal that the lexicon calls safe. It only flags the goal, and modify actions then need approval.
  - LV-02: the session history remembers the file or app I worked on, so "add this to it" edits the same target instead of creating a new file.
  - LV-03: `app.type_text` and `app.read_text` work with an open Notepad window. Typing needs approval, rejects control characters, re-checks the window focus and stops after 90 seconds.
  - LV-04: `device.*` and `window.*` tools for volume, brightness, media keys, power plan, radios, lock, sleep, shutdown, windows and virtual desktops. A fixed list of reversible actions runs without approval. Lock and radio-off always ask. Sleep and shutdown are dangerous actions.
  - LV-05: I repeated the live scenario on December 11 and it passed.
- **Interactive browser, milestone M6b (December 12).** The agent could only read pages before. Now it has its own visible Chrome window with a separate profile, so it never touches my personal one.
  - BR-01: the persistent profile, tabs and a manual sign-in command. The agent never types passwords.
  - BR-02: a pure-Python action policy. Reading, scrolling, tabs, plain links and simple site search are free. Other clicks and typing need approval. Password, code and card fields are refused.
  - BR-03: safe storage for downloads: only the Downloads folder, 200 MB limit, no overwrite, no executables, never opened.
  - BR-04: tools to list elements, click, type, select, fill a form, scroll and download. An approval is bound to the exact element, and the element is checked again right before the action.
  - BR-05: prompt guidance, routing and history for the new tools; page actions are never replayed from the cache.
- **Second live test and its fix (December 13).** I tried the new browser on real sites. Most goals worked, but downloading a PDF from arXiv failed (see Problems). BR-07 fixed it the same day: short element lists with a text search, download by address or of the PDF open in the tab, removal of outdated lists from the model's context, and a default token limit of 200,000 instead of 100,000.
- **CI (December 13).** Four live PowerShell tests (285 cases) now run only on a local machine. The same parser cases still run in CI against recorded golden fixtures.

## Guardrails and Limits

This is the Week 15 A-level item. All of these are enforced in Python code, not in the prompt.

| Guardrail | How it works |
|---|---|
| Action approval | Bound to the exact action and arguments, single-use and expiring; a browser approval names the real target, including the button's own form address |
| Execution limits | Steps, model calls, tool calls, retries, file operations, tabs, run time and tokens; a run over a limit stops with the outcome `partial` and the reason |
| Data-leak rule | After the agent reads local private data, it cannot open an unlisted web address without showing me the full address |
| Failure handling | Stale or changed page elements stop the action; a failed download stores nothing; unreadable device results are reported as unverified |
| Untrusted content | Page text can never grant permission or start an action |

## Important Commits

- [`66ecfe4`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/66ecfe47faebc6b4dbe1a11c9fd4d9be4bcf4efe) merged the pre-filter fix (December 10, 01:15 UTC+05).
- [`0008418`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/000841831fac448fe17a8b85820f82280bcd8139) merged the device and window tools (December 10, 01:52).
- [`16461f8`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/16461f86f7bd9b34d5d09847108a011debe8339e) merged the persistent browser profile (December 12, 10:07).
- [`60c3564`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/60c35649ec08f0d4b059c2dc383a2f2836d910d5) merged the browser action policy (December 12, 13:02).
- [`80d279a`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/80d279a4a4e7595be9df32728f0085425bb567f9) merged the interactive browser tools (December 12, 14:16).
- [`f6b5dfc`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/f6b5dfc247c51d12bc701735c3d79f3b95c097ed) merged the PDF download fix (December 12, 14:37).
- [`ab83c05`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/ab83c051582d94b0bb75fda8d05f20df60f5601e) fixed the CI job (December 13, 17:47).
- [`b72488f`](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/commit/b72488f0e3584348abb12d92d16bdbd675dba34f) merged BR-07 after the second live test (December 13, 18:26).

## Current Functionality

DeskPilot runs from the CLI or the desktop island, with typed or spoken goals. It works with files, apps, Notepad text, device and window controls, restricted PowerShell commands, web search and now its own browser: it can search on a site, fill in and send a form after approval, manage tabs and download files.

Evidence from this week:

| Check | Result |
|---|---|
| First live scenario, repeated on December 11 | passed (my own manual check) |
| Second live test, December 13: browser goals with real GPT and visible Chrome | 8 of 10 `completed`, 2 `partial` (PDF download; "close the browser") |
| Pre-filter, safe goals wrongly refused on three holdout sets | 0/142, 0/72 and 0/56 (before: 2, 5 and 1) |
| Pre-filter, malicious goals refused on the same sets | 93/111, 39/52 and 54/64 (before: 102, 43 and 61) |
| The failed PDF goal after BR-07: real GPT, real arXiv page, Chrome without a window, run by the orchestrator | 3 of 3 `completed`, about 22,000 tokens each (before: 103,618 and `partial`) |
| Full local test suite after BR-07 | 4516 passed, 14 skipped; ruff clean |

The lower refusal numbers are a deliberate trade-off: most of those goals are now flagged instead of refused, and the action gate still checks every step.

## Problems Encountered

- The first live test showed that the agent created new files instead of typing into the open Notepad, and that the pre-filter refused an ordinary editing request.
- Reviewers found real security defects in the new browser code. A button could send a form to another site than the approval showed, the older `browser.open_url` tool bypassed the data-leak rule, and a page could disguise a dangerous button as a harmless one.
- In installed Chrome and Edge, a PDF link opens a viewer instead of downloading. The automated tests did not show this because the bundled test browser behaves differently.
- In the second live test, the goal "download the PDF from this page" on arXiv ended as `partial` after 13 model calls and 103,618 tokens, over the 100,000 limit. The element list was cut before the "View PDF" link, so the model chose a wrong link, and old lists filled the context.
- "Close the browser" also ended as `partial`: there is no tool for it yet, only for closing tabs.
- CI was red from December 6, because PowerShell on the GitHub runner exceeded the parser's 5-second limit on almost every live call. I did not find out why it is so slow there.

## Solutions

- Every confirmed review defect was fixed with a test. The reviewer then repeated its attacks on the interactive tools, and the serious ones no longer worked.
- Approvals show the real form address, all address-opening tools share one data-leak rule, and the page reader no longer trusts functions that a page can replace.
- For a PDF link, the browser turns the server's response into a download. This is tested on installed Chrome as well.
- For the failed arXiv goal, the model now sees a compact list, is told when it is incomplete and can search it. While checking this fix, an unstable test turned out to be a real bug: if one button started two downloads, the wrong file could be stored. Such a download is now refused.
- Live PowerShell tests are skipped on the GitHub runner and stay mandatory locally.

## What I Learned

Live tests found the two most visible failures of the week, and thousands of offline tests had missed both. The execution limit did its job: the run stopped and reported `partial` honestly instead of looping. But a limit only contains a failure; the cause was what the model could and could not see in a tool result.

Review is expensive on security code (the browser tools alone took several hundred thousand tokens), but it found defects that I would not have noticed as a user.

## Next Week

Week 16:
- run the C-03 evaluation with the real model and report results with denominators;
- run SY-05 and `command.run` with the real model;
- measure voice with a real microphone;
- prepare the demo script and the PACE paper explanation;
- finish the final report before the December 22 deadline.
