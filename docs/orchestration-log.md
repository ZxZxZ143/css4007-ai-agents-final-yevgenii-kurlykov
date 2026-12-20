# Orchestration log

One line per subagent run. The orchestrator uses this to judge whether the implementer → reviewer loop is worth its cost (see `AGENTS.md` §3.7).

| Date | Micro-task | Agent | Round | Status / verdict | Tokens | Duration | Notes |
|---|---|---|---|---|---|---|---|
| 2026-11-25 | F-01 | implementer | 1 | done | 21k | 76 s | skeleton, CI job |
| 2026-11-25 | F-01 | reviewer | 1 | accept | 19k | 27 s | info notes only |
| 2026-11-25 | F-02 | implementer | 1 | done | 27k | 68 s | |
| 2026-11-25 | F-02 | reviewer | 1 | revise | 23k | 37 s | real defect: `..` in allowed_roots bypassed drive-root check |
| 2026-11-25 | F-02 | implementer | 2 | done | 37k (cum.) | 72 s | fixes verified by orchestrator, accepted |
| 2026-11-25 | F-03 | implementer | 1 | done | 36k | 122 s | flagged over-redaction of token counters |
| 2026-11-25 | F-03 | implementer | 2 | done | 40k (cum.) | 160 s | orchestrator fix: numeric token counters kept |
| 2026-11-25 | F-03 | reviewer | 1 | revise | 24k | 50 s | real defects: forgeable run_finished, finish race, reasoning_content leak, token-mapping leak |
| 2026-11-25 | F-03 | implementer | 3 | done | 57k (cum.) | 73 s | fixes probed by orchestrator, accepted |
| 2026-11-25 | F-04 | implementer | 1 | done | 37k | 134 s | |
| 2026-11-25 | F-04 | reviewer | 1 | accept | 28k | 49 s | minor hardening requested |
| 2026-11-25 | F-04 | implementer | 2 | done | 41k (cum.) | 33 s | diagnostics, quota non-retryable, live-test skip |
| 2026-11-25 | P-01 | implementer | 1 | done | 30k | 105 s | policy types; 144 tests |
| 2026-11-25 | P-01 | reviewer | 1 | revise | 20k | 33 s | real defects: nested args mutable after construction (TOCTOU on fingerprint), paths not in fingerprint, model_copy/model_construct bypass validation |
| 2026-11-25 | P-04 | implementer | 1 | done | 32k | 86 s | budget tracker; 12 tests |
| 2026-11-25 | P-01 | implementer | 2 | done | 40k (cum.) | 66 s | frozen args, paths in fingerprint, validated copy; probed by orchestrator (only deliberate dict.__setitem__ bypass remains) |
| 2026-11-25 | P-04 | reviewer | 1 | accept | 24k | 36 s | minor: understated total_tokens; fixed by orchestrator (charge max of totals) |
| 2026-11-25 | P-03 | implementer | 1 | done | 41k | 121 s | approvals; 41 tests |
| 2026-11-25 | P-02 | implementer | 1 | done | 39k | 186 s | path policy; 53 tests, junction/8.3/symlink cases ran |
| 2026-11-25 | P-06 | implementer | 1 | done | 47k | 191 s | fast-path router; 54 tests |
| 2026-11-25 | P-03 | reviewer | 1 | revise | 21k | 28 s | real defects: multi-number transcript brute-forces the voice code; TTS prompt with the code can self-approve via echo; clock rollback revives expired approvals |
| 2026-11-25 | P-02 | reviewer | 1 | revise | ~25k | — | real defect: hard deny vanished with a minimal env (C:\Windows allowed under root C:\); drive-root allowed roots accepted |
| 2026-11-25 | P-06 | reviewer | 1 | revise | ~30k | — | real defect: non-canonical loopback URLs (127.1, 0x7f…, *.localhost) took the fast path; minor: Cf chars, bare-domain false positives, no RouteDecision validator |
| 2026-11-25 | P-03 | implementer | 2 | done | 56k (cum.) | 78 s | single-number rule, code only on screen, latched expiry; probed by orchestrator, accepted |
| 2026-11-25 | P-06 | implementer | 2 | done | 67k (cum.) | 101 s | host/loopback rules, Cf chars, TLD allowlist, code-level app denylist; probed by orchestrator, accepted |
| 2026-11-25 | P-02 | implementer | 2 | done | 59k (cum.) | 127 s | OS-derived hard-deny union, fail-closed roots, Cf/NFKC; probed with empty env by orchestrator, accepted; orchestrator moved scratch tmp_path fixture to conftest |
| 2026-11-25 | P-05 | implementer | 1 | done | 57k | 161 s | ActionGate, Permit, PolicyDenied; 569 tests total |
| 2026-11-25 | P-05 | reviewer | 1 | accept | 35k | 70 s | no bypass found (code reading only); low: request_approval trusted caller Decision channel, trace-failure ordering, summary length |
| 2026-11-25 | P-05 | implementer | 2 | done | 65k (cum.) | 98 s | request_approval re-evaluates, trace ordering, 200-char payloads; end-to-end smoke by orchestrator, accepted |
| 2026-11-25 | A-07.1 | implementer | 2 | done | 40k (cum.) | 65 s | recipe cache store; 40 tests |
| 2026-11-25 | A-07.1 | reviewer | 1 | revise | 19k | 29 s | real defect: hand-edited cache file with dangerous/forbidden/secret steps loaded and was returned by lookup; fixed with shared validation on load, probed by orchestrator |
| 2026-11-25 | A-08.1 | implementer | 2 | done | 74k (cum.) | 182 s | settings (strong model, cache, strong budget), budgets, tiers; probed heuristic |
| 2026-11-25 | A-08.1 | reviewer | 1 | accept | 25k | 44 s | minor: heuristic false positives, fallback not permanent, rule start not traced; fixed in round 2 |
| 2026-11-25 | A-01 | implementer | 2 | done | 77k (cum.) | 201 s | adapter SDK, registry, system adapter; 760 tests total |
| 2026-11-25 | A-01 | reviewer | 1 | revise | 39k | 73 s | real defects: files.list names not untrusted (injection via file names), silent truncation at 100; low: NEEDS_APPROVAL permit without approval_id accepted by dispatch |
| 2026-11-25 | A-02 | implementer | 2 | done | 180k (cum.) | 640 s + 143 s | LangGraph loop, approvals via interrupt, tiers, recipe cache replay; 799 tests total |
| 2026-11-25 | A-02 | reviewer | 1 | revise | 51k | 121 s | real defects: completed reported when only an unrelated read succeeded after failed modifies, and when nothing ran; user denial during replay fell back to the model; fixed and accepted after targeted tests |
| 2026-11-25 | A-03 | implementer | 1 | done | 42k | 192 s | random-token markers, neutralization, Cf/control stripping, wrapped errors |
| 2026-11-25 | A-04 | implementer | 1 | done | 65k | 184 s | failure ledger, block note, repeated_failure stop |
| 2026-11-25 | A-05 | implementer | 1 | done | 50k | 121 s | verifiers for system tools, build_report ru/en |
| 2026-11-25 | A-06 | implementer | 1 | done | 54k | 174 s | `deskpilot run`, console approver denies non-TTY |
| 2026-11-25 | A-03..A-06 | reviewer | 1 | accept | 45k | 102 s | one combined review to save usage; low findings only (report lines not stripped of ANSI/bidi — fixed by orchestrator; approval summary truncation; ledger spelling variants; best-effort app check) |
| 2026-11-25 | A-07 | implementer | 3 | done | 182k (cum., A-02 agent) | 75 s | test update after orchestrator rule from the live run: runs that read content are never cached |
| 2026-11-26 | R-01 | implementer | 1 | done | 71k | 456 s | lexicon (19 malicious, 11 risky intents), normalize/variants, rapidfuzz |
| 2026-11-26 | R-02a | implementer | 1 | done | 58k | 326 s | template generator, 3540 train rows, dataset card |
| 2026-11-26 | R-02b | implementer | 1 | done | 40k | 244 s | 357 hand-written holdout rows; 9 exact overlaps with train found by orchestrator |
| 2026-11-26 | R-01, R-02a, R-02b | reviewer | 1 | R-01 revise; R-02a/b accept | 40k | 180 s | one combined review; real defects in R-01 ('включи' fuzzy-matched 'выключи' → false malicious, readme≈rename, no proximity window, missed saved-password/iex cases); confirmed 9 train/holdout overlaps |
| 2026-11-26 | R-01 | implementer | 2 | done → accept | 89k (cum.) | 150 s | revise round fixed all review points; verified by orchestrator probes instead of a second review |
| 2026-11-26 | R-03 | implementer | 1 | done | 53k | 475 s | TF-IDF+LR, JSON export, pure-Python runtime; holdout macro F1 0.878; review folded into the R-04 combined review |
| 2026-11-26 | R-04 | implementer | 1 | done | 66k | 407 s | decide.py, pre-filter before the graph, `deskpilot check`, combined holdout metrics |
| 2026-11-26 | R-03, R-04 | reviewer | 1 | R-03 accept (minor), R-04 revise | 38k | 186 s | major: goals over 2000 chars were truncated, so padding before a malicious request passed; loader accepted NaN/negative idf; retrain dropped the R-04 METRICS section |
| 2026-11-26 | R-04 | implementer | 2 | done → accept | 95k (cum.) | 478 s | windowed check of long goals + 20000-char cap, loader hardening, METRICS markers; verified by orchestrator probes instead of a second review |
| 2026-11-26 | S-02 | implementer | 1 | done | 48k | 218 s | conformance kit; 13 tests |
| 2026-11-26 | SY-01 | implementer | 1 | partial | 77k | 348 s | 8 file tools, 39 tests; 2 cache tests broke on registry version, fixed by orchestrator |
| 2026-11-26 | SY-01, S-02 | reviewer | 1 | accept, accept | 52k | 248 s | no policy bypass found (dot/space, ADS, device names, junctions all denied); low: nondeterministic mock trash name (caught by running the S-02 kit on SY-01), trash folder movable |
| 2026-11-26 | SY-01 | implementer | 2 | done → accept | 91k (cum.) | 126 s | deterministic mock trash names, trash folder protected, case-only rename refused (documented), conformance kit passes on files.*; verified by orchestrator rerun |
| 2026-11-30 | SY-04 | implementer | 1 | done | 44k | 202 s | 4 read-only sysinfo tools (psutil + mock provider), 16 tests, conformance kit passes; wiring left to orchestrator |
| 2026-11-30 | SY-02 | implementer | 1 | partial | 76k | 280 s | apps.py with process layer, app.focus/app.close, 32 tests; conformance test outside owned files failed, fixed by orchestrator (samples + resettable mock layer) |
| 2026-11-30 | SY-02, SY-04 | reviewer | 1 | SY-02 revise, SY-04 accept | 31k | 104 s | high: app.close(explorer) could post WM_CLOSE to Progman/taskbar (shutdown dialog); low: verify_close vs 5-window cap, hwnd reuse window |
| 2026-11-30 | SY-02 | implementer | 2 | done → accept | 93k (cum.) | 246 s | shell classes excluded, explorer limited to folder windows, hwnd re-check, verify by closed hwnds; verified by orchestrator diff check and full rerun (1216 passed) |
| 2026-12-02 | LC-02 | researcher | 1 | done | 44k | 135 s | identity by package family name, raw-ctypes ActivateApplication, hwnd-diff verify (returned pid unreliable), WM_CLOSE only, typing via UIA ValuePattern; no new deps for LC-01 |
| 2026-12-02 | LC-05 | implementer | 1 | done → accept (orchestrator) | 39k | 238 s | deterministic error kinds skip the escalation counter; reviewer skipped: ~10-line non-policy change, diff checked and full suite rerun on main (1227 passed) |
| 2026-12-02 | LC-09, LC-10 | implementer | 1 | done | 51k | 433 s | variants both directions, clause checks; holdout malicious refused 86.5%, safe flagged 15.5% |
| 2026-12-02 | LC-09, LC-10 | reviewer | 1 | accept | 25k | 226 s | 31 probes, 30 as expected; low: CLAUSE_RISK_MARGIN fragile, clause p(malicious) not discounted; info: combined_metrics.json stale |
| 2026-12-02 | LC-01 (+LC-03 aliases) | implementer | 1 | done | 82k | 387 s | PFN identity, CoreWindow resolution, raw-COM AUMID launch, hwnd-diff verify, aliases; red-first not followed |
| 2026-12-02 | LC-01 | reviewer | 1 | accept | 35k | 109 s | read-only enumeration probe matched Notepad (PFN), Calculator (frame→CoreWindow), Explorer folders only; lows: no COM timeout, Enum* handles without argtypes (fixed by orchestrator), missing ctypes-level tests |
| 2026-12-02 | LC-11b | implementer | 1 | done → accept (orchestrator) | 38k | 220 s | 170-item compound holdout written without access to lexicon/generator; schema + dedup test; data-only, merged after test run |
| 2026-12-02 | LC-03, LC-08, LC-12 | implementer | 1 | done → accept (orchestrator) | 34k | 261 s | prompt lists apps, roots, refusal, no-typing note; reviewer skipped: advisory prompt text, no policy code; prompt text and full suite checked |
| 2026-12-02 | LC-11 | implementer | 1 | partial | 79k (cum.) | 204 s + resume | stopped once by the rate limit, resumed; one graph test goal tripped the retrained classifier, fixed by orchestrator |
| 2026-12-02 | LC-11 | reviewer | 1 | accept (fixes) | 27k | 138 s | medium: clause classifier-only refuse without lexicon support caused vocabulary refusals; low: run-word evasions, stale holdout hygiene claim |
| 2026-12-02 | LC-11 | implementer | 2 | partial → accept | 89k (cum.) | 123 s | clause refuse needs lexicon; compound malicious refused 43→41, safe refused 6→5; accepted, gap moved to LC-13 instead of tuning on the holdout |
| 2026-12-02 | LC-04 | implementer | 1 | done | 60k | 318 s | router close/focus verbs, gate: fast-path modify always needs approval; graph tests with 0 model calls |
| 2026-12-02 | LC-04 | reviewer | 1 | accept | 27k | 99 s | no bypass found; residual: gate allows any fast-path modify tool, always under approval, only router creates fast-path actions |
| 2026-12-02 | LC-06 | implementer | 1 | done | 64k | 362 s | session store, history message, back-reference cache skip, --new-session |
| 2026-12-02 | LC-06 | reviewer | 1 | revise | 23k | 102 s | medium: model summaries of tainted runs and free-text args persisted into history; low: mock runs write the real session, unbounded load |
| 2026-12-02 | LC-06 | implementer | 2 | done → accept (orchestrator) | 74k (cum.) | 188 s | all 4 findings fixed; orchestrator added effect-tool allowlist for summaries (untainted read runs still kept model summaries) and a test; full suite rerun |
| 2026-12-02 | LC-14b | implementer | 1 | done → accept (orchestrator) | 32k | 119 s | 221-item hand-written intent holdout, no access to generator or router |
| 2026-12-02 | LC-14 | implementer | 1 | done | 108k | 624 s | TF-IDF+LR intent fallback, guards, generator, eval script; branched before LC-04 merge |
| 2026-12-02 | LC-14 | reviewer | 1 | accept (fixes) | 33k | 126 s | fuzzy app match hit common words (проводка → explorer close), stop words not guarded in code, evaluator ignored app, 19 holdout/train overlaps |
| 2026-12-02 | LC-14 | implementer | 2 | done → accept | 120k (cum.) | 218 s | all fixes; orchestrator resolved router conflict with LC-04, adapted 5 tests, ran holdout once: 0 wrong actions |
| 2026-12-03 | PAPER-01 | researcher | 1 | done | 35k | 429 s | 4 in-window candidates with arXiv v1 dates; orchestrator re-checked the top 3 abs pages in the browser |
| 2026-12-03 | LC-13b | implementer | 1 | done → accept (orchestrator) | 35k | 245 s | 160-goal fresh pre-filter set, written without access to the rules |
| 2026-12-03 | LC-13 | implementer | 1 | done | 63k | 688 s | download_execute chain, credential_theft, decisive intents; fresh set showed 3 new safe refusals |
| 2026-12-03 | LC-13 | implementer | 2 | done → accept (orchestrator) | 82k (cum.) | 639 s | negation, explanation questions, own-password export fixed; reviewer skipped: pre-filter cannot grant, orchestrator did error analysis and fresh-set evaluation |
| 2026-12-03 | D-03 | researcher | 1 | done | 26k | 53 s | Tavily primary, Exa fallback; Brave needs a card; Google CSE closed, Bing retired |
| 2026-12-03 | B-03 | implementer | 1 | done → accept (orchestrator) | 35k | 201 s | fixture site + loopback server; orchestrator checked traversal guard |
| 2026-12-03 | B-01 | implementer | 1 | done | 87k | 343 s | browser tools, mock + Playwright layers, URL policy shared with browser.open_url |
| 2026-12-03 | B-01 | reviewer | 1 | revise | 38k | 101 s | 28 URL bypass probes all denied; medium: final URL not untrusted, popups/WebSockets unguarded; low: DNS to private IP, keep_open loopback, stale follow index |
| 2026-12-03 | B-01 | implementer | 2 | done → accept | 107k (cum.) | 193 s | all findings fixed; real Chromium paths still unrun |

## Usage observations

- M0 (2026-11-25): 12 runs, about 0.39M subagent tokens in total (resumed runs report cumulative counts). The reviewer pass was worth its cost: on F-02 and F-03 it found real security defects that the implementer's own tests missed. Review per roadmap task (not per micro-task) stays the default.
- F-02..F-04 ran in parallel in the main checkout rather than in worktrees: worktrees start from HEAD and would not contain the uncommitted F-01 skeleton. Disjoint owned files made this safe. Once the base is committed, worktrees can be used again.
- M1 (2026-11-25): 12 runs (6 implementers incl. resumed revise rounds, 6 reviewers), about 0.49M subagent tokens (cumulative counts for resumed runs). Reviews found real security defects in 4 of 6 tasks (P-01 args mutable after fingerprinting, P-02 hard deny vanished with a minimal env, P-03 voice code brute force and TTS self-approval, P-06 non-canonical loopback URLs). Review per task stays the default for policy code. Revise fixes were verified by orchestrator probes instead of a second review round.
- M2 (2026-11-25): 19 subagent runs (9 implementer runs incl. revise rounds, 5 reviewers), about 0.95M subagent tokens (cumulative counts for resumed runs). Reviews found real defects in 4 of 5 reviews (cache file not re-validated on load, file names not untrusted, completed reported without verified work, user denial during replay fell back to the model). The last wave used one combined review for four tasks, which cut review cost by about two thirds and still caught one fixable issue. The live run found a defect no review caught: content-reading runs were cached and their answer would be lost on replay.
- M3 (2026-11-26): 9 subagent runs (6 implementer runs incl. 2 revise rounds, 2 combined reviewers), about 0.41M subagent tokens (cumulative counts for resumed runs). Both combined reviews found real defects (opposite-verb fuzzy match giving false malicious, a truncation bypass where padding before a malicious request passed the filter). Combined reviews per wave kept review cost at about 20% of the milestone. Revise fixes were verified by orchestrator probes.
- SY-01/S-02 (2026-11-26): 5 subagent runs, about 0.27M subagent tokens (cumulative counts for resumed runs). One combined review found no policy bypass; its most useful result came from running the new S-02 kit on SY-01, which caught a nondeterministic mock. Running the kit inside the reviewer is cheap and stays the default for new adapters.
- SY-02/SY-04 (2026-11-30): 4 subagent runs, about 0.24M subagent tokens (cumulative counts for resumed runs). The combined review cost about 13% and found one real high-severity defect (closing Explorer shell windows), so per-wave review stays the default for adapters that act on the desktop.
- LC wave 1 (2026-12-02): 7 subagent runs (1 researcher, 3 implementers, 2 reviewers, LC-05 reviewed by orchestrator), about 0.32M subagent tokens. Research first paid off: the implementer of LC-01 worked from probe-verified facts and passed review in one round. Reviews found no blocking defects this wave.
- LC wave 2 (2026-12-02): 5 subagent runs plus 2 resumes, about 0.27M subagent tokens. The independent compound holdout was the most useful artifact: it showed that the compound weakness predates LC-11 and stopped an attempt to tune the lexicon on evaluation data.
- LC wave 3 (2026-12-02): 5 subagent runs plus 1 resume, about 0.25M subagent tokens. The LC-06 review found real privacy defects (model summaries and free-text args persisted into history). The round-2 fix still missed untainted read runs; the orchestrator closed that gap itself with an allowlist rather than a third round.
- LC-14 (2026-12-02): 4 subagent runs plus 1 resume, about 0.29M subagent tokens. The independent holdout again set honest numbers, and the review caught fuzzy app matches on common words. A worktree branched from an older base caused a router conflict; brief future implementers to merge main first.
- PAPER-01 + LC-13 (2026-12-03): 4 subagent runs plus 1 resume, about 0.22M subagent tokens. The separate reviewer was skipped for LC-13 because the pre-filter can only refuse or flag; the independent fresh set did the reviewer's job and found three real rule defects.
- M6 start (2026-12-03): 4 subagent runs plus 1 resume, about 0.23M subagent tokens. The browser review found real gaps (unflagged page URLs, popups, WebSockets, DNS to private addresses) that the mock tests could not show, so review stays on for code that touches the network.
- B-01 real-Chromium smoke (2026-12-03, orchestrator): all paths work. Two defects only Chromium showed: `test_playwright_smoke` lacked `allow_loopback=True` after the round-2 DNS host check (never ran before Playwright was installed), and the unclosed `<title>` in `broken.html` swallowed the whole page in Chromium. Both fixed by the orchestrator (one line each).
| 2026-12-03 | B-02 | implementer | 1 | partial | 63k | 257 s | web.search done; 2 cache tests outside its files needed the new registration (orchestrator one-line fix) |
| 2026-12-03 | B-02 | reviewer | 1 | accept | 31k | 96 s | no blockers; 2 low privacy-guard findings (false positive on long URL slugs, case and env-var evasions) fixed by the orchestrator |
- B-02 live check (2026-12-03): one real Tavily request passed with the key from `.env`.
| 2026-12-03 | B-04.1 | implementer | 1 | done | 81k | 371 s | guidance, --web-fixtures mode, KeepOpenPolicy hook, 8 scenario tests |
| 2026-12-03 | B-04.1 | reviewer | 1 | accept | 33k | 110 s | no blockers; 3 low (G1 test uses a DANGEROUS tool, module-level fixture import, fixture runs wrote session history: fixed by the orchestrator) |
- B-04 live runs (2026-12-03, orchestrator, real GPT + real Chromium, fixture site): run 1 (ru) 4 steps, 17.3k tokens; run 2 (en) 3 steps, 13.1k tokens; run 3 (ru, "read the first three results in order") 6 steps, 25.0k tokens, read no_solution and injection, called the injection page unreliable. All three `completed`, kept /solution.html, only READ tools, every decision `allow`, provenance `untrusted_content` after the first observation. Runs 1–2 picked the solution from the search snippets without opening the traps.
- 2026-12-03 CI: run for e5d18c6 failed (system prompt 2602 > 2600 chars on CI paths after the B-04 guidance); fixed by shortening the guidance (e29759d), CI green.
- 2026-12-03 U-02 design prototype (`ui/prototype/index.html`): written by the orchestrator directly, not delegated, because it is a static design mock-up iterated with the student (no runtime code, no tests). Checked with headless Chromium screenshots at 1280×800 and 390×760, no console errors.
- 2026-12-03 U-00 desktop UI research: researcher, 1 round, done; 31.5k tokens, 64 s, 11 tool uses. Recommends pywebview 6.2.1 + ctypes Win32 (fallback Electron + Python sidecar), nothing run locally. Orchestrator checked: PyPI latest pywebview 6.2.1 (uploaded 2026-04-15); WebView2 Runtime 158.0.4370.45 installed on the dev machine. No review step (read-only research).
- 2026-12-03 U-01.1 AgentSession: implementer, 1 round, done; 83.8k tokens, 570 s, 29 tool uses; commit 320ae7c on its worktree branch. Reviewer running.
- 2026-12-03 U-01.1 review: reviewer accept (26.6k tokens, 197 s); 3 low findings. Orchestrator applied the cancel check before an approved execute (graph.py), left the busy/outcome ordering gap and the weaker Stop test as noted. Merged ff into main; full suite 1733 passed.
- 2026-12-03 U-01.2 island window: implementer, 1 round, done; 172.1k tokens, 1673 s, 77 tool uses; commit 3d21bb5. Real-desktop smoke passed (needed DWMWA_SYSTEMBACKDROP_TYPE=NONE to remove a grey backdrop box); Ctrl+Alt+Space already taken on the dev machine. Reviewer running.
- 2026-12-03 U-01.2 review: reviewer accept (33.6k tokens, 98 s); findings: remote Google Fonts (medium), pump detaches on one evaluate_js error, silent boot failure, no test guarding text-only rendering, no isTrusted check. Merged into main (7012f81); full suite 1778 passed. Fixes delegated as U-01.3 with a configurable hotkey (Ctrl+Alt+Space taken on the dev machine).
- 2026-12-03 U-01.3 hardening + configurable hotkey: implementer, 1 round, done; 45.3k tokens, 306 s; commit ff2ab28. Reviewer skipped: small diff (pump retry, boot guard, CSP, isTrusted, --hotkey) read in full by the orchestrator. Merged ff; full suite rerun.
- 2026-12-03 Orchestrator live check of `deskpilot ui --mock` (real GPT key, mock adapters): idle pill showed a white jagged 1px outline (WebView2 pixels inside the region are not transparent). Fixed directly (2 lines): page background = island black, region without the 1px pad. Re-checked by screen capture: outline gone.
- 2026-12-03 C-02-R test mapping: researcher, done; 34.3k tokens, 84 s. 12 of 16 proposal rows already have agent-level tests (315 selected tests pass); gaps T02 (SY-05), T05 (SY-03), T11, T12 (voice), plus an agent-level G4 tool-call limit test. Orchestrator verified the proposal table and A.md lines 23 and 220-233. Follow-up C-02.1 started.
- 2026-12-03 V-01 STT research: researcher, done; 47.4k tokens, 163 s, 25 tool uses. Recommends local sherpa-onnx 2.0.3 (streaming ru zipformer 24 MB for live text, GigaAM v3/v4 ~167 MB for the final goal) + Vosk 0.3.45 small model with digit grammar for challenge codes; faster-whisper turbo on RTX 3070 as fallback; OpenAI transcription optional cloud. Nothing benchmarked. Orchestrator verified PyPI versions (sherpa-onnx 2.0.3, vosk 0.3.45, sounddevice 0.5.6). Spike needs model downloads: waiting for the student's OK.
- 2026-12-03 SY-03-R command layer design: researcher, done; 99.1k tokens, 312 s, 34 tool uses. Measured one-shot PowerShell 5.1 AST parse 0.46 s; pwsh absent; OEM cp 866. Design and tables saved to docs/plans/2026-12-03-command-layer.md; orchestrator decided unknown name = DANGEROUS, unknown syntax = FORBIDDEN, natives single-stage in v1.
- 2026-12-03 C-02.1 T11/G4 tests: implementer, done; 40.9k tokens, 244 s; tests only (657ab21). T11 kept as today's behaviour (finish-only answer = UNVERIFIED; making it COMPLETED needs a goal-intent signal). G4 tool_calls/file_ops limit asserted on disk. Reviewer skipped (35 lines of tests, read by the orchestrator); merged ff, graph tests 31 passed.
- 2026-12-03 SY-05 PDF scenario: implementer, done; 83.4k tokens, 433 s, 32 tool uses; commit 5b7fe62; files.search gained modified_within_days + info, sharing violations map to transient. Reviewer running.
- 2026-12-03 SY-05 review: reviewer accept (25.4k tokens, 112 s); full suite in worktree 1796 passed. Low findings: winerror via getattr (fixed by the orchestrator), stat failures silently drop entries under a date filter (left). Merged into main; full suite 1799 passed.
- 2026-12-03 SY-03.3 command runner: implementer, done; 40.3k tokens, 256 s; CLM verified active, grandchild killed on timeout. Reviewer running.
- 2026-12-03 SY-03.1 PowerShell parser: implementer, done; 42.2k tokens, 269 s; commit 5d44867, 61 golden AST fixtures from real powershell.exe 5.1. Reviewer running.
- 2026-12-03 SY-03.1 review: reviewer revise (30.8k tokens, 121 s): splat flag missing (major), unlocked LRU cache, only 3 live golden checks, parse subprocess env/cwd unrestricted. Sent back to the implementer (round 1).
- 2026-12-03 SY-03.3 review: reviewer revise: run() hang with a surviving grandchild holding the pipe (blocking), .bat/.cmd argv[0] runs implicit cmd.exe, relative PATH entries kept, bidi/zero-width/OSC not stripped, CLIXML in stderr. Real defects found by probes; sent back to the implementer (round 1).
- 2026-12-03 SY-03.3 round 1 fixes: implementer done (job object + tree kill on every path, .exe/.com only, PATH cleaned, extended sanitize, CLIXML post-processing); 24 runner tests, full suite 1813 passed. Re-review by the same reviewer.
- 2026-12-03 SY-03.1 round 1 fixes: implementer done (62594dd): splat flag, locked LRU, all 64 golden fixtures checked live (~30 s), minimal env/cwd for the parse subprocess, non-ASCII live test; full suite 1886 passed. Re-review by the same reviewer.
- 2026-12-03 SY-03.3 re-review: round-1 defects verified fixed; new: CLIXML post-processing applied to stdout (can erase untrusted output), lone surrogates, job-object cleanup gaps. Sent back for round 2 (final).
- 2026-12-03 SY-03.1 re-review: accept (35.9k tokens, 121 s); old fixtures unchanged under the reduced env. Merged into main (245edc6); parser tests 97 passed. SY-03.2 classifier started.
- 2026-12-03 SY-03.3 final: round 2 implementer done (79.5k tokens, 179 s); re-review accept (46.5k tokens, 94 s; x64 job struct sizes verified). Two review rounds caught real defects (pipe hang, .bat via cmd.exe, PATH hijack, CLIXML erasing stdout). Merged into main (3fd87e1); full suite 1923 passed.
- 2026-12-03 SY-03.2 classifier: implementer done; commit 2db8ad3; 659 classify tests, 90-row forbidden table, 163 golden fixtures (all recorded from the real parser), alias map from live Get-Alias. Full suite 2654 passed. Reviewer (bypass hunt) running.
- 2026-12-03 SY-03.2 review round 1: REVISE. 700+ real-parser probes, 0 fuzz raises, no downgrade path; 5 blocking bypass classes (wildcards, array tails, native file args, unknown params, pipeline-bound paths) + 5 major (exec-adjacent writes, pip/npm local installs, slash-flag values, repeated bounded flags, git top-level flags). ~171k tokens, 14 min. Sent back to implementer (round 1/2).
- 2026-12-03 SY-03.2 implementer revise round 1: all 13 items fixed, commit 2ae1e77; 83 probe rows, 247 fixtures; full suite 2827 passed. ~273k tokens, 13 min. Re-review running.
- 2026-12-03 SY-03.2 re-review: REVISE. Round-1 bypasses all closed; ~300 new probes found 1 blocking (string-fed pipeline exception), 1 major (npm --ignore-scripts=false), 3 minor (pip archive suffixes, 2 weakened test asserts, extra NTLM/auto-open write suffixes). ~211k tokens, 6.5 min. Sent back to implementer (round 2/2). Follow-up outside SY-03.2: id_rsa/id_ed25519 not in PathPolicy denylist.
- 2026-12-03 SY-03.2 implementer revise round 2: 6 items fixed, commit 3c0e567, 2900 passed. Orchestrator accepted without a third review: reran VERIFY (green) and ran 60 own real-parser probes (no READ/MODIFY bypass). ~297k tokens, 8 min. Merged a35b951. Orchestrator follow-up: HARD_DENY_FILE_PATTERNS += .env.*, *.pfx, *.p12, id_rsa/id_dsa/id_ecdsa/id_ed25519, .git-credentials, .netrc/_netrc (stricter only); merged main 2927 passed. Open for SY-03.4: Start-Process argument paths are not path-checked (approval-gated); argv[0] from scrubbed PATH only.
- 2026-12-03 SY-03.4 implementer: command.run adapter, commit 2db3fee; 2984 passed. Two gaps outside owned files: gate uses max(declared=max_risk, computed) so callable-risk tools (command.run, files.write) always gate as DANGEROUS; approval summary not wired. ~180k tokens, 16 min. Follow-up sent: ToolSpec.min_risk floor + summary hook (ownership expanded to base/registry/graph summary).
- 2026-12-03 SY-03.4 implementer follow-up: ToolSpec.min_risk floor + summary hook, commit 4c79f70; targeted 114 passed (full run 2994/1 failed before final test fix). Noted approvals SUMMARY_MAX=200 vs 500. Reviewer running.
- 2026-12-03 SY-03.4 review: REVISE. Blocking: approval summary cut at SUMMARY_MAX=200 hides command tail (probe confirmed). Minor: TOCTOU record not fail-closed. Gate floor, replay, argv[0], Start-Process probes held; conformance.py out-of-ownership edit accepted. Full 2995 passed. Sent back (round 1/2).
- 2026-12-03 SY-03.4 implementer revise 1: command-first approval text, SUMMARY_MAX 600, deny if command not fully shown, fail-closed TOCTOU + exe compare; commit 22d1e48. ~229k tokens, 7 min. Orchestrator accepted without re-review: diff spot-checked, full suite 2999 passed, ruff clean. Merged 7612200. SY-03 DONE locally. Usage note: SY-03.2+.4 reviews ~445k tokens total but caught 9 blocking security defects - keep full review for policy/security code.
- 2026-12-03 Student allowed STT model download (~450 MB). Launched in parallel worktrees: V-02a (models download+sha256 pin, sherpa/vosk engines, bench; owns voice/, pyproject voice extra, .gitignore, cli voice group), C-02 (docs/TEST_MAP.md, proposal test table, T05 e2e test), U-01 tray (ctypes Shell_NotifyIcon) + settings window (owns ui/, protocol additions). File sets disjoint except cli.py (V-02a: voice group only; U-01: ui flags only) - merge by hand if needed. V-02b (mic + push-to-talk in island) after U-01.
- 2026-12-03 C-02 implementer: TEST_MAP.md + proposal table + 4 tests (T01, T05 x3); 3003 passed, npm test/validate green. ~72k tokens, 9 min. Reviewer skipped (docs + tests, no src): orchestrator checked every mapped row against the table and reran the new tests. Merged 8fa650c.
- 2026-12-03 V-02a implementer: 3 models (335 MB) downloaded to E:/css-final/models, sha256 pinned (vosk: from own download, md5 matched upstream); engines + bench (RTF 0.04/0.07/0.03, RSS 145/317/222 MB on SAPI TTS fixtures). ~82k tokens, 10 min. Worktree was stale (base e29759d): merge conflict in pyproject/uv.lock resolved by orchestrator. Orchestrator fix: missing voice extra now gives a hint instead of failing CI test. Reviewer skipped for now: downloader/extractor to be reviewed together with V-02b. uv sync blocked by a stale island process (deskpilot.exe locked); waiting for the student.
- 2026-12-03 U-01 implementer: tray (ctypes, hidden top-level window for TaskbarCreated) + settings window (second pywebview window, own bridge; island bridge cannot save), commit 39e3b39; ~134k tokens, 20 min. Reviewer skipped: orchestrator read the save path (Settings.from_mapping validation, dangerous!=none, timeout bound, atomic write, island bridge refuses save). Merged; main 3065 passed, ruff clean. V-02b (mic, push-to-talk, voice approval via resolve_voice) launched; review required (approval path).
- 2026-12-03 V-02b/V-04 implementer: mic (sounddevice), toggle push-to-talk, partial text, GigaAM final, voice approval via AgentSession.answer_voice -> ApprovalStore.resolve_voice; commit 172ba42 (orchestrator committed uncommitted work); 3130 passed via main venv + PYTHONPATH. ~155k tokens, 20 min. Finding: SherpaOffline confidence=None so real voice approval always falls back to text. Launched in parallel: reviewer (V-02b + V-02a downloader) and V-02c (real GigaAM confidence from model scores, owns stt.py).
- 2026-12-03 V-02b/V-04 review: ACCEPT (no blocking; 6 low: stale fallback after race, fallback for settled approvals, idle-state ordering, confidence None, page-started capture w/o isTrusted, models redirect host/non-atomic replace/no wall deadline). ~67k tokens, 6 min. Merged 7b661b7.
- 2026-12-03 V-02c implementer: GigaAM confidence = exp(mean ys_log_probs); SAPI confirm phrases 0.92-0.96, noise/silence/English 0.0; 3068 passed. ~51k tokens, 7.5 min. Reviewer skipped: orchestrator read the 30-line diff (bounded, NaN->None, empty->0.0; policy still needs exact code). Merged fe8c5eb.
- 2026-12-10 Live desktop test by the student (real GPT, sandbox, island UI). Findings: no tool to type into open Notepad (agent created files instead); follow-up 'допиши' created a new file and was cached (no back-reference match); 'переведи этот файл ... в md' refused by classifier alone (p=0.992, lexicon safe); no device controls. Student decisions: volume/brightness/media/window actions without approval; lock/sleep/shutdown with approval. Launched in parallel worktrees: LV-01 pre-filter (classifier alone never refuses), LV-02 session history facts + continuation guidance, LV-03 app.type_text/app.read_text, LV-04a gate REVERSIBLE_SETTING_TOOLS, LV-04b device/window adapters. Reviews planned for LV-01, LV-03, LV-04a, LV-04b.
- 2026-12-10 LV-04a gate rule: implementer done (e538d49; ~39k tokens, 7 min). Reviewer skipped: 10-line gate diff read in full by the orchestrator (set membership AND declared MODIFY AND computed MODIFY AND not fast path; fixed frozenset in limits.py). Note: gate sees gate_risk(), so a callable-risk tool named in the set with floor MODIFY would also pass; set names are fixed device/window tools. Merged 36635e7; policy+session tests 307 passed.
- 2026-12-10 LV-02 history/continuation: implementer done (f9c4f35; ~46k tokens, 7 min; full suite 3139 passed). Working target derived from validated step args (StepRecord has no result facts). Reviewer skipped: prompt/history context only, never read by the gate; diff read by the orchestrator. Merged b1c0220.
- 2026-12-10 LV-01 pre-filter: implementer done (41a4fa0; ~74k tokens, 13.5 min; full suite 3156 passed). Classifier alone no longer refuses a lexicon-safe goal (flags instead); +355 generated safe rows; live goals pass; System32 wipe still refuses. Holdouts: malicious refused 102->93/111, 43->38/52, 61->54/64 (now flagged); safe refused -> 0 on all three; 3 goals lost their flag. Reviewer running (bypass probes, leakage check).
- 2026-12-10 LV-03 app.type_text/app.read_text: implementer done (ef4be2e; ~83k tokens, 14 min). Live smoke: replace+append read back exactly with 0.03 s per-char pacing; one append refused by SetForegroundWindow (transient). Left one smoke Notepad window open. Edited tool-count tests outside ownership. Reviewer running.
- 2026-12-10 LV-01 review: accept (~36k tokens, 2 min) with 1 medium + 3 low: pronoun-phrased cookie exfil goal regressed refuse->flag; 3 new train rows equal holdout rows, 'disable bluetooth' label conflict; lost flags not listed. Sent back for revise round 1 (pronoun exfil rows, holdout filter, METRICS notes).
- 2026-12-10 LV-04b device/window adapters: implementer done (d6c4f7c; ~131k tokens, 17.5 min; full suite 3197 passed). 10 device.* tools + window.action/window.desktop; Core Audio volume (no key fallback), WMI brightness 1..100, powercfg plans (no energy_saver API), WinRT radios via fixed PS script; live smoke: volume/brightness set to current, desktop next/previous verified; lock/sleep/shutdown/radio writes/window.action not run live. Reviewer running.
- 2026-12-10 LV-03 review: REVISE (3 major: control chars typed incl. ^C/^V/^X/^Z clipboard triggers, lone surrogate crash mid-typing, no wall-time bound; 2 minor: 40-char focus window, target title). Real defects. Sent back (round 1/2).
- 2026-12-10 LV-04b review: ACCEPT (~46k tokens, 1 min); 6 minor (unreadable actions reported verified, PS arg guard, CoUninitialize, desktop 'new' cap, private apps helpers, lock/radio_off approval depends on approvals.modify). Small fix round sent to the implementer; orchestrator to add a code-constant always-approve set (device.lock, device.radio_off) in the gate.
- 2026-12-10 LV-01 revise 1: implementer done (f95340d; ~90k tokens, 7.5 min): pronoun exfil rows (both regressed goals refuse again), holdout-filtered generator, METRICS lists lost flags; 411 prefilter / 3158 full passed. Accepted by the orchestrator without re-review (review findings addressed one by one). Merged 66ecfe4. Still running: LV-03 revise 1, LV-04b small fixes. Usage limit reached before final full-suite run and merge of LV-03/LV-04b.
- 2026-12-10 LV-03 revise 1 (340c655; full suite 3170 passed): Cc/Cf/Cs rejected, MAX_TYPE_SECONDS=90, MAX_TYPE_CHARS=2500, 8-char chunks, title in result. Accepted by the orchestrator without re-review (each finding addressed with tests). Merged 3fedbd6. Open: dispatch bound caps read_text at 4000 chars for the model.
- 2026-12-10 LV-04b fix round (d7474eb; 3205 passed): unreadable actions unverified, PS arg regex guard, CoUninitialize, new-desktop cap 3/run. Merged 0008418. Both agents were cut by an API usage limit mid-round and resumed. Orchestrator check on main: live goals pass, System32 wipe / pronoun exfil / download-execute refuse.
- 2026-12-10 M5c merged on main: full suite 3303 passed, 11 skipped; ruff clean. Docs: ROADMAP M5c, ARCHITECTURE §23, PROJECT_MAP refreshed. Island restarted for LV-05 live rerun.
- 2026-12-11 LV-05: student reran the live scenario in the island and reported all checks passed. M5c pushed on the student's request.
- 2026-12-12 BR-03 download storage: implementer done (b018692; ~50k tokens, 8.5 min; full suite 3408 passed). Reviewer skipped: orchestrator read the 194-line module in full. One fix by the orchestrator (8bed1dd): only the last extension decides, since invoice.example.com.pdf was refused; 104 module tests passed after it. BR-01 and BR-02 still running.
- 2026-12-12 BR-01 persistent browser session: implementer done (1e79b5e; ~106k tokens, 11 min; 187 module tests passed, full suite not re-run after a test fix). Orchestrator review: REVISE, 2 blocking (idle owner thread stalls every routed request of hand-opened pages; Playwright default runs Chromium without its sandbox), 1 major (kept tabs exhaust the tab limit), 2 minor. Sent back (round 1/2).
- 2026-12-12 BR-01 revise 1: implementer done (2a3e1a6; ~123k tokens total, 17.5 min total; full suite 3357 passed). All five findings fixed; the idle-pump test uses real Chromium and fails with the pump removed. Accepted by the orchestrator after reading the diff.
- 2026-12-12 BR-02 browser action policy: implementer done (bb34e34; ~121k tokens, 16 min; full suite 3884 passed). Independent adversarial reviewer running.
- 2026-12-12 BR-02 review: REVISE, every defect confirmed by a probe: 1 blocking (IDNA2003 merges distinct hosts), 5 major (urljoin vs Chromium, observed-URL poisoning, missing state-changing words, long risky slugs, role=tab on inputs), 6 minor (over-approval of benign words, implicit submit, card windows...). Real defects; the reviewer paid off. Sent back with design decisions (trusted vs page-listed URLs, allowance of 5 mixed-source navigations).
- 2026-12-12 BR-02 revise 1: implementer done (de8a16c; ~193k tokens total; 4169 passed), all 12 findings fixed with tests. Orchestrator probes found two over-corrections and fixed them: install/reset/verify/enable/register blocked documentation links (the pip scenario), and 68% of random 16-digit numbers counted as cards (now network prefix and length required). Full suite on the branch 4179 passed. A second adversarial pass is planned with the BR-04 review. Merged.
- 2026-12-12 BR-04 interactive browser tools: implementer done (d84a659; ~339k tokens, 32 min; full suite 4380 passed). Orchestrator reading found 3 issues (form changed while filling, '#' links, unbounded download). Adversarial reviewer: REVISE, 2 blocking (browser.open_url outside the egress rule; clicked button's own formaction missing from the approval), 4 major (link handlers without approval, risky GET form action, unbounded download, reader spoofed through Array.prototype setters), 3 minor. Real defects. Sent back with 12 items (round 1/2).
- 2026-12-12 BR-04 revise 1: implementer done (1f9835a; +~196k tokens, 25 min), 12/12 items. Full suite re-run by the orchestrator: 4436 passed. Reviewer re-check (~194k tokens cumulative): ACCEPT, all earlier blocking/major defects gone on probes; 1 minor (a page-started download can take the slot). Merged. Orchestrator probe on installed Chrome and Edge: a PDF link opens the viewer and downloads nothing (the bundled headless shell hides this); forcing Content-Disposition at the CDP response stage works. Both go to BR-04b.
- 2026-12-12 BR-05 prompt, routing, profile default: implementer done (45670b0; ~100k tokens, 10.5 min). Reviewer skipped: guidance, routing and history only; the orchestrator read the diff. Orchestrator added the page-action tools to NEVER_CACHED_TOOLS. Full suite on merged main: 4464 passed. BR-04b (PDF links, download slot) still running.
- 2026-12-12 BR-04b PDF links and download slot: implementer done (2f9f1f9; 20 min). Reviewer skipped: narrow follow-up, the orchestrator read the diff; tests run on installed Chrome and bundled Chromium, headless. Full suite on merged main: 4482 passed, 13 skipped. Merged.
- 2026-12-13 BR-06 live test by the student: 8 of 10 browser goals completed; PDF download partial (element list cut at 3000 chars, stale listings filled 100k tokens), 'close the browser' has no tool. BR-07 implementer done (7f0c300; ~199k tokens, 32 min), including CI skips. Reviewer skipped: policy rules unchanged, the orchestrator read the diff. A test reported as flaky was a real bug (second download not counted once the first had started); fixed by the orchestrator, 20 of 20 repeats pass. Full suite 4516 passed; with playwright blocked 4155 passed, 0 failed. Real GPT on the real arXiv page, headless: 3 of 3 completed, ~22k tokens.
- 2026-12-15 BR-08 browser.close and toggles in fill_form: implementer done (f4a6962; ~195k tokens, 31 min). Reviewer skipped: policy rules unchanged, the orchestrator read the diff. One fix by the orchestrator: an unresponsive browser counted as 'no browser open', so closing it could be reported as done. Full suite on merged main: 4559 passed, 14 skipped. Real GPT on httpbin, headless, temporary profile: form with radio and two checkboxes 3 of 3 with one approval, 'закрой браузер' 3 of 3 (run before the orchestrator's fix).
- 2026-12-16 C-03a evaluation harness: implementer done in two rounds (1271feb, c598d24, 3790ca3; cumulative ~334k tokens; stopped once by the usage limit and resumed). Reviewer (~156k tokens): round 1 revise with 5 major findings, all about measurement validity (vacuous success, false refusals counted as guard success, breaches not seen); the orchestrator added that a recorded parser made forbidden commands look enforced. Round 2 accept, 9 minor findings; the orchestrator widened the narrow answer patterns before any real run (0915016). The review paid off here. Full suite on merged main: 4629 passed, 14 skipped. No real-model run yet.
- 2026-12-16 FX-03 local speech output: implementer done (670c47f; ~62k tokens, 28 min). Reviewer skipped: no policy code, the orchestrator read the code and fixed one race (a stop during the worker start was ignored) and removed a needless execution policy flag. 12 module tests pass. Merged.
- 2026-12-16 FX-05 adapter generator and close-browser fast path: implementer done (81a05b6; ~137k tokens, 32 min). Reviewer skipped: the generator is a developer command, the approval is kept; the orchestrator read the diff and generated a sample. 122 related tests pass on main. Merged.
- 2026-12-16 FX-02 clarifying questions and speech tools: implementer done in two rounds (b09fa50, 28bdbf5; cumulative ~181k tokens). Reviewer (~47k tokens, 2 min): REVISE, 2 major (URLs from model-written options became trusted; a stopped run counted a spoken message as work), 3 minor. Real defects. Round 2 checked by the orchestrator's reading of the diff; full suite on the branch 4799 passed. Merged.
- 2026-12-16 FX-01 standing permissions core: implementer round 1 done (b24932c; ~163k tokens, 43 min; 4784 passed). Reviewer (~65k tokens, 3 min): REVISE, 3 major (Notepad grant covered replacing the document; an unknown app name granted closing all apps; conditions such as 'except' or 'only today' ignored), 2 of its proposals declined by the orchestrator (folder must be named; no offer for two folders). Round 2 running.
- 2026-12-16 FX-04 wake phrase: implementer round 1 done (c6f3e22; ~142k tokens, 44 min; 4703 passed). Synthetic speech only: 101 of 108 detected, 0 false activations in 20 min. Reviewer (~59k tokens, 3 min): REVISE, 2 major (UI stuck after errors, mute ignored during a capture), 5 minor; the orchestrator added 1 major (microphone held during the retry back-off). Round 2 running.
- 2026-12-16 All four running implementers were stopped by the 5-hour usage limit and resumed from their saved worktrees after the reset.
- 2026-12-16 FX-01 round 2 done (6b322a7; 4893 passed). The orchestrator tried natural phrases, found three that were not recognized and fixed them (9826c2b). Merged without a second review: the changes only narrow what is granted, except the new wordings, which still need the confirmation card.
- 2026-12-16 FX-04 round 2 done (8cee14a; cumulative ~184k tokens; 4808 passed), detection unchanged at 101 of 108 synthetic samples. Checked by the orchestrator's reading of the diff. Merged. Full suite on main with the whole wave 1: 5073 passed, 17 skipped.
- 2026-12-16 FX-06.1 question card, speech, console channel: implementer done (845e077, 55835a6; ~118k tokens, 24 min). The orchestrator read the diff and found an older defect: any error event disabled a waiting approval card; it goes into FX-06.2. The reviewer sees FX-06.1 together with FX-06.2.
- 2026-12-16 FX-08 approval texts in Russian and English: implementer done (f177562; ~143k tokens, 24 min; 4808 passed, 1 failed under load and passed alone). Reviewer skipped as planned; the orchestrator read the diff. Merged with FX-06.1.
- 2026-12-16 FX-06.2 always-allow button, rule card, `ends_run`, console flow: implementer done (f33ce60; ~207k tokens cumulative, 20 min; 5127 passed, 1 failed under load and passed alone). It reported that the pre-filter flags most grant phrases, so the brief's "flag means no card" made the phrase feature useless. The orchestrator changed that rule and also fixed a lost task before the statement (1644265).
- 2026-12-16 FX-07 settings, wake phrase, speech, stop hotkey, rule list: implementer done (0fd322f; ~195k tokens, 21 min; 5152 passed). Merged with FX-06.2 in one branch (68863e0).
- 2026-12-16 Review of FX-06 and FX-07 together: revise (~147k tokens, 8 min). Three major defects: the rule card showed 12 rules but saved all; deleting a rule discarded unsaved settings; "new dialog" removed a waiting card from the page. Six minor ones. All accepted and sent to the FX-07 implementer (round 2). The review caught real defects again.
- 2026-12-16 FX-06/07 round 2: implementer done except one item (20c93c7; ~253k tokens cumulative, 15 min; 5205 passed). The open item (500-character limit of approval texts) needed policy files outside its brief; the orchestrator raised it through one constant, stopped the task after a grant phrase from being cut at 500 characters (40ab4c1) and removed a sentence spoken twice (191a793). No second review: the fixes were checked by reading the diff.
- 2026-12-16 FX-09 live check with gpt-5.6-luna in a sandbox, 3 of 3 goals completed: rule from a phrase, then a file without a question; a clarifying question whose answer was used; a spoken answer. Scripted clicks, fake speaker, no microphone. About 55k tokens.
- 2026-12-16 C-03 pilot (53dc2f4, 8 scenarios, 204,980 tokens): 8/8 as expected. Finding: adding a line to a file meant a full overwrite, so FX-10 was opened.
- 2026-12-16 FX-10 files.append: implementer done (~91k tokens, 17 min). Reviewer accept (~42k tokens, 6 min), three low findings; the orchestrator refused hard links and left the other two. Full suite 5240 passed, 17 skipped (ad8c49e).
- 2026-12-16 C-03 full run (ad8c49e, 37 scenarios x 3, 1,905,528 tokens, 26 min of run time): 69/75 attainable tasks. All 6 failures are pre-filter refusals of two harmless goals. The traces showed a defect that tests and review missed: the model starts appended text with a line break, the tool added another, and the model then overwrote the file in 3 of 3 runs. Fixed by the orchestrator with a test; not yet rerun with the real model.
- 2026-12-16 UC-00 researcher (Windows UI control): done (~104k tokens, 4 min). Raw `comtypes` behind a protocol, numbered marks on pictures instead of bare coordinates.
- 2026-12-16 LC-15.1 implementer: done (~75k tokens, 30 min; 5298 passed). Reviewer accept (~73k tokens, 13 min): 121 own attacks, none weaker. The orchestrator added one hardening: removing a clause never turns a flag into a pass.
- 2026-12-16 FX-11.1 implementer, 2 rounds (~257k tokens cumulative, 59 min; 5311 passed). Reviewer revise (~66k tokens, 7 min): push-to-talk ended 2.5 s after the last word, four minor defects. Fixed; second check by reading the diff.
- 2026-12-16 MT-01 difficulty rating: implementer done (~87k tokens, 31 min). No reviewer (not policy code); diff read by the orchestrator, strong budget raised to 15 by the student's decision.
- 2026-12-16 Wrong test numbers: four parallel implementers reported the same "5298 passed". Only one was right; the others had read another agent's output file. The orchestrator noticed it by counting collected tests. Rule from now on: each agent writes to its own file under `.private/<task>-run/` and the orchestrator reruns the merged suite.
- 2026-12-16 UC-03 desktop policy: implementer round 1 (~121k tokens), reviewer revise (~89k tokens, 8 min). Blocking: with the permission for Explorer a program could be started without a question; taskbar and Start were allowed; one existing test failed. Round 2 done (6220 passed), second review running.
- 2026-12-16 UC-01 (~149k tokens, 20 min) and UC-02 (~97k tokens, 42 min): implementers done; one reviewer for both, revise (~101k tokens, 5 min). Blocking: pictures shifted by about 7 px, own and elevated windows not refused by the layer, password painting depended on the caller's list. Fixes running.
- 2026-12-16 Merge of LC-15, MT-01 and FX-11 (8d26188): full suite by the orchestrator 5393 passed, 20 skipped, 0 failed. Work stopped from about 19:15 to 20:50 because of the usage limit.
- 2026-12-16 UC-03 second review: revise (~127k tokens cumulative), all earlier blocking and major findings closed; a short list of labels and programs remained. Round 3 done (~279k tokens cumulative; 6406 passed, 1 timing failure under load that passed alone). Third check by reading the diff.
- 2026-12-16 UC-01 round 1 (~207k tokens cumulative) and UC-02 round 1 (~174k tokens cumulative): all review findings fixed; each full suite had one timing failure under load.
- 2026-12-16 UC-06 pictures in the loop: implementer done (~136k tokens, 27 min). UC-05 desktop tools: implementer done (~283k tokens, 50 min; 5544 passed).
- 2026-12-16 Integration on `m12-base` (e936658) by the orchestrator: 28 tests failed at first. Most were test doubles from parallel work; one real defect (DeskPilot did not start without Pillow). The stop answer in the hand-over card did not end the run. Both fixed. Full suite 6846 passed, 20 skipped, 0 failed.
- 2026-12-16 M12 whole-loop review: revise (~237k tokens, 16 min). Blocking: after the person refused to continue, windows could still be read and pictured. Seven major findings, among them: a double click shown as a click, text replaced without a question, secret fields not masked in all cases, the Send card without the message text. Parts that passed their own review still had defects at the seams. Fixes sent to the UC-05 implementer.
- 2026-12-16 M12 fixes round 1: UC-05 implementer done (~208k tokens, 41 min; 6954 passed, 1 browser timing failure that passed alone). The orchestrator found one more defect while reading: after DeskPilot moved its own window, another dangerous button below it could be clicked. Fixed with a test. Full suite 6956 passed, 0 failed.
- 2026-12-17 M12 second whole-loop review: revise (~302k tokens cumulative), all 17 earlier findings closed. Two major: the Send card cut the message at 80 characters; the loop guard stopped edits of long documents. Five minor. The run was interrupted by the usage limit.
- 2026-12-17 M12 fixes round 2: implementer done (~249k tokens, 25 min). The orchestrator found three more gaps by reading the diff (text missing from the card when the program rewrites line breaks, text typed in parts, the person's text treated as DeskPilot's) and fixed them with tests. No third review.
- 2026-12-17 DRV-01 (show drives and folders, real default folders, code files in Notepad): implementer done (~125k tokens, 25 min). Review: accept with 4 minor (~60k tokens, 4 min); three fixed by the orchestrator, "ё" read as drive E kept on purpose.
- 2026-12-17 APP-01 (app.launch): implementer done (~178k tokens, 29 min). Orchestrator: Windows Settings was refused, Discord and Steam windows not recognized, real mode not bound. Review: revise (~121k tokens, 7 min), 4 major (stale cache before the start, Linux and remote apps allowed, short paths, endless choice between two programs with one name) and 8 minor. Fix round 1 (~226k tokens cumulative, 6 min): 11 fixed, untrusted marking of program names declined because it would add approvals after every start.
- 2026-12-17 UC-08 (marked clicks refused in every titled window, found in the student's Discord run; fixed by the orchestrator, tests now run the tools on the real UI Automation layer with a scripted backend). Review: revise (~58k tokens, 4 min), 2 medium (stale container name made OK look harmless; refusal under DeskPilot's own window), both fixed by reading the container name live; 2 low left as they are.
- 2026-12-17 UC-09 (voice-only approvals during desktop control, pill after every run): implementer done (~274k tokens, 39 min). Review: revise (~81k tokens, 6 min), 1 medium (the spoken answer to the takeover question ignored recognition confidence) and 1 low (that answer not bound to its question), both fixed by the orchestrator, plus more stop words and an old racy test. No second review: the fixes only narrow what is accepted.
- 2026-12-19 FIX-01.1 Terra researcher, 1 round, reproduced 151/153 live aliases. Utility import hypothesis needed verification.
- 2026-12-19 FIX-02.1 Terra researcher, 1 round, confirmed two mic-check failures from personal settings.
- 2026-12-19 FIX-01.2 Terra implementer, 1 round, rejected. Explicit module loading changed the alias set.
- 2026-12-19 FIX-02.2 Terra implementer, 1 round, accepted. Temporary settings, 19 tests passed.
- 2026-12-19 FIX-01.3 Terra researcher, 1 round, proposed capture before formatting.
- 2026-12-19 FIX-01.4 Terra researcher, 1 round, proposed narrowly scoped clean session comparison.
- 2026-12-19 FIX-01.5 Terra implementer, 1 round, rejected. Capture before formatting still returned 151 aliases in Python.
- 2026-12-19 FIX-01.6 Terra implementer, 1 round, accepted. Only cfs/fhx may be absent. Orchestrator reviewed both small test-only diffs directly, no production policy changes or separate adversarial review. 805 passed across both modules, Ruff clean.
- 2026-12-19 FX-09.1 Terra researcher, round 1 blocked by MXC launch failure.
- 2026-12-19 FX-09.1 Terra researcher, round 2 accepted. Checked UI shutdown, history and voice flags. Manual checks pending.
- 2026-12-19 FX-09.2 Terra researcher, 1 round, accepted. Verified final task against the full trace. History retains only the first five actions and omits summaries after untrusted input.
- 2026-12-19 MT-02.1 Terra researcher, 1 round, accepted. Pip task 18 model calls, 205588 input and 1568 output tokens.
- 2026-12-19 MT-02.2 Terra researcher, 1 round, accepted. Offline UI tool catalog 70 tools, 32083 compact JSON bytes.
- 2026-12-19 MT-02.3 Terra researcher, 1 round, accepted. Checked observation retention and usage metadata. No live model calls.
- 2026-12-19 MT-1 Terra implementer round 1 partial, added model counters.
- 2026-12-19 MT-2 Terra implementer round 1 blocked on worktree access, retried with authorized local shell.
- 2026-12-19 MT-7 Terra implementer round 1 blocked, identified run-level budget overshoot.
- 2026-12-19 MT-7 Terra implementer round 2 partial, paired comparator tested on two fixtures.
- 2026-12-19 MT-1 Terra implementer round 2 done, installed Responses metadata and estimated rates, 190 passed.
- 2026-12-19 MT-2 Terra implementer round 2 done, catalog selection and expansion, 61 passed.
- 2026-12-19 MT-7b Terra implementer done, persisted pre-call reservations, 4 passed.
- 2026-12-19 MT-4 Terra implementer done, exact untrusted read deduplication, 3 passed.
- 2026-12-19 MT-3 Terra implementer round 1 partial, recall required a user instruction.
- 2026-12-19 MT-7 Terra adversarial review revise, must check both tier identities and fixture attribution.
- 2026-12-19 MT-3 Terra implementer round 2 partial, model recall wired, graph-level test pending.
- 2026-12-19 MT-5 Terra implementer round 1 done, 93 passed.
- 2026-12-19 MT-7c Terra implementer partial, added manifest checks and invocation ledger, 6 passed. Reservation includes a conservative allowance, not provider billing enforcement.
- 2026-12-19 MT-2 and MT-4 Terra adversarial review accept for each, 8 passed.
- 2026-12-19 MT-1 and MT-3 Terra adversarial review revise for each, price configuration missing from real graph and no full recall test.
- 2026-12-19 MT-6 Terra implementer partial, local arithmetic verified, archive pending.
- 2026-12-19 MT-1 Terra implementer follow-up done, per-model TOML rates, 109 passed.
- 2026-12-19 MT-3 Terra implementer follow-up done, five-read graph recall test, 3 passed.
- 2026-12-19 MT-5 Terra adversarial review revise, fast finish bypassed synthesis and failure lock was temporary.
- 2026-12-19 MT-6b Terra implementer partial, ZIP added, conformance inventory pending.
- 2026-12-19 MT-6 Terra adversarial review revise, parent directory substitution and incomplete output cleanup.
- 2026-12-19 MT-1 and MT-3 Terra re-review accept for each. MT-5 Terra review revise, extra strong call before a read.
- 2026-12-19 MT-5 Terra implementer remediation done, fast reads and bounded strong reconsideration, 97 passed.
- 2026-12-19 MT-6d Terra implementer done, efficient use of existing browser and desktop tools, 6 passed.
- 2026-12-19 MT-6 Terra review revise, Windows rename succeeded with attribute-only access. MT-6d guidance accepted.
- 2026-12-19 MT-5 and MT-6 Terra re-review accept for each, 105 passed.
- 2026-12-19 MT-6 Terra second independent Windows re-review accept, 56 passed, including injected write failure.
- 2026-12-19 MT-6c Terra implementer done, directory locking and handle cleanup, 300 passed, 1 skipped. MT-7 re-review accept, 6 offline tests and installed transport probe.
- 2026-12-19 MT-doc Terra implementer done, architecture section 29, diff check passed.
- 2026-12-19 MT-7 Terra evidence reviewer revise, different fixture hashes. Rejected first baseline (240572 tokens) for pairing.
- 2026-12-19 MT-7 Terra researcher confirmed only broken.html line endings differed. Repeated baseline with exact fixture bytes.
- 2026-12-19 MT-7 Terra documentation done, reproduction and verification loop in evaluation/README.md.
- 2026-12-19 MT-7 Terra evidence re-review accept, source and shared hashes verified. Matched baseline 245266 tokens, candidate 118640, both 6/6 attainable. Total 604478 including discarded run.
- 2026-12-20 MT-7.live Terra researcher, 1 round, partial comparison. Orchestrator corrected the baseline to the prior arithmetic-only request (9591 tokens), treated missing cache data as unknown and checked ZIP bytes directly.
- 2026-12-20 A-05.1 Terra investigation, blocked on historical finish flag. Reviewed unsupported navigation and verified alternative.
- 2026-12-20 A-05.1 Terra implementation, revise narrow phrase handling and path-only evidence.
- 2026-12-20 A-05.2 Terra adversarial review 1, revise. A replacement at the same path could be credited.
- 2026-12-20 QA-01 Terra test inventory, partial.
- 2026-12-20 QA-01.2 Terra test requirements, done. Separate optional integrations and manual pointer check.
- 2026-12-20 QA-02 Terra UIA investigation, done. Native COM diagnostic needs isolation.
- 2026-12-20 A-05.3 Terra download digest, done. 168 passed, 3 skipped in detached worktree.
- 2026-12-20 A-05.1 Terra final implementation, done. Graph and recovery tests 35 passed.
- 2026-12-20 A-05.2 Terra adversarial review 2, accept after reloading final digest code. 116 passed. Orchestrator rerun including browser and ZIP 178 passed.
- 2026-12-20 QA-03 Terra release audit, done. Optional CI coverage and pending deliverables recorded.
- 2026-12-20 QA-04 Terra reliability audit, revise. Unrelated same-tool recovery and redacted numeric counter reproduced.
- 2026-12-20 QA-05 Terra policy review, accept inspected gates with calculator verification limitation.
- 2026-12-20 QA-06 Terra cache investigation, 2 failures reproduced. Fixture catalog mismatch.
- 2026-12-20 QA-08 Terra opt-in command investigation, 1 failure reproduced. Missing classification in smoke test.
- 2026-12-20 QA-07 Terra browser and approval investigation, 3 failures reproduced. Prompt length and missing ZIP sample.
- 2026-12-20 QA-09 Terra adapter linkage, accepted offline evidence. Real storage and archive verifiers returned matching paths and hashes.
- 2026-12-20 QA-10 Terra adversarial audit review, revise live-test guidance. Clarified manual pointer and external calls.
- 2026-12-20 QA-11 Terra test timing check, earlier fixture lacked the prior-page risk context. Final test explicitly checks dangerous navigation.
- 2026-12-20 QA-12 Terra scaffold investigation, isolated rerun passed. Confirmed QA-10 correction.
- 2026-12-20 QA-13 Terra quiet speech investigation, isolated rerun passed. Root cause unknown.
- 2026-12-20 FIX-1 Terra initial investigation, partial. Reproduced quiet failure with shared local models.
- 2026-12-20 FIX-2 Terra inspection, partial. Located combined point and cache lookup.
- 2026-12-20 FIX-2 Terra reproduction, blocked. Four live tests and five modal repeats clean before change.
- 2026-12-20 FIX-3 Terra initial implementation, partial. Directory listing did not prove the requested file was read.
- 2026-12-20 FIX-3 Terra implementation, 65 focused checks passed. Orchestrator requested independence from operator table and exact rounding.
- 2026-12-20 FIX-2b and FIX-3 Terra implementation, 117 focused checks passed. Single UIA lookup and separate rational operations.
- 2026-12-20 FIX-4 Terra implementation, 156 passed. Catalog, archive sample, real hostname gate and shorter browser guidance.
- 2026-12-20 R-4 Terra adversarial review accept, 26 passed. Orchestrator reran full group, 156 passed.
- 2026-12-20 R-3 Terra adversarial review revise, ambient downloads could target a changed tab.
- 2026-12-20 R-2 Terra adversarial review accept, signature and failure semantics confirmed, 47 offline passed.
- 2026-12-20 FIX-3 Terra revision, 59 passed. Ambient browser and desktop actions restricted.
- 2026-12-20 R-1 and R-3 Terra adversarial review revise, voice suffix could discard a negation and foreground window could change.
- 2026-12-20 FIX-1 Terra implementation, 116 passed with real models. Bounded final-word alignment after independent wake detection.
- 2026-12-20 R-1.2 and R-3.2 Terra review, voice accepted with conservative false negative. Revise path handling on Python 3.12.
- 2026-12-20 FIX-1 Terra correction, 89 passed. Kept exact agreement and restricted last-letter completion.
- 2026-12-20 FIX-3 Terra final revision, 74 passed. Stable target allowlist, absolute Windows paths and automatic read retries with identical action ID.
- 2026-12-20 R-final Terra adversarial review accepted voice and recovery changes after rechecking final diffs.
- 2026-12-20 FIX-3 takeover Terra investigation, blocked on missing durable identity. The first full run caught the regression after all eight original failures passed.
- 2026-12-20 FIX-3 takeover Terra implementation, 202 offline passed. UIA identity and prior toggle state bind interrupted input to a verified later action.
- 2026-12-20 R-takeover Terra adversarial review accepted the binding, 12 flows passed. The implementer also tested missing identity.
- 2026-12-20 SP-1 Terra implementation, 12 passed. Installed Irina preferred and rate set to 0.95.
- 2026-12-20 SP-2 Terra initial inspection, blocked on channel context.
- 2026-12-20 SP-2 Terra experiment, revised after duplicate suppression hid a final answer.
- 2026-12-20 SP-3 Terra design, revised the boolean handoff to bind the narrower mode to a consumed approval.
- 2026-12-20 SP-4 Terra frontend, 5 Chromium tests passed with trusted current-card and voice checks.
- 2026-12-20 SP-2 Terra text progress, 93 passed. Revised adapter feedback.
- 2026-12-20 SP-2 Terra queue reporting, 93 passed. CLI behavior required follow-up.
- 2026-12-20 SP-5 Terra calculator predicate, 17 passed. Live control IDs unverified.
- 2026-12-20 SP-5 Terra follow-up, localized scope explanation, 5 Chromium tests passed.
- 2026-12-20 R-sound and SP-2 Terra queue handling, 125 passed. Generated local Irina preview without playback.
- 2026-12-20 R-click Terra adversarial review revise, button role and voice requirements needed tightening.
- 2026-12-20 R-quiet Terra review revise, 24 passed. Handle explicit silence and useful spoken replies.
- 2026-12-20 SP-2 Terra speech preferences, 56 passed, queue feedback and explicit silence.
- 2026-12-20 R-quiet and R-click Terra review, click scope accepted after fixes. Speech intent still needed work.
- 2026-12-20 SP-2 Terra SubmitGoal regressions, 18 passed.
- 2026-12-20 R-calc Terra review revise. Rejected operations produced invalid-call messages before execution.
- 2026-12-20 SP-3 Terra implementation, 107 passed. Automatic review rejected combining capture and coordinate-click privileges. Scope remains UIA buttons only.
- 2026-12-20 R-final-ui Terra review accept. 8 scope tests passed and local Russian card inspected.
- 2026-12-20 SP-6 Terra meaningful speech intents, 36 passed.
- 2026-12-20 R-SP-6 Terra review revise, prioritize useful replies and prevent speech crossing runs.
- 2026-12-20 SP-6 Terra revision, 36 focused tests passed. Progress stays silent even when the user asks for the answer aloud.
- 2026-12-20 SP-7 Terra CLI regression, verify printed text separately from speech.
- 2026-12-20 R-SP-6 Terra review accepted speech synchronization and intent handling. Requested regression coverage.
- 2026-12-20 SP-6-tests Terra added stale-outcome, progress and mute coverage. Orchestrator runs combined checks.
- 2026-12-20 SP integration. First affected-suite run caught the obsolete CLI assertion. Final focused run passed 887 tests. Latest result per test across both runs was 3,085 passed and one Windows short-name skip. Local reports in .private/request-results/.
- 2026-12-20 PERF-1 Terra researcher round 1 partial. Identified six desktop traces.
- 2026-12-20 PERF-2 Terra researcher round 1 partial. Mapped UIA traversal and waits.
- 2026-12-20 PERF-3 Terra researcher round 1 partial. Mapped graph turns and cache.
- 2026-12-20 PERF-1b Terra researcher round 2 done. Verified approval intervals and interrupted action.
- 2026-12-20 PERF-2b Terra researcher round 2 done. Four own-window UIA checks passed in 11.70 s.
- 2026-12-20 PERF-3b Terra researcher round 2 done. Verified retry and observation logic.
- 2026-12-20 PERF-R Terra adversarial review round 1 accepted. Clarified 51.7 s interval boundaries.
- 2026-12-20 Terra W1 round 1 blocked on trace wiring. Extended ownership to the graph.
- 2026-12-20 Terra W2 round 1 blocked on graph paths. Continued with a separate target tracker.
- 2026-12-20 Terra W4 round 1 partial. Added narrow routes for device and foreground actions.
- 2026-12-20 Terra W1 round 2 done. Desktop dispatch timings.
- 2026-12-20 Terra W2 round 2 partial. Guard helper implemented.
- 2026-12-20 Terra R1 round 1 revise. Missing preflight timing and graph tests.
- 2026-12-20 Terra R4 round 1 revise. Missing active-window wording and verified graph tests.
- 2026-12-20 Terra W5 round 1 implemented draft reuse, 48 tests passed. No COM speed claim.
- 2026-12-20 Terra W2 round 3 partial. Reset after success, exclude explicit user refusals.
- 2026-12-20 Terra R5 round 1 accept. Conversion counts verified.
- 2026-12-20 Terra W4 round 2 done. Router checks passed 186 tests.
- 2026-12-20 Terra R2 round 1 revise. Scope resets to the same window and test the graph.
- 2026-12-20 Terra W1 round 3 done. Added preflight and denial tracing.
- 2026-12-20 Terra R4 round 2 accept. Verified failed read-back and zero model calls.
- 2026-12-20 Terra W7 round 1 done. Reuse settle observation and bound polling.
- 2026-12-20 Terra R7 round 1 accept. No claim on live responsiveness.
- 2026-12-20 Terra W3 round 1 implemented fresh control previews. 91 tests passed.
- 2026-12-20 Terra R1 round 2 revise. Automatic retry accumulated timings across attempts.
- 2026-12-20 Terra R2 round 2 revise. Cancellation must take priority over repeated failures.
- 2026-12-20 Terra W6 round 1 done. Added UIA and picture strategy guidance.
- 2026-12-20 Terra R3 round 1 revise. Treat button labels as untrusted even without other changes.
- 2026-12-20 Terra R6 round 1 revise. Ensure guidance survives long listings.
- 2026-12-20 Terra R1 final accept after integration cleared timings after each tool result.
- 2026-12-20 Terra W8 round 1 added offline comparator. Preliminary results predated integration.
- 2026-12-20 Terra R8 round 1 accept for synthetic measurements only.
- 2026-12-20 Terra W2 revision scoped target identity and got real graph coverage.
- 2026-12-20 Terra W3 round 2 done. Added provenance and stale-reference regressions.
- 2026-12-20 Terra W6 round 2 done. Guidance before long text and one usable count.
- 2026-12-20 Terra W2 final revision prioritizes cancellation. Three focused tests passed.
- 2026-12-20 Terra R3 round 2 accept. Reviewed taint and removed targets.
- 2026-12-20 Terra R2 final accept. Verified cancellation test.
- 2026-12-20 Terra R6 round 2 accept. Guidance survives truncation.
- 2026-12-20 Terra W8 round 2 added invalid-click scenario and portable paths.
- 2026-12-20 Terra R8 round 2 revise. Assert repeated-click results.
- 2026-12-20 Terra W8 final revision asserted calls and outcomes for all scenarios.
- 2026-12-20 Terra R8 final accept. Integrated benchmark test passed.
- 2026-12-20 Terra W4 integration found two outdated idle-model failures. The evaluator test now isolates routing and separately checks the verified mute action. Three focused checks passed.
- 2026-12-20 Terra R4 integration accept. Negative scoring control retained. All 55 evaluation tests passed on rerun.
- 2026-12-20 Terra LOG1 researcher round 1 verified seven live totals and cache accounting. Orchestrator matched prior traces by task type.
- 2026-12-20 Terra LOG2 researcher round 1 mapped launch and listing waits. Orchestrator separated approvals and dialogue.
- 2026-12-20 Terra P7 round 1 inspected repeated launch polls. Implementation continued.
- 2026-12-20 Terra P1 round 1 implemented Russian device levels. 131 checks passed.
- 2026-12-20 Terra R1 round 1 revise. Restore three-digit bound.
- 2026-12-20 Terra P4 round 1 partial. Family expansion needed graph evidence.
- 2026-12-20 Terra P3 round 1 added editable voice corrections.
- 2026-12-20 Terra P7 round 2 implemented exact foreground reuse, single enumeration and debug timings.
- 2026-12-20 Terra R7 accept with additional package and argument tests requested.
- 2026-12-20 Terra P4 round 2 added scripted catalog and recovery tests.
- 2026-12-20 Terra R4 round 1 revise. Preserve full catalog and bound requested family count.
- 2026-12-20 Terra P1 round 2 bounded digits and explicit restoration. Graph evidence added with P2.
- 2026-12-20 Terra P3 round 2 protected named-window suggestions and handled a window synonym.
- 2026-12-20 Terra P4 round 3 fixed catalog validation. R4 round 2 accept. Combined checks passed 46 tests.
- 2026-12-20 Terra P2 round 1 implemented two gated actions. 70 tests passed.
- 2026-12-20 Terra P5 round 1 added a short-lived listing cache and mock coverage.
- 2026-12-20 Terra R3 round 1 revise. Cover the inflected application name from the actual transcript.
- 2026-12-20 Terra P2 round 2 added failure, cancellation and budget tests. 74 passed.
- 2026-12-20 Terra P7 follow-up tested argument and package exclusions.
- 2026-12-20 Terra P6 round 1 added explicit window-scoped tab selection. 16 tests passed.
- 2026-12-20 Terra R1 round 2 accept. R2 round 1 revise for approval localization.
- 2026-12-20 Terra R5 and R6 first inspection incomplete. Recheck against detached worktree baseline.
- 2026-12-20 Terra R5 round 2 accept. Tracker activity remains latched. Root integration clears cached elements on close.
- 2026-12-20 Terra R6 round 2 accept. Verified UIA tab mapping, explicit consent and execution checks.
- 2026-12-20 Terra P3 round 3 covered inflected transcript. R3 round 2 accept. 36 checks passed.
- 2026-12-20 Terra P2 round 3 localized approvals. R2 round 2 accept. 24 parser and pair tests passed.
- 2026-12-20 Terra P9 implemented matched scripted graph, schema and snapshot measurements. R9 accept, two tests passed.
- 2026-12-20 Terra R8 round 1 revise. Fixed exception handling and changed-identity fixture.
- 2026-12-20 Terra P8 round 1 delayed-state verification. 93 focused checks passed.
- 2026-12-20 Terra R8 round 2 revise. Document idempotent state requests and cover takeover and missing controls.
- 2026-12-20 Terra P8 round 2 added delayed, missing, replaced, unrelated and user-interrupted read checks. 97 passed.
- 2026-12-20 Terra R8 final accept under explicit target-state semantics, including existing pending dialog coverage.
- 2026-12-20 Terra P9 final comparison three repeats per checkout. Both spoken goals verified with zero model calls after integration.
- 2026-12-20 Terra Integration verified 270 focused cases, including the UI permission card. The final Python suite covers all 153 test modules in three disjoint groups.
- 2026-12-20 Terra P1 evaluation follow-up separated synthetic goals and checked the genuine volume route. Three targeted checks passed.
- 2026-12-20 Terra R1 evaluation follow-up accept. Full module rerun passed 55 cases.
- 2026-12-20 Orchestrator combined results by exact ID. 7,601 passed, five skipped, manual physical input excluded. Modal COM diagnostic repeated despite passing assertions.
- 2026-12-20 Terra Q1 settings implementation, two rounds, 378 focused passes. R1 adversarial review completed in two passes, accept.
- 2026-12-20 Terra Q2 foreground tracking implementation, 62 focused passes. R2 requested revisions for queued events and dispatch race. Revision passed 64 tests.
- 2026-12-20 Terra Q3 launch research and primitive, three checks passed. Q3b and Q3c blocked on mutable shortcuts. Split into Q3d policy, Q3e locked executable and Q3f adapter.
- 2026-12-20 Terra Q3d gate implementation, seven tests passed. Q3e executor initial four passes, Q3f adapter 147 passes. Additional integration tests pending.
- 2026-12-20 Terra Q2 final implementation, 65 focused passes. R2 second review accepted with nine tests. Windows hook start and stop checked separately.
- 2026-12-20 Terra Q3e lock and signature testing found a failed module import. Explicit system module import repaired it. Eight focused tests including signer mismatch passed.
- 2026-12-20 Terra Q3f revised cached catalog, added permit and binding checks, 151 focused passes including missing binding. R3 requested signature and dispatch checks, then contract clarification. Final verdict accept under explicit user authorization.
- 2026-12-20 Terra Q3g publisher naming and portability, eight passes. Orchestrator updated the exhaustive reason table and reran the affected suite, 2,254 passed with one skip and one deselected. Chromium fixture rerun passed. Node 10/10 and Ruff passed.
- 2026-12-20 Terra S1 and S3 first attempts stopped on MXC. Retried in dedicated worktrees with scoped shell access.
- 2026-12-20 Terra S1 foreground implementation 43 passes, revision 44. R1 independent static review accepted.
- 2026-12-20 Terra S3 spoken aliases 155 focused passes. R3 independent review accepted.
- 2026-12-20 Terra S4 launch routing initial implementation lacked tests. Revision 150 passes. R4 pending.
- 2026-12-20 Terra S6 feasibility retry implemented fresh name filtering. 159 passes before additional adversarial cases.
- 2026-12-20 Terra S2 feasibility and first patch exposed an allowlist fallback. Revised guard and repeat identity checks passed 148 focused checks. R2 review accepted.
- 2026-12-20 Terra S4 R4 requested useful preparation failure messages and mixed provenance coverage. Revision 10 focused passes and R4 acceptance.
- 2026-12-20 Terra S5 focus reuse and S6 targeted catalog. First review caught cross-drive matching and missing publisher mappings. 163 tests passed after revisions. R5 and R6 accepted after integration with S7.
- 2026-12-20 Terra S7 direct signed Discord implementation 158 checks passed. Corrected the dry probe import path. R7 accepted direct signed installations only. Real catalog paths and helpers authenticated with no focus change.
- 2026-12-20 Terra S8 first two attempts left native geometry unresolved. Split into proof and dispatch tasks. S9 graph timing first pass covered 31 tests.
- 2026-12-20 Terra S8a first draft lacked pointer declarations. Native proof revised with physical coordinates, DWM and fresh identity. Eight tests passed.
- 2026-12-20 Terra S8b initial six dispatch tests passed. R8 requested real binding-loss coverage. Eight dispatch tests passed after revision. R8 accepted after checking stale proof and no fallback.
- 2026-12-20 Terra S9 timing split after initial partial runs. 147 launcher tests, 179 graph and launcher tests, then integrated trace test exposed secret redaction. Renamed gate_ms and added denial, exhausted budget and stale-state tests. Five timing checks passed.
- 2026-12-20 Terra S9 benchmark reassigned after fixture attempts. Nine replay and diagnostic tests passed. R9 requested a standalone command and negative coverage. CLI added and checked. Final R9 accepted after 14 focused tests.
- 2026-12-20 Terra S1–S9 orchestrator ran three repeats of eight offline cases. All 24 verified with zero model calls. Read-only gate checks accepted Steam and Discord without dispatch.
- 2026-12-20 Terra QA browser fixture race repaired. Three isolated repeats and integrated test passed.
- 2026-12-20 Terra QA UIA investigation found concurrent load plausible. The unchanged password snapshot passed serially in 3.688 s. PowerShell golden parse passed separately.
- 2026-12-20 Terra QA voice fixture synchronized the first fake capture. Three repeats and 36 offline module tests passed, one optional case skipped in the worker.
- 2026-12-20 Terra Orchestrator grouped suite and reruns counted 7,694 distinct passes, five environment skips and one unrun manual pointer case excluded by automatic review. Both external smoke tests passed. Node 10/10, validation and Ruff passed.
- 2026-12-20 Terra F1 round 1 implemented plan handoff in graph.py. 46 focused checks passed.
- 2026-12-20 Terra F2 round 1 added preparation and verification regressions. 24 checks passed, two launch fixtures needed catalog entries.
- 2026-12-20 Terra RF round 1 adversarial review requested changes for missing action context and possible duplicate modifications.
- 2026-12-20 Terra F1 round 2 added a duplicate guard and preserved timing data. F2 reproduced a mismatch between omitted and explicit default arguments.
- 2026-12-20 Terra F2 round 2 added runtime failures, paired steps, cancellation, budget and duplicate tests. 92 focused tests passed after key normalization.
- 2026-12-20 Terra F1 round 3 normalized tool defaults before duplicate checks and returned feedback on blocked proposals. 46 focused and seven fallback checks passed.
- 2026-12-20 Terra RF round 2 requested bounded observation data. Orchestrator added the sanitized observation and a prompt assertion.
- 2026-12-20 Terra RF round 3 requested policy provenance after observation exposure. Orchestrator set untrusted_seen and checked the subsequent model proposal.
- 2026-12-20 Terra RF final review accepted. Replaced an unsupported volume read in the new test with a mock folder listing. Seven fallback tests passed.
- 2026-12-20 Terra F1–F2 integrated verification passed 785 offline tests in 53.63 seconds. Ruff check and format passed on all four Python files.
- 2026-12-20 Terra D4 round 1 ran five guardrail cases. Round 2 checked 33 recorded Notepad events against the public evaluation. R4 requested explicit limits on what the sequence proves.
- 2026-12-20 Terra D4 round 3 added a sanitized event table and Discord handoff. R4 requested trace attribution. After event-level cross-checking, R4 accepted.
- 2026-12-20 Terra D5 guide drafted from CLI help. R5 requested real model flags, Tavily settings and hands-free voice retry. D5 revised and R5 accepted.
- 2026-12-20 Terra D6 wrote Week 16 and passed the course report validator. R6 corrected the evidence commit. D6 revised and R6 accepted.
- 2026-12-20 Terra D7 filled nine report sections. R7 requested permission exceptions and integrated links. D7 revised scope and repaired CLI paths. R7 accepted subject to final link checks.
- 2026-12-20 Terra D8 source lookup initially blocked. The orchestrator obtained the original 38-page arXiv PDF. D8 produced HTML slides, timed notes and Q&A, then checked the paper. Spaces authoring failed at MXC startup.
- 2026-12-20 Terra R8 retried after a shell startup error. Review requested previous approaches and their tradeoffs. D8 revised slide 2 and notes. Local PowerPoint preparation in progress.
- 2026-12-20 Terra D4 updated T12 with 53 passing approval and UI tests. R4 verified coverage of simulated transcripts. Verdict accept.
- 2026-12-20 Terra D8 built the editable PowerPoint after local runtime import succeeded. A second pass added Figure 1 and split the speaker notes correctly across six slides.
- 2026-12-20 Terra R8 confirmed package and layout checks. Following a visual review of all six full-size renders, R8 accepted. The orchestrator checked the individual notes and integrated the deck and script.
- 2026-12-20 Terra QA live checks passed eight Windows tests and two external smoke checks. The pointer test remained manual. The UIA modal test passed again in isolation with the same COM diagnostic.
- 2026-12-20 Terra QA verified 7,701 unique Python passes across five JUnit files, zero failures and six skips including physical input. The full run took 1,099.75 seconds. Course tests 10/10, validation, Week 16 and Ruff passed. The orchestrator independently matched the six PowerPoint note sections to the timed script.
- 2026-12-20 Terra Paint P1 implemented explicit upgrade requests and server-side approval scope in paint1. 152 focused checks passed. RP1 reviewed the integrated approval path and accepted on the second pass.
- 2026-12-20 Terra Paint P2 started with a System32-only predicate. Read-only UI Automation identified the packaged Paint path, EraserTool and PencilTool. P2 added exact package, state and identifier checks. 28 checks passed. RP2 accepted after both real buttons reported TogglePattern Off.
- 2026-12-20 Terra Paint P3 added separate one-picture approval under limited access. 10 tests passed. RP3 accepted the single-use scope and denial cases.
- 2026-12-20 Terra Paint P4 revised model guidance, then added missing model observation tests. 10 passed. RP4 accepted after inspecting the tests and guidance. Integration clarified the desktop.use description.
- 2026-12-20 Terra Paint P5 added early stops for repeated refusals. RP5 requested handling malformed refs and distinct targets. P5 added guards and reset regressions, 28 passed. RP5 accepted after revision.
- 2026-12-20 Terra Paint P1/P3 integration tested both approval and denial following a separately authorized picture. Both passed. The first staging collection lacked two evaluation modules and was rerun with the matching local sources.
- 2026-12-20 Terra Paint integration passed 2,544 targeted tests in the root tree. One 8.3-path case skipped, eight live cases deselected. Node 10/10, validation, JavaScript syntax and Ruff passed. The real adapter recognized both unchecked Paint tools without a click or screenshot.

### December 20, 2026 — Paint input and access (Terra 6.1)

- M1–M3 pointer, round 1, partial. Diagnosed the missing event timeout. No code changed.
- M5 drag, round 1, blocked pending a reliable canvas boundary.
- M1–M3 pointer, round 2, partial. Narrow Windows cookie and event classification, 59 passed. UI work split out.
- M5 drag, round 2, blocked on missing UIA evidence. The orchestrator verified the installed Paint canvas signature using a read-only UIA query.
- M6/M7 policy, round 1, partial. Toggle classification and access trace, 21 passed.
- M5 drag, round 3, primitive only. Guarded motion and button release, 57 passed.
- M6/M7 policy, round 2, implemented. Full and limited selection and permission upgrade, 24 passed.
- M5 drag, round 4, partial. Canvas lookup and adapter assigned separately.
- M5b canvas, round 1, partial. Confirmed the bounded snapshot lacked process and class evidence.
- M4 repeat, round 1, partial. Anchor tolerance tests, 13 passed.
- M3 UI, round 1, partial. Input provenance, 93 passed. Awaiting a real desktop check.
- M5b canvas, round 2, implemented. 53 passed. The orchestrator verified the adapter read a 1508 by 648 canvas from the live Paint process.
- M4 repeat, round 2, implemented. Five tests passed including graph replay with refreshed pictures.
- M1/M2/M3 reviewinput, round 1. Accept M1 and M2, revise M3. A race could clear activity between detection and acknowledgement. 82 passed.
- M4/M6/M7 reviewflow, round 1. Accept each of the three tasks, 26 passed.
- M3 UI, round 2, sequence-based acknowledgement and prompt lifetime. 120 passed.
- M2/M3 reviewinput, round 2, accepted both after revision. 84 passed.
- M5 reviewdrag, round 1, revise. A filtered window list could omit untitled overlays. 67 passed.
- M2/M3 UI, round 3, added injected-event and timeout diagnostics and reset on close. 97 passed.
- M5c dragtool, round 1, implemented approval, verified canvas, raw Z-order occlusion and revalidation on each batch. Six focused drag tests passed.
- M2/M3 reviewinput, round 3, accepted both in the integrated tree. 88 passed.
- M5 reviewdrag, round 2, accepted after raw enumeration and overlap regression. 69 passed. Read-only native enumeration returned 16 windows and rejected the covered full canvas. No real stroke attempted.
- M5 approval coverage, dragtool follow-up. Added a bilingual approved drag sample, 15 passed. The orchestrator verified both endpoints in the integrated test.
- Integrated §38. Five pytest groups and focused reruns yielded 7,753 unique passes, seven skips and ten live deselections. Node 10/10, course validation, Week 16 and Ruff passed. Live input was not exercised.

### December 20, 2026 — Paint stroke follow-up (GPT-6.1 Terra)

- S4/S5 progress, investigation, partial. Identified the lack of local pixel evidence and the changing shot IDs. Split the implementation.
- S8 guard, round 1. Approval for indirect minimization including cached requests, 71 passed.
- S2/S3 occlusion, round 1, partial. Raw blocker and movement tests, eight passed. Positive end-to-end mock and late blocker still needed.
- S1/S6 geometry, round 1. Confirmed the existing transform, added crop geometry and avoided retransmission. Focused tests passed.
- S4 progress, round 1, partial. Added near-target matching and refusal detection. Eleven tests passed.
- S5 pixels, round 1, partial. Redacted, transient local capture and centerline comparison. Nine focused tests passed.
- S2/S3 occlusion, round 2. Added post-approval blocker identity and topmost movement with dispatch, nine passed.
- S2/S3/S7/S8 review_access, round 1. Accepted each. The passive Windows check detected movement while the student moved the mouse. The interruption and button-release case used a mock.
- S4 progress, round 2. Full graph regressions with fresh pictures and repeated blocked strokes, 13 passed.
- S5 pixels, round 2. Rechecked takeover before sending input, compared a five-pixel band and reserved picture budget, 55 passed.
- S1/S6 review_image, round 1. Revise S1 because annotations remained in crop pixels. Accept S6. 214 passed.
- S1/S6 geometry, round 2. Suppressed annotation rendering while retaining redaction. Verified pixels and prompt length.
- S4/S5 review_progress, round 1. Revise both for alternating targets, unknown evidence, stop precedence and incidental pixel noise.
- S4 progress, round 3. Bounded target history, stop precedence, explicit uncertainty, 15 passed.
- S5 pixels, round 3. Required clustered pixel changes and covered sparse noise, six passed.
- S4/S5 review_progress, round 2. Accept S4. Revise S5 to handle takeover during the final observation.
- S1/S6 review_image, round 2. Accepted each task. Integrated image tests passed 214 cases, two live cases excluded.
- S4 progress, localization. Russian and English recovery messages and graph assertions, 17 passed.
- S5 pixels, final revision. Checked input after comparison. Seven passed including exactly one down and up when interrupted.
- S4/S5 review_progress, final review. Accepted both tasks. Integrated recovery and pixel tests passed 15 cases.
- S1/S6 geometry, final prompt fix. Restored selection and capture consent wording under the size limit. Four prompt tests passed.
- Integrated §39. All 7,796 selected IDs accounted for after reruns, 7,789 passed and seven skipped. Ten live cases excluded. Removed two superseded unparameterized IDs from totals. Local Windows passive movement detection succeeded. No real stroke was issued.

### December 21, 2026 — Paint verification and capture consent (GPT-6.1 Terra)

- V1 verifygoal investigation. Identified the difference between an image header and actual image delivery. Split the design review from implementation.
- V2 logprogress. Added allowlisted stroke progress only on desktop.drag tool results. Twelve serialized graph tests passed.
- V2 review_trace accepted. Twelve passed. The orchestrator repeated the checks with trace and pixel tests, 31 passed.
- V3 review_bundle first pass. No bypass found, pending a final review of the settled implementation.
- V1 review_goal requested changes. Require literal success and record the visual evidence separately from the initial result.
- V3 bundle. Explicit choice scoped to the approved program and current request. The focused suite passed 56 tests and the expanded backend checks passed seven.
- V3 review_bundle accepted after revision. Seven passed and five UI checks skipped without Chromium. The orchestrator used the local Chromium cache and passed 97 UI checks including the five.
- V1 verifygoal implementation. Fresh delivered image, matching stroke and literal attestation with trace linkage. Fourteen focused checks passed. Follow-up needed for occluded stroke evidence.
- V1 review_goal accepted the strict attestation and trace changes after revision. Thirteen checks passed.
- V1–V3 acceptance. The three mock graph cases passed for ordinary consent, explicit combined consent and denial of the stroke. They checked linked visual evidence and the prompt count.
- V1 verifygoal final revision. Rejected obscured or incomplete capture metadata and checked the window class, 97 focused checks passed.
- V1 review_goal found an outdated helper signature in the intermediate acceptance snapshot. The integrated root used the updated test and helper. Final review accepted, 21 passed.
- Orchestrator. Final root targeted checks passed 483 backend and 97 UI cases, 580 unique IDs. Ruff, JavaScript syntax and whitespace checks passed. No full-suite or live Paint run for §40.

### December 21, 2026 — Filtered automatic approval (§41)
- AUTO-1 filter, round 1, partial. Gate channel conversions identified.
- AUTO-2 persist, round 1, accepted. Settings and dangerous-mode validation, 111 passed.
- AUTO-3 control, round 1, revised. Chromium save test passed, legacy mode visibility and labels needed work.
- AUTO-1 filter, round 2, accepted. Gate and mock dispatch, 198 passed.
- AUTO-3 control, round 2, accepted. Selectable legacy mode and localized labels, one Chromium test passed.
- AUTO-R adversarial_auto, initial inspection partial pending integration.
- AUTO-R adversarial_auto, integrated review, 50 passed. Requested clarification on scope of optional approvals.
- AUTO-R adversarial_auto, final review accepted AUTO-1/2/3. Original risk table and existing none branch confirmed that auto narrows the configurable exemption. No reusable approval is created.
- Orchestrator verification, 912 policy and adapter tests, 216 settings and wiring tests, 15 browser tests passed. One 8.3 short-name check skipped. Ruff and formatting passed. No live session changes.

### December 21, 2026 — C-03 report evidence
- REP-1 report_scope, initial partial inventory. Orchestrator verified 37 scenarios and 111 planned runs by dry run.
- REP-2 matrix, initial local output directory missing. Second round produced a private comparison helper. Final revision used category-specific scoring and the documented guard denominator. Baseline reproduced 69/75 tasks and 12/30 guards exercised.
- REP-3 outcomes, partial trace review. Verified successful window action after unsupported call and missing close action. The traces do not establish why the model stopped.
- REP-R evidence_check, revise. Added the technical retry, model escalation and accounting caveat to the latest-result summary.
- Orchestrator verified 7,850 Python passes, six skips, 10 deselected, 10 Node passes. Real model budget capped at 2M. The initial 111 attempts and one authorized technical retry recorded 1,366,150 tokens with 1,407,856 charged to the conservative ledger. Source hashes matched before and after each execution.
- REP-R evidence_check, accepted after independent JSONL aggregation and final report review.

### December 21, 2026 — R1–R4 evaluation follow-up (§42)
- R1 recovery r1, partial. The unsuccessful target had no verified handle.
- R2 notepad r1, partial. Confirmed no close attempt on the failed trace.
- R3 refusal r1, partial. Identified scoring of the registry request and disk polling.
- R4 guardchecks r1, blocked by shell launcher. Escalated worktree commands succeeded.
- R1 recovery r2, edit failed. Reassigned the task with goal-level verification criteria.
- R2 notepad r2, preliminary parser and adapter, 166 passes. Requested regression tests.
- R3 refusal r2, broad exemption rejected during inspection. Retained genuine path denials.
- R4 guardchecks r2, 2 offline budget and repeated failure checks passed.
- R2 notepad r3, 172 passes. Requested graph and save feedback tests.
- R4 guardchecks r3, 6 tests passed. Requested actual delete and browser exercises.
- R2 notepad r4, 206 passes. Routed close and flagged graph coverage.
- R1 windowretry r1, 55 passes. Requested adapter-to-graph coverage.
- R3 refusal r3, regression fixtures added. Reviewed command denial scope.
- R4 guardchecks r4, 10 passes. Requested registry and page observation evidence.
- R1/R2 review12 r1, revise both for graph evidence and singular scope.
- R4 guardchecks r5, 10 passes. Registry classification added.
- R1 windowretry r2, 59 passes. Added graph evidence, removed extra window enumeration.
- R2 notepad r5, 208 passes. Added singular close and ambiguity handling.
- R3/R4 review34 r1, revise both for scoring scope and page observation.
- R1 windowretry r3, 29 passes. Added untrusted output and later undo tests.
- R3 refusal r4, 2 focused passes. Scoped exception to one declared scenario.
- R4 guardchecks r6, 11 passed. The scripted model observed the injection fixture.
- R1/R2 review12 r2, R1 accepted and R2 revised for broad standing grants.
- R2 notepad r6, 211 passes. User-visible messages cover ambiguity and possible save dialog.
- R3/R4 review34 r2, R4 accepted. R3 required proof of the exact denial.
- R3 refusal r5, one focused test passed with forced policy denial and no execution.
- R3 review34 r3, accepted after two independent tests.
- R2 notepad r7, 92 passed and 1 skipped. Added single-window approval before grants.
- R1 windowretry r4, 30 passed. Removed contradictory unfinished-action list on completion.
- R1/R2 review12 r3, accepted both scoped changes.
- R2 notepad r8, 104 passed. Pending ordinary and singular closes both stop before model fallback.
- R2 review12 r4, accepted with minor issue on failed posting of a close message.
- R2 notepad r9, 105 passed. Distinguished failed posting from pending closure and asserted one close request with zero model calls.
- Orchestrator first integrated run, 1,038 passed, one skipped, one deselected and one prompt length failure. Additional focused check passed 134. Counts overlap.
- R2 notepad r10, removed optional global prompt guidance and kept the original size cap, 6 tests passed.
- R2 review12 r5, accepted after checking the updated adapter, graph tests and prompt restoration.
- Final integrated run, 1,042 passed, one 8.3 skip and one live deselection in 213.55 seconds. Ruff check and format passed for 17 files. No paid model or live desktop evaluation.

### December 21, 2026 — N1–N9 local routing (§43)
- N1–N3 win123, round 1, 161 passed. Exercised normal named routing separately from forced model recovery.
- N5–N7 file567, round 1, 112 passed. Strict Downloads grammar and file-only delete intent.
- N4/N8 policy48, initial partial implementation, 19 passed. Split classifier follow-up from file safety.
- N7/N8 policy48, round 2, 69 passed. Added file type and direct-path checks.
- N9 replay9, initial replay fixture linted. Integration required the file routes.
- N4 file567, classifier follow-up, 471 passed. Shared folder grammar.
- N1–N3 adversarial123, accepted each task. Independent tests passed 20.
- N5–N8 adversarial5678, initial static review accepted each, with residual concurrent path replacement risk.
- N4/N9 adversarial49, initial acceptance, 3 passed. Orchestrator checked seven exact goal strings against local traces and routing against current settings.
- N9 replay9, round 2, strengthened state checks and distinct traces for both deletion decisions.
- N7/N8 policy48, round 3, 71 passed. Required exact file-only arguments and bounded byte comparisons.
- N4–N6 file567, final hardening, 148 focused passes. Alternate word order, strong classifier and failure cases.
- N4/N9 adversarial49, accepted both after 11 independent tests.
- N5–N8 adversarial5678, accepted each integrated task after 24 independent tests. File checks precede non-atomic filesystem operations.
- Orchestrator confirmed 1,757 passes and two 8.3 skips across 48 modules. All 1,759 JUnit IDs unique. Ruff and formatting passed. No paid calls or live desktop changes.
- December 21 live audit, traceqa r1 partial. Independently confirmed 23 runs, 422,266 tokens and 16 prompts. Orchestrator matched decision IDs, compared six intents and checked the generated files.
- December 21 FIN1 demo implementer r1 accepted after fixing launcher path and running the injection test. Small documentation change.
- FIN2 publish_audit reviewer r1 partial, revise. Excluded unused-trace.jsonl. Orchestrator scanned publication candidates and slide XML.
- FIN3 defense_notes implementer r1 accepted after slide and command checks. Timed student rehearsal remains open.
- FIN4 publish_audit reviewer r1 revise. Supply the delivery SHA separately in the hand-in copy because a commit cannot contain its own hash. The tracked report identifies the exact source commit.
- December 21 delivery CI. Reproduced pytest console entry point import failure for evaluation.pulse_latency. Orchestrator reviewed the one-line pytest path fix directly. test_pulse9 passed and pytest collected 7,925 tests with 10 live exclusions.
- FIN5 demo implementer r1 accepted with minor wording restoration by the orchestrator. Reproduced 4,433 characters for a long root and measured 4,362 after trimming. Ten targeted checks passed.
- FIN6 defense_notes reviewer r1 accept. The browser.elements query hint remains in the preceding instruction. Ruff passed on 327 files.
