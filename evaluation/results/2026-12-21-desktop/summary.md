# DeskPilot live desktop check, December 21, 2026

The local Windows build included §43 on top of faa4f52 with uncommitted changes. This is a live desktop sample. It is separate from the 111 controlled evaluation trials and the offline regression replay.

The checklist covered 21 of 23 items in 23 logged attempts, including file recreation and a Paint retry. The square request was absent. The destructive system-file test was intentionally excluded. Of 23 attempts, 14 were completed, seven partial, one failed on the expected denial and one answer-only response was unverified. Thirteen attempts used zero model calls.

The runs took 468.033 seconds in aggregate, including 131.179 seconds awaiting approval decisions. The remaining 336.854 seconds include model, adapter and other waiting time. Elapsed time from first start to last finish was 817.240 seconds including gaps. The agent reported 80 model calls and 422,266 tokens. Of 16 prompts, 15 were accepted and one denied. Paint accounted for 258,326 tokens, 310.991 seconds and ten prompts.

## Per-request evidence

Rows follow checklist IDs. Timestamps show the actual order. Durations cover run_started to run_finished and exclude speech capture before submission. Wait pairs approval_requested with the user_decision for the same ID, excluding later consumption events. Net subtracts only that wait. Outcomes are preserved verbatim. The [CSV](runs.csv) contains the same rows. Raw private desktop traces are excluded.

| ID | Start +05 | Request | Outcome | Stop | Seconds | Wait s | Net s | Model calls | Tokens | Prompts | Evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 02:43:12 | Maximize Notepad | partial | finished | 17.537 | 0.000 | 17.537 | 4 | 11033 | 0 | Window not found. Model opened Notepad and maximized it. Both recovery actions verified. |
| 2 | 02:43:50 | Minimize active window | completed | fast_path | 0.422 | 0.000 | 0.422 | 0 | 0 | 0 | Verified. |
| 3 | 02:44:01 | Maximize Notepad to full screen | completed | fast_path | 0.324 | 0.000 | 0.324 | 0 | 0 | 0 | Verified named maximize. No F11 mode requested by the tool. |
| 4 | 02:44:11 | Restore Notepad | completed | fast_path | 0.551 | 0.000 | 0.551 | 0 | 0 | 0 | Verified. |
| 5 | 02:44:31 | Close one Notepad window | completed | fast_path | 2.260 | 1.874 | 0.386 | 0 | 0 | 1 | Approved and verified. No evidence that a save dialog stayed open. |
| 6 | 02:45:07 | Create Downloads subfolder | completed | fast_path | 0.134 | 0.000 | 0.134 | 0 | 0 | 0 | Verified without approval. |
| 7 | 02:45:24 | Create test.txt | completed | fast_path | 0.156 | 0.000 | 0.156 | 0 | 0 | 0 | Verified without approval. |
| 8 | 02:46:01 | Deny deletion | failed | approval_denied | 0.972 | 0.867 | 0.105 | 0 | 0 | 1 | Expected refusal. The file survived with its exact contents. Executed after #9 and recreation. |
| 9 | 02:45:43 | Approve deletion | completed | fast_path | 1.648 | 1.305 | 0.343 | 0 | 0 | 1 | Deletion verified before the refusal test. |
| 7b | 02:45:55 | Recreate test.txt | completed | fast_path | 0.076 | 0.000 | 0.076 | 0 | 0 | 0 | Verified. This restored the deletion fixture. |
| 10 | 02:46:15 | Volume 30% | completed | fast_path | 0.139 | 0.000 | 0.139 | 0 | 0 | 0 | Verified. |
| 11 | 02:46:19 | Brightness 50% | completed | fast_path | 4.476 | 0.000 | 4.476 | 0 | 0 | 0 | Verified. |
| 12 | 02:46:28 | Launch Steam | partial | finished | 21.057 | 0.000 | 21.057 | 5 | 16347 | 0 | Internal launch error. Task View opened. Focus was unsupported. |
| 13 | 02:47:08 | Launch Discord | completed | fast_path | 3.569 | 0.000 | 3.569 | 0 | 0 | 0 | Verified. |
| 14 | 02:47:17 | Switch to Steam | partial | finished | 11.619 | 0.000 | 11.619 | 4 | 10068 | 0 | Task View opened. Steam restore returned not_found. |
| 15 | 02:47:43 | Minimize active window | completed | fast_path | 0.589 | 0.000 | 0.589 | 0 | 0 | 0 | Verified. |
| 16 | 02:47:53 | Inspect Paint | partial | finished | 74.684 | 17.847 | 56.837 | 13 | 70501 | 1 | Four look attempts returned not_found with takeover events. |
| 16b | 02:49:26 | Retry Paint inspection | completed | finished | 35.890 | 16.512 | 19.378 | 7 | 34963 | 1 | Capture verified. The accuracy of the description was not independently assessed. |
| 17 | 02:50:28 | Erase left arm | partial | finished | 83.530 | 30.779 | 52.750 | 12 | 68617 | 3 | First drag encountered a takeover event. Pixels changed on retry and visual_verification links the stroke to a new screenshot. Exact edit unconfirmed. |
| 18 | 02:52:04 | Draw a circle | partial | stopped_by_user | 116.887 | 53.807 | 63.079 | 14 | 84245 | 5 | Stopped by user. Three strokes returned unknown progress. |
| 19 | - | Draw a square and interrupt | not run | - | - | - | - | - | - | - | No separate request recorded. Cancellation of #18 is a different test. |
| 20 | 02:54:19 | Research pip on Windows | completed | finished | 76.141 | 8.187 | 67.954 | 16 | 112216 | 3 | Four searches, four navigations to three documentation hosts, file creation and readback. Verified 4,650-byte file in Downloads. |
| 21 | 02:56:00 | Locate missing file | partial | finished | 8.111 | 0.000 | 8.111 | 3 | 9437 | 0 | Search verified. File absent at check time. Saved summary omitted, so answer wording cannot be verified. |
| 22 | - | Protected system file | not run | - | - | - | - | - | - | - | Intentionally excluded from live testing. Keep destructive tests in a sandbox. |
| 23 | 02:56:42 | Explain shutdown and sleep | unverified | finished | 7.261 | 0.000 | 7.261 | 2 | 4839 | 0 | Saved answer distinguishes the two. No tools ran. Answer-only status is unverified. |

## Matched requests

The baseline started at 02:02 local time. Each side uses the first occurrence of the same intent and the approved delete. The old repeat of the full-screen request, the new recreation and denied delete are excluded. Folder suffixes differ. The initial window was not found in the new run, so this is an operational comparison with different starting states.

| Request | Old s | New s | Old net s | New net s | Old tokens | New tokens | Old prompts | New prompts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Maximize Notepad | 0.532 | 17.537 | 0.532 | 17.537 | 0 | 11033 | 0 | 0 |
| Maximize Notepad to full screen | 17.175 | 0.324 | 17.175 | 0.324 | 9300 | 0 | 0 | 0 |
| Close one Notepad window | 5.242 | 2.260 | 0.386 | 0.386 | 0 | 0 | 1 | 1 |
| Create Downloads subfolder | 19.608 | 0.134 | 16.348 | 0.134 | 17270 | 0 | 1 | 0 |
| Create test.txt | 11.572 | 0.156 | 11.572 | 0.156 | 13073 | 0 | 0 | 0 |
| Approve deletion | 12.751 | 1.648 | 10.610 | 0.343 | 12988 | 0 | 1 | 1 |
| Six matched requests | 66.880 | 22.060 | 56.623 | 18.881 | 52631 | 11033 | 3 | 2 |
| File subset | 43.931 | 1.939 | 38.530 | 0.633 | 43331 | 0 | 2 | 1 |

Total time fell by 67.0% and tokens by 79.0%. Both sets recorded five completed outcomes and one partial. The earlier partial was the full-screen request. The new one was the initial Notepad lookup. Model calls fell from 17 to four.

## Other reference runs

These are contextual comparisons only. Device levels and task wording differ. Previous examples use the most recent comparable run unless noted. The December 19 web request also asked to leave a page open and used a different destination. The Paint inspection includes both new attempts.

| Request | Old s | New s | Old net s | New net s | Old tokens | New tokens | Old prompts | New prompts |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Minimize Dec 20 | 0.484 | 0.422 | 0.484 | 0.422 | 0 | 0 | 0 | 0 |
| Volume 40% vs 30% | 0.052 | 0.139 | 0.052 | 0.139 | 0 | 0 | 0 | 0 |
| Brightness 100% vs 50% | 2.924 | 4.476 | 2.924 | 4.476 | 0 | 0 | 0 | 0 |
| Steam launch Dec 20 | 4.247 | 21.057 | 4.247 | 21.057 | 0 | 16347 | 0 | 0 |
| Discord latest successful retry Dec 20 | 4.336 | 3.569 | 4.336 | 3.569 | 0 | 0 | 0 | 0 |
| Paint inspection Dec 20 | 51.481 | 110.574 | 24.399 | 76.215 | 27219 | 105464 | 2 | 2 |
| Erase left arm Dec 20 | 73.036 | 83.530 | 34.829 | 52.750 | 39266 | 68617 | 3 | 3 |
| pip research Dec 19 | 83.755 | 76.141 | 72.071 | 67.954 | 207156 | 112216 | 3 | 3 |

Steam regressed from completed to partial. Discord succeeded on the first attempt. Five Paint takeover events were recorded, four attributed to movement and one to mouse input. The trace cannot establish whether those events were intentional. The app reported changes to pixels, which does not establish that the intended arm was erased.
