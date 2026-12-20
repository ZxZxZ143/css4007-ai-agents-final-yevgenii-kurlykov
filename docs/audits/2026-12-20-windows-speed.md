# Windows speed follow-up · December 20, 2026

The [historical audit](2026-12-20-performance.md) identified repeated picture attempts and model turn overhead. The comparison below exercises the same scripted decisions on the local pre-change snapshot and the integrated W1–W7 tree. Both include the earlier uncommitted DeskPilot changes. Each scenario ran three times per version in separate checkout processes, baseline first. The call counts and outcomes were constant within each scenario.

| Scenario | Model calls before → after | Median offline ms before → after | Result |
|---|---:|---:|---|
| Volume 25% | 3 → 0 | 150 → 55 | Verified completion both times |
| Brightness 60% | 3 → 0 | 165 → 47 | Verified completion both times |
| Two-button wizard | 8 → 7 | 537 → 328 | 6 → 5 desktop calls. Both invoked Finish once. Both remained unverified |
| Repeated invalid picture click | 13 → 12 | 522 → 475 | Four invalid proposals on both sides. Prior run accepted scripted success. New run gave feedback and stopped partial with no_visible_change |
| Mock UIA snapshot | — | 20.7 → 11.2 | 450 nodes, 400 returned. Conversion calls fell from 850 to 450 |

Use the project virtual environment from the repository root. Set `PYTHONPATH` to the selected checkout's absolute `src` directory and run `python evaluation/windows_latency.py` in a new process per version. The harness loads test fixtures from the selected checkout. Confirm the reported checkout before comparing. Local records are in `.private/speed-results/before.json` and `after.json`.

The model, approvals, device and UI backends are scripted. Setup varies by scenario. These small timing samples are sensitive to local load. The reliable comparisons are operation counts, observed effects and reported outcomes. Stopping a failed loop does not count as completing a task. The UIA conversion change leaves COM traversal intact.

## Native Windows check

The real UIA large-window test creates its own 450-control fixture and checks the password field among the 400 returned elements. One additional sample on the integrated tree timed out during concurrent suite execution. The timeout occurred in the backend read before draft conversion. No timeout was increased. In three sequential, alternating pairs without other suites running, the original samples were 3.312, 3.094 and 3.797 s. The revised samples were 3.500, 2.829 and 3.266 s. All six passed. The median moved from 3.312 to 3.266 s, well within observed variation. No substantial native speedup is established.

## Verification

The first full Python run had 7,445 passes, two failures, 99 skips and ten deselections. Both failures came from assuming that a scripted idle model means no action ran. The negative control now isolates the idle model. A separate test verifies the real mute route through its trace. All 55 evaluation tests passed on rerun.

Combining full, Chromium, UI, evaluation, device and API results by exact case-sensitive test ID gives 7,550 passes and six skips. Three depend on browser behavior, two on Windows 8.3 names and one moves the real pointer manually. Local XML evidence is in `.private/speed-results/`. Node passed 10 tests. Course validation and Ruff checks passed.

For an end-to-end check, repeat the same goal at least three times from a matching initial state in Discord and Steam. Compare verified outcomes, model turns, elapsed seconds, approval time and tool errors. Record cold starts separately. The new trace durations include nested UIA work inside verification. Preserve the original user consent and window scope for each run.

## User session after restart at 13:11 UTC

Seven runs after 4d07d559 took 297.875 s from individual run starts to finishes, including 136.801 s in 45 model calls. Input plus output was 266,269 tokens including 186,977 cached input tokens. Five runs completed, two were unverified. No Discord run was recorded. Every run used the model.

| Trace | Request class | Seconds | Calls | Tokens | Outcome |
|---|---|---:|---:|---:|---|
| 31a91e7d | Brightness | 15.900 | 3 | 6,566 | completed |
| 430245e9 | Brightness then volume | 13.277 | 4 | 9,364 | completed |
| 762c1526 | Volume then brightness | 14.277 | 4 | 9,582 | completed |
| 7b5235ed | Minimize, recognition mismatch | 9.191 | 3 | 6,558 | completed |
| 03e19a77 | Restore, no target app passed | 10.769 | 3 | 6,625 | unverified |
| c618ea8b | Launch Steam | 31.365 | 3 | 7,797 | completed |
| 090226cd | Steam navigation | 203.096 | 25 | 219,777 | unverified |

Only approximate comparisons are possible. Brightness 4d07d559 took 20.087 s and 6,499 tokens at a different level. The earlier Steam search 5f25e2de took 229.471 s and 409,712 tokens and ended partial. The newer task had a different target. Model wait fell from 124.96 to 75.16 s. Approval time rose from 14.62 to 70.86 s plus a separate 13.50 s clarification. Eleven turns proposing element listings used 110,610 tokens. After request_tools, 21 calls included 73–74 tools each. Their 209,602 tokens include all context and replies. The two Steam launches took 18.27 and 18.03 s inside tool intervals after removing approval. Profile catalog refresh, launch and verification separately.
