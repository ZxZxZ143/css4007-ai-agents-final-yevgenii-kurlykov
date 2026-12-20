# DeskPilot Windows latency audit · 20 December 2026

Of 81 local run IDs, six used desktop.* on December 17 and 19 UTC. These historical traces predate the latest speech and per-request approval changes. Different tasks and outcomes limit comparisons. No new model requests were made.

| Run prefix | Application | Seconds | Model calls | Model s | Approval s | Remaining s | Outcome |
|---|---|---:|---:|---:|---:|---:|---|
| 3e08af16 | Discord | 20.92 | 4 | 14.78 | 5.02 | 1.12 | completed |
| cacca251 | Discord | 84.84 | 19 | 67.01 | 4.31 | 13.52 | partial, token limit |
| 09a080ed | Discord | 119.11 | 14 | 48.33 | 29.05 | 41.73 | unverified |
| 5f25e2de | Steam | 229.47 | 34 | 124.96 | 14.62 | 89.90 | partial, token limit |
| 59fdd780 | Calculator | 170.15 | 36 | 110.08 | 41.84 | 18.23 | partial, user stop |
| 3d888a2f | Settings | 34.80 | 8 | 22.48 | 7.01 | 5.30 | completed |

Measure run_started through run_finished, excluding surrounding voice input/output. Pair model_call with model_result and approval_requested with approval_resolved at user_decision by approval_id. Approval occurs inside tool intervals. Subtract it once. One Calculator action lacked a result. Of 659.3 s, model calls occupied 387.6 s (58.8%, 115 calls, median 3.07 s), 21 decisions took 101.9 s (15.4%) and 169.8 s remained for dispatch, application startup, Windows automation, verification and other waits. Manual takeover can block inside dispatch (desktop_runtime.py, takeover_error). Its contribution is unknown.

## Where the time went

- Discord and Steam took 454.3 s combined. Of 14 desktop.click proposals, seven reached tool_call. All seven returned errors, five not_found and two transient. A tool record alone cannot establish physical input. One other proposal had invalid arguments. The traces do not establish why six others never reached tool_call.
- Across those four runs, model turns proposing 15 desktop.look and 14 desktop.click calls took 116.9 s. Associated tool intervals excluding approval took 23.4 and 71.3 s respectively. Together they account for 46.6% of elapsed time. Some observation and decision time is essential. In cacca251 six look/click proposal cycles spanned 51.7 s without a click call (model_call sequence 32 to the start of model_call sequence 91).
- Steam requested desktop.elements 12 times. Model turns proposing those reads took 38.0 s and tool intervals took 10.9 s. Calculator spent about 36.7 s on six C/CE approval waits. Recheck with the current optional window-scoped button permission.
- Separate Windows example outside the six runs, 4d07 on December 20. Brightness took 20.09 s including three model calls (15.40 s, one escalation) and about 3.88 s in the device tool.
- Four own-window UIA tests passed in 11.70 s with `.venv\Scripts\python.exe -m pytest tests/test_desktop_uia.py -m live -s -q -p no:cacheprovider`. Single snapshot samples took 0.547 s for 10 controls and 3.688 s for 400 returned controls in a 450-control fixture. Real application costs vary.

## Proposed order

1. Record proposal rejection causes, takeover time, UIA traversal, capture, settle and verification separately. In agent/graph.py, _note_desktop counts unchanged views after successful actions. Track failed or rejected attempts at the same target in an unchanged window across fresh mark IDs too. After two failures try a fresh UIA lookup, a permitted shortcut or a focused user question. Reset when the target or relevant state changes.
2. Reduce model turns. Return compact actionable controls with fresh references from the existing post-action read in adapters/desktop_runtime.py. Automate unambiguous window matching and inspection with a policy check at every step. Never replay stale marks or coordinates. Five fewer turns at the observed median represent about 15 s before replacement work.
3. Add strict routes in router.py for clear absolute brightness and volume requests, then unambiguous window commands. Reuse validated tools, approvals and read-back. Keep ambiguous requests on the agent path.
4. Profile UIA on large windows. desktop.elements filters after enumeration in adapters/desktop_tools.py. Try targeted queries with a bounded full scan fallback. Preserve password checks around capture, foreground validation and adaptive waits.

Compare the current build and each change with at least three matched repeats per goal, identical initial window state and permission mode. Separate cold launch from warm interaction. Report verified success, elapsed time with and without approval, model calls, repeated views and failure counts. Early stops alone cannot qualify as a speedup.
