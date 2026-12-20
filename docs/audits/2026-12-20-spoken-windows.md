# Spoken commands and Windows interaction · December 20, 2026

The [user session](2026-12-20-windows-speed.md) exposed missed voice routes, catalog expansion and repeated UIA reads. We ran the same scripted scenarios three times on the local pre-change tree and three times after integration. Call counts and outcomes were stable across repeats.

| Scenario | Before | After | Median mock wall time in ms |
|---|---:|---:|---:|
| «Установи яркость на шестьдесят» | 3 model calls | 0 | 100.45 → 77.58 |
| «Установи громкость на тридцать и верни яркость на сто» | 4 model calls | 0 | 126.11 → 54.20 |
| Expand from app tools | 72 schemas | 20 | 133.92 → 140.28 |
| Read controls then filter after 3 simulated seconds | 2 snapshots | 1 | 2.46 → 3.04 |

Both device runs completed with every requested step verified. The prior live traces used 6,566 and 9,582 tokens. The new scripted routes did not contact a model. The catalog case exercised tool binding only. Its mock launch remained unverified and recorded no successful step. The last schema payload fell from 35,335 to 11,779 UTF-8 bytes, a 66.7% reduction. Serialized bytes do not measure billed tokens. Both listing requests succeeded. With a cheap fake backend the extra checks cost more than the scan they saved.

Use a new process per checkout with its absolute src directory on PYTHONPATH. Run `python -X utf8 evaluation/pulse_latency.py` from the project root using the project environment. Check the reported checkout path. Local run records are in `.private/pulse-results/before.json` and `after.json`.

The benchmark excludes microphone recognition, network latency, actual approval time and real Steam behavior. Repeat the same spoken goals and the same Steam target after restarting the UI for live timing and token comparisons. Keep the starting window state and permission mode consistent.

## Test evidence

The initial three Python groups covered all 153 modules. A nested scaffold test encountered a missing scratch directory during concurrent collection. All 52 scaffold tests passed separately. Two evaluation fixtures reused a volume goal that now completes before their scripted tasks run. Separate synthetic goals preserve those mock isolation assertions. The real volume test checks the verified action and zero model calls. All 55 evaluation tests passed on rerun.

Matching exact case-sensitive IDs across initial runs, reruns, Windows and API suites yielded 7,601 passes and five skips. Three browser cases and two Windows short-name cases were skipped. The separate manual physical pointer check was not run. The automated modal test passed twice while Windows reported COM 0x8001010D in ElementFromPointBuildCache. Its cause remains open. Evidence is under `.private/pulse-results/`. Node passed ten tests. Course validation, Ruff and formatting passed.

## December 20 manual runs before the confirmation changes

Six requests after the 19:09 restart used 74,949 model tokens in 141.69 seconds, including user response time. There was no Discord request in this sample. The measurements below predate §35.

| Request | Earlier seconds / tokens | Latest seconds / tokens | Latest result |
|---|---|---|---|
| Brightness 60 | 15.900 / 6,566 | 6.613 / 0 | Completed, including 3.76 s waiting for approval |
| Brightness 100 and volume 60 | No exact match | 16.474 / 9,381 | Completed via four model calls |
| Minimize, two exact requests | No exact match | 4.932 and 24.001 / 0 each | Both failed after approval |
| Minimize, truncated transcript | No exact match | 9.355 / 6,679 | Failed without approval |
| Steam game search | 203.096 / 219,777 | 80.315 / 58,889 | Both searches unverified, different wording |

Steam used 12 model calls instead of 25. Four approval waits took 13.61 seconds, compared with nine waits taking 70.86 seconds. These are observations from individual runs. They do not isolate model latency, the time a person spent answering or differences in search goals.

After §35, the Windows foreground hook registered and stopped successfully. Read-only catalog checks accepted the installed Steam, Google Chrome and Microsoft Edge and required approval for Discord. No application was started by these checks. A live minimize and end-to-end launch are still pending.
