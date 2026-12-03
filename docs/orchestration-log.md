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
