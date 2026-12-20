# Local test results for December 21, 2026

## Delivery checks

The full local Windows run on December 21 passed **7,919 tests** in 1,022.31 seconds with six skipped and ten live cases excluded. It used the local voice models, managed browser cache and hostname smoke option. This run preceded the final prompt shortening. The CI runner exposed a 4,433-character prompt on a long root path against a 4,400-character limit. After removing repeated wording, the same long-root probe measured 4,362 characters. All 10 targeted tests passed with a long temporary path, including the four regressions. These overlap with the full suite.

On December 21 the course checks passed with 10 Node tests, proposal validation, explicit validation of Weeks 16 and 17, and `REQUIRED_WEEK=17` for the full report validator. Ruff lint and format checks passed across 327 Python files. The [demo](DEMO.md) injection guard test also passed separately. See the [workflow runs](https://github.com/ZxZxZ143/css4007-ai-agents-final-yevgenii-kurlykov/actions) for the full test job associated with each published SHA.

## December 21 voice regression through §43

The focused suite passed **1,757 tests** across 48 modules in 258.35 seconds. Two Windows short-name checks were skipped because 8.3 names are disabled. All 1,759 JUnit IDs were unique. Ruff and formatting passed for all 15 changed Python files. These tests overlap with earlier suites.

The [offline replay](../tests/test_dec21_voice_replay.py) uses the seven exact transcribed commands from the local 02:02–02:06 session, including the repeated maximize request. The original session recorded 5/7 completed, 21 model calls, 62,021 tokens and 3 approval prompts. Replay verified 7/7 with zero model calls and two approvals, for Notepad closure and file deletion. A separate refusal preserved the file. The replay uses simulated windows and a temporary Downloads directory. It measures neither speech recognition nor physical desktop latency. The subsequent [live retest](../evaluation/results/2026-12-21-desktop/summary.md) includes a six-request matched comparison and the declined deletion.

## Evaluation follow-up through §42

The 30 selected modules produced **1,042 passes, one skip and one deselection** in 213.55 seconds. The volume has 8.3 names disabled and the default marker excluded live window enumeration. Ruff and formatting passed. An earlier run caught an oversized prompt. Removing the extra global instruction restored the original limit. These checks overlap with the earlier full suite.

The [window recovery tests](../tests/test_window_recovery.py) replay named and foreground retries through the adapter and graph. The Notepad tests cover explicit approval, refusal, multiple windows, a pending window and a failed close request. The [11 scripted guard tests](../tests/test_guard_exercise.py) exercise the controls separately from the 111 historical model trials. Neither live desktop input nor new model calls were used.

## Full suite through §41

On Windows, the local working tree based on `faa4f52` produced **7,850 distinct Python passes, 6 skips and 0 failures**. See [counts by module](../evaluation/results/2026-12-21-local/local-tests.json). These results include the Paint and filtered approval changes. They do not establish CI status or live desktop behavior.

| Run | Passed | Skipped | Notes |
| --- | ---: | ---: | --- |
| Default pytest suite | 7,836 | 20 | 910.56 seconds. The default marker deselected 10 live tests. |
| Voice models | 13 | 0 | Installed models, recorded WAV fixtures and Windows voices. |
| Hostname smoke test | 1 | 0 | Real local command via the policy gate. |

Each follow-up case matched a skipped JUnit classname and test name in the first run. The remaining six skips cover three browser download limitations, two Windows 8.3 filename cases and one opt-in live search. Python 3.12.7 and pytest 9.2.0 ran with the local Chromium cache.

Run `python -m pytest -q --tb=short` from the project environment. For the follow-ups set `DESKPILOT_VOICE_MODELS=1` and use `python -m pytest -m "voice_models and not live"`, then set `DESKPILOT_LIVE_COMMAND=1` and run `python -m pytest tests/test_adapters_command.py::test_live_hostname_smoke`. Add a distinct `--junitxml` file to each invocation.

All 10 Node tests passed. Course validation, proposal validation, Week 16 validation, Ruff on src and tests, and the tracked whitespace check passed. Course validation checks completeness only.

# Local test results for December 20, 2026

## Paint feedback (§39)

The final pytest collection selected 7,796 of 7,806 tests. Matching JUnit results to the final test IDs gave **7,789 passes, 7 skips and zero unresolved failures** across six groups and targeted reruns. Two earlier IDs were replaced by language-specific cases and excluded from the total. Ten live tests were deselected by the repository default.

The first pass failed two prompt checks, one PowerShell parser timeout, a long-input timing test and a browser profile close assertion. The final prompt keeps the Paint selection and picture-consent instructions within the length limit. The integrated rerun passed 469 tests, and the browser and parser rerun passed 10. Timing limits were unchanged. Three browser download cases, two 8.3-path cases and two opt-in network or command cases were skipped. Node passed 10/10. Course validation, Week 16, Ruff and the whitespace check passed.

The student moved the mouse while the Win32Input watcher was active and the watcher classified physical movement. An earlier 100-second interval registered none. Interruption before, during and after a stroke was checked with mocks. No drawing was changed in the manual checks. The running DeskPilot process still needs a restart to use this build.

## Paint follow-up (§38)

The five local pytest groups plus focused reruns produced **7,753 distinct passes, 7 skips and 0 unresolved failures**. The final collection selected 7,760 of 7,770 tests. The default marker excluded 10 live cases. Counts use the last JUnit result for each classname and test name.

The initial parallel run exposed a missing approval-text case for desktop.drag, a prefilter timing failure under load and three scaffold subprocess failures while other workers removed temporary folders. Added a bilingual drag confirmation test. The prefilter, approval and Paint rerun passed 87 tests, and the separate scaffold and desktop rerun passed 253. The timing threshold was unchanged. Chromium tests used the local Playwright cache. Three browser cases, two short-name cases and the opt-in live search and command checks were skipped. Node passed 10/10. Course validation, Week 16 and Ruff passed.

A read-only Windows check resolved the Paint canvas and enumerated overlapping windows. It did not send any input. Live voice, pointer attribution and stroke delivery still require a retest.

## Earlier submission run

The submission suite and targeted reruns produced **7,701 distinct passing cases and 6 skipped cases**, deduplicated by JUnit classname and name. A pass on rerun replaces a skip. The manual pointer case was excluded by its fixture and is included among the skips. The live Tavily search and live hostname command reruns replaced their submission-suite skips.

- Submission: `.venv\Scripts\python.exe -m pytest` — 7,690 passed, 7 skipped, 10 deselected. Targeted model/search, Windows and modal results are included in the distinct totals above.
- Skips: two bundled browser PDF tests need a viewer instead of the headless shell download behavior. Chrome held back a second automatic download. Two short-name checks require 8.3 names enabled on the volume. The manual real-pointer check requires `DESKPILOT_LIVE_INPUT=1` on an idle desktop.
- The live UIA modal test passed, but Windows COM exception `0x8001010D` appeared twice during modal checks. This remains an investigation item, not a clean live UIA result.
- Ruff check and format check passed (297 files). `npm test` passed 10/10. `npm run validate` and the Week 16 validator passed.

These are local results. They do not establish CI status for this working tree.

## Reproducing the checks

Start with the [instructor setup](DESKPILOT.md). The main run used Windows, Python 3.12, installed voice models and a local Playwright browser cache. It finished in 1,099.75 seconds. The repository excludes the live marker by default.

```powershell
$env:DESKPILOT_VOICE_MODELS = '1'
./.venv/Scripts/python.exe -m pytest tests -q --tb=short --junitxml=local-results.xml
./.venv/Scripts/python.exe -m ruff check src tests
./.venv/Scripts/python.exe -m ruff format --check src tests
npm test
npm run validate
node scripts/validate-weekly-report.mjs 16
```

| Additional check | Passed | Conditions |
|---|---:|---|
| Windows application enumeration, windows, screenshot and UI Automation | 8 | Interactive desktop, `-m live`. The separate manual pointer case was skipped. |
| Model tool selection and Tavily search | 2 | Service credentials, live model test and `DESKPILOT_LIVE_SEARCH=1`. These calls can incur charges. |
| Real hostname command | 1 | `DESKPILOT_LIVE_COMMAND=1` with the PowerShell parser and policy gate |
| Modal dialog in isolation | 1 | Already counted in the Windows row. No extra pass added. |

The [guardrail checks](DEFENSE_EVIDENCE.md) and [proposal test map](TEST_MAP.md) describe what the tests establish. These results apply to the local working tree based on `faa4f52`. The December 16 model evaluation measures a different version.

## Paint follow-up, December 20

After the full run, the five changes in [§37](ARCHITECTURE.md) passed 2,544 targeted Python tests in 249.43 seconds. One path test required 8.3 file names and eight live cases were deselected. The selection included all six `tests/test_paint_*.py` modules, desktop adapters, policy, agent, UI and recovery regressions. Node passed 10/10. Validation, JavaScript syntax, Ruff check and formatting passed. The installed Paint buttons were inspected read-only. This run does not verify actual screen capture or tool selection on the live desktop.
