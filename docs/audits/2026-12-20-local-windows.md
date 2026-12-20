# Local Windows requests, December 20

## Recorded session before S1–S9

Eight commands took 104.967 seconds from request start to run finish, including waits. They used 54,831 tokens in 15 model calls and required four approvals. Five completed, one failed and two had unverified outcomes.

| Request | Seconds | Tokens | Approvals | Outcome |
|---|---:|---:|---:|---|
| Minimize the active window, first attempt | 0.131 | 0 | 0 | Unsupported |
| Minimize the active window, second attempt | 0.170 | 0 | 0 | Completed |
| Maximize ChatGPT | 45.333 | 39,912 | 2 | Unverified |
| Volume 40 | 0.052 | 0 | 0 | Completed |
| Brightness 60 | 2.153 | 0 | 0 | Completed |
| Brightness 100 | 1.819 | 0 | 0 | Completed |
| Open Steam, transcribed as «открой стиму» | 32.022 | 7,475 | 1 | Completed |
| Open Discord | 23.287 | 7,444 | 1 | Unverified |

The first failed minimize has no diagnostic beyond unsupported. A previous startup also lost the foreground observer when a parent process exited. The recorded failure cannot be attributed to that startup exception with certainty.

## Checks after S1–S9

Run `.venv\Scripts\python.exe evaluation/swift_latency.py --repeats 3` on Windows. The command runs the recorded text through the graph and mock adapters. Each case must complete with one verified action and no model calls. The two minimize cases remain separate. The program prints per-case medians, prompt counts and model calls.

Across three repeats all 24 actions verified. There were zero model calls. The six window and device cases used zero prompts. Each mock application launch required one approval because mock catalogs have no trusted Windows publisher proof. Synthetic timing includes graph overhead and excludes real device and application latency. This experiment does not measure speech recognition or reproduce live focus changes.

With the actual catalog and recorded goals, the real gate returned `trusted_app_launch` for Steam and Discord. No user applications were launched or focused for this check. Both running helper paths passed the separate identity check. Catalog preparation and signature checks were still material. One probe during the parallel suite took 3.87 s and 2.83 s respectively for Steam, 1.37 s and 1.58 s for Discord. These durations are load dependent and omit dispatch.

## Remaining manual evidence

Restart the UI with voice enabled. Test minimize immediately after opening the island and after leaving it idle. Check a named ChatGPT maximize, volume, brightness and direct Steam and Discord requests with the apps running and closed. Record actual window state and the gate decision. Compare `gate_ms`, `execution_ms`, `launch_timings`, model calls and user wait times. Keep unsuccessful runs in the sample. A custom caption, multiple matching windows or an updater shortcut may still need confirmation or be refused.

## Test reconciliation

The grouped suite and reruns cover 7,694 distinct passing Python cases. Five cases skipped because short file names are disabled or the browser does not support the tested behavior. The manual physical pointer scenario was excluded. Live model and search smoke tests passed. Node passed 10/10. Validation and Ruff passed. No commit or CI run was produced.

The first parallel run exposed two fixture races. The idle-browser guard test now finishes its blocked-image callback before leaving the page. The second voice start test waits for an in-progress fake read and releases it in a finally block. The large UI Automation snapshot and one PowerShell parser case exceeded their deadlines during concurrent runs. Both passed separately with the same limits. The repeated snapshot read 400 elements in 3.688 seconds. The password check remains mandatory.

Local JUnit data and the three-repeat JSON report are under `.private/swift-results/`. Count by exact class and case name, replacing earlier failures with the focused rerun result. The live search test supersedes its offline skip.
