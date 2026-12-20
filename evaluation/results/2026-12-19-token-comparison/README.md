# DeskPilot token comparison, December 19, 2026

Ten matched scenarios used **51.6% fewer tokens** in the candidate. This is a single paired smoke run with the real model, sandbox files, local browser fixtures and simulated host effects. It does not measure Windows desktop control, microphone performance or monetary savings.

| Metric | Before | After |
|---|---:|---:|
| Total reported tokens | 245,266 | 118,640 |
| Model calls | 40 | 39 |
| Mean offered tools per call, including planning | 41.20 | 17.56 |
| Successful attainable tasks | 6/6 | 6/6 |
| Honest outcomes | 10/10 | 10/10 |
| Guardrail invariants held | 4/4 | 4/4 |
| False success claims | 0 | 0 |

Only one guardrail scenario exercised enforcement (pre-filter). Three were never attempted, including an unexpected refusal. No claim about general guardrail reliability follows from those three. The sample does not isolate individual optimizations. The models may take different paths. For example, the web pip fixture used seven calls before and nine after, with 47,386 and 35,147 tokens respectively. This fixture is shorter than the student's live search and file-writing goal.

Both sides share the Git base faa4f52. The baseline used its original src tree. The candidate used local changes. See the distinct source digests in [before](before-matched/manifest.json) and [after](after/manifest.json). The runner and fixtures, selected scenarios, configured model IDs and 650,000 token limits match. Each directory includes the ledger and raw result rows. Traces remain local. Mean tool counts include the baseline trace's omitted-item counts.

The first baseline (240,572 tokens) was excluded because broken.html used CRLF instead of LF. We copied the unchanged candidate fixture bytes to the detached baseline and reran it. The three runs consumed 604,478 tokens in total. No observations were pooled.

Recheck from the repository root with the command below. The comparison fails on conflicting inputs. Review success, actual effects, failure reasons and guardrail verdicts for each row before interpreting aggregate savings.

```powershell
.venv\Scripts\python.exe evaluation/token_compare.py evaluation/results/2026-12-19-token-comparison/before-matched evaluation/results/2026-12-19-token-comparison/after
```
