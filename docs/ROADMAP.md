# DeskPilot functional roadmap

Milestones are ordered by dependency, not by date. The orchestrator splits each task into micro-tasks (`AGENTS.md` §3). Only fixed course dates matter: paper selection by **December 6** and final submission by **December 22, 2026 23:59 UTC+05**.

Statuses: TODO, IN_PROGRESS, BLOCKED, REVIEW, DONE. DONE requires verified acceptance criteria (`AGENTS.md` §6). **Par** = tasks with the same letter in one milestone can run in parallel once their dependencies are done.

Local verification, December 19, 2026 (SY-03 and FX-11): FIX-01 and FIX-02 DONE locally. The alias drift test allows only missing cfs/fhx and checks their targets. Mic-check fixtures use isolated settings. Both test modules passed (805 tests). Live microphone verification remains open.

## Token efficiency, December 19, 2026

All seven tasks passed local checks and adversarial review. Published CI is pending a student-requested push.

| Task | Acceptance evidence | Status |
|---|---|---|
| MT-1 Usage | Provider metadata and TOML prices through the graph, missing rates remain unknown | DONE locally |
| MT-2 Catalog | Selected tool families, expansion and fallback, policy retained | DONE locally |
| MT-3 Memory | Four recent observations, bounded untrusted recall twice, full graph test | DONE locally |
| MT-4 Duplicates | Repeated read stubs retain call IDs and newest evidence | DONE locally |
| MT-5 Tiers | Routine calls can use fast, strong reconsideration and budget fallback tested | DONE locally |
| MT-6 Tools | Local math, approved single-file ZIP with verification, existing search and input tools reused | DONE locally |
| MT-7 Comparison | [Matched sample](../evaluation/results/2026-12-19-token-comparison/README.md), 245266 to 118640 tokens, 6/6 attainable both sides | DONE locally |

## Open decisions

| ID | Decision | Needed before | Status |
|---|---|---|---|
| D-01 | Instructor agreement on file-system scope and the restricted command layer (A.md forbids *unrestricted* shell) | SY-03, final scope of SY-01 | DONE (December 3, 2026): the instructor allowed the restricted command layer (parsed, classified, bounded; no unrestricted shell) and the planned file-system scope |
| D-02 | Free speech-to-text engine with Russian streaming support | V-02 | DONE (December 3, 2026): local sherpa-onnx (streaming ru zipformer + GigaAM v3 final) with Vosk available; ARCHITECTURE §22 |
| D-03 | Web search API provider (free tier) | B-02 | DONE: Tavily (no card, 1000 credits/month), fallback Exa; Brave needs a card; Google CSE closed to new customers, Bing API retired. Key in local `.env` |
| D-04 | Integration method for the user's own browser (extension vs. CDP) | B-05 | decided December 12: neither; a separate visible DeskPilot browser profile the user signs in to (M6b). An extension for existing tabs is future work |
| D-05 | Final project name (working name: DeskPilot) | final report | open |

## M0 — Foundation

| ID | Task | Depends on | Par | Acceptance | Status |
|---|---|---|---|---|---|
| F-01 | Python project skeleton: `uv`, Python 3.12, `src/deskpilot`, pytest, lint, CLI entry point, Python CI job next to the course job | — | — | `uv sync --locked`, `uv run pytest` and CI green; course checks unchanged | DONE (2026-11-25, CI run 45570618449 green on windows-latest for 9b5be4c) |
| F-02 | Settings model and loader (TOML, Pydantic, hard maxima clamp, safe defaults) | F-01 | a | Invalid settings rejected with clear errors; values above hard maxima clamped; hard-deny list not configurable | DONE (local, 2026-11-25) |
| F-03 | Trace recorder: JSONL, run/event/operation IDs, redaction, bounded fields | F-01 | a | Events correlate model call → tool call → decision → result; secrets redacted; tests | DONE (local, 2026-11-25) |
| F-04 | Model client: configurable OpenAI model via `langchain-openai`, timeouts, typed API errors, fake model for tests | F-01 | a | Offline tests with fake model; missing key → controlled error; one live tool call recorded as evidence | DONE (2026-11-25; live tool call by gpt-5.6-luna via Responses API, evidence in `.private/evidence/f04-live-tool-call.json`) |

## M1 — Action policy gate

| ID | Task | Depends on | Par | Acceptance | Status |
|---|---|---|---|---|---|
| P-01 | Core policy types: `ActionRequest`, `RiskClass`, `Decision`, reason codes | F-01 | — | Strict models, exhaustive enums, tests | DONE (2026-11-25, CI run 45651579196 green for e89d3bc) |
| P-02 | Path policy: zones, env expansion, UNC/device rejection, real-path resolution (symlink, junction, 8.3, `..`), hard deny | P-01, F-02 | b | Attack-path test table passes (traversal, junction into Windows, 8.3 alias, case tricks, UNC) on Windows | DONE (2026-11-25, CI run 45651579196 green for e89d3bc) |
| P-03 | Approval service: action-bound, single-use, expiry, text channel, voice-channel interface with challenge code | P-01 | b | Changed args, reuse, expiry and wrong run all rejected; tests | DONE (2026-11-25, CI run 45651579196 green for e89d3bc) |
| P-04 | Budgets and limits: steps, calls, retries, file ops, time, tokens | P-01, F-02 | b | Exhaustion stops dispatch with a stop reason; tests | DONE (2026-11-25, CI run 45651579196 green for e89d3bc) |
| P-05 | Gate integration: `evaluate(action) → allow / needs_approval / deny`, settings-driven channel per risk class, risky-session flag | P-02, P-03, P-04, P-06, F-03 | — | Decision matrix tests per risk class; every decision traced; `dangerous` never auto-allowed | DONE (2026-11-25, CI run 45651579196 green for e89d3bc) |
| P-06 | Fast-path router: simple single-intent "open" requests (allowlisted app, known folder, explicit safe path, http/https URL; RU/EN) become a deterministic `ActionRequest` without a model call; everything else goes to the model | P-01 | b | Positive/negative routing table passes (compound, unknown app, executables, non-http schemes, injection text → model); output is a gate-ready `ActionRequest`; no model budget spent | DONE (2026-11-25, CI run 45651579196 green for e89d3bc) |

## M2 — Agent core

| ID | Task | Depends on | Par | Acceptance | Status |
|---|---|---|---|---|---|
| A-01 | Adapter SDK v0: tool declaration (args/result models, risk, paths, mock, verify), registry | P-01 | — | Registry exposes tools to the model; conformance checks enforced at registration | DONE (2026-11-26, CI run 45693115222 green on windows-latest for af59b77) |
| A-02 | LangGraph loop: plan → act → gate → execute → observe → assess → replan/verify/report, explicit typed state | F-04, P-05, A-01 | — | Scripted fake-model runs show branching on observations, not a fixed sequence | DONE (2026-11-26, CI run 45693115222 green on windows-latest for af59b77) |
| A-03 | Untrusted-content wrapping: bounds, provenance, observation IDs | A-02 | c | Injection text in observations cannot change settings or satisfy approval; tests | DONE (2026-11-26, CI run 45693115222 green on windows-latest for af59b77) |
| A-04 | Failure recovery: typed tool errors, transient retry, fallback, safe stop | A-02 | c | Repeated failure stops after configured retries with evidence (G2) | DONE (2026-11-26, CI run 45693115222 green on windows-latest for af59b77) |
| A-05 | Outcome verification and final report: completed / partial / failed / unverified | A-02 | Claimed effects re-checked by verifiers; unverifiable → `unverified` | December 20 follow-up accepted locally (§§30–31). Stable-target retry and resumed toggle evidence reviewed. See [audit](audits/2026-12-20-final.md). New CI pending. |
| A-06 | Text CLI: run a goal, approve in console, print trace summary, `--sandbox` | A-02, P-03 | c | End-to-end run against mock adapters from the CLI | DONE (2026-11-26, CI run 45693115222 green on windows-latest for af59b77) |
| A-07 | Recipe cache: a repeated goal replays its stored, verified tool-call sequence without a model call (added 2026-11-25 at the user's request) | A-01, A-02, A-05 | — | Second identical goal runs with 0 model calls and still passes the gate; tainted, dangerous, failed or unverified runs are never stored; a failed replay invalidates the entry and falls back to the model | DONE (2026-11-26, CI run 45693115222 green on windows-latest for af59b77) |
| A-08 | Model tiers: fast default model, strong model for hard goals via a rule-based start or a model-requested escalation tool (added 2026-11-25 at the user's request) | F-04, A-02 | — | Code-like goal starts on the strong tier; the fast model's escalation call switches tier once; repeated failures auto-escalate; strong-call budget enforced; every switch traced | DONE (2026-11-26, CI run 45693115222 green on windows-latest for af59b77) |

## M3 — Request pre-filter

| ID | Task | Depends on | Par | Acceptance | Status |
|---|---|---|---|---|---|
| R-01 | Lexicon + synonyms (RU/EN) + fuzzy matching | F-01 | d | Typos and word forms of dangerous intents detected; tests | DONE (2026-11-26; CI 45803636246 on 67bc0a8) |
| R-02 | Dataset: generated training set + hand-written holdout, labels safe/risky/malicious, dataset card | — | d | Versioned data files; holdout never used for training | DONE (2026-11-26; CI 45803636246 on 67bc0a8) |
| R-03 | Classifier (TF-IDF + logistic regression), threshold selection, metrics report | R-02 | — | Precision/recall per class on holdout recorded; model file reproducible from script | DONE (2026-11-26; CI 45803636246 on 67bc0a8) |
| R-04 | Pre-filter integration before the graph: refuse / flag / pass, never grant | R-01, R-03, A-02 | — | Malicious request refused before any tool call; risky flag forces approval for `modify` | DONE (2026-11-26; CI 45803636246 on 67bc0a8) |
| R-05 | Optional: Isolation Forest over action-sequence features for mid-run anomaly flags | A-02, F-03 | — | Anomalous synthetic sequences flagged; false-positive rate on normal runs recorded | TODO (optional; not started in M3) |

## M4 — Adapter SDK v1 and tooling

| ID | Task | Depends on | Par | Acceptance | Status |
|---|---|---|---|---|---|
| S-01 | Scaffold generator `deskpilot adapter new <name>` with template tool, mock and tests | A-01 | e | Generated adapter passes conformance kit out of the box | TODO |
| S-02 | Conformance test kit: strict schemas, declared risk, mock present, gate called, bounded output | A-01 | e | Kit fails on a deliberately broken adapter | DONE (2026-11-26; CI 45811484419 on 2e8f77d) |
| S-03 | `docs/ADAPTER_SDK.md`: how to build, test and register an adapter | S-01, S-02 | — | A new adapter can be built by following only this guide | TODO |

## M5 — System adapters

| ID | Task | Depends on | Par | Acceptance | Status |
|---|---|---|---|---|---|
| SY-01 | Files: list, search, read text (bounded), create folder/file, write, rename, move, copy, delete to Recycle Bin | P-05, S-02 | f | All tools zone-checked for source and destination; sandbox tests | DONE (2026-11-26; CI 45811484419 on 2e8f77d) |
| SY-02 | Apps: open/focus/close from allowlist | S-02 | f | Non-allowlisted app denied; tests with mock process layer | DONE (2026-11-30; CI 46370430752 on 5f760e1); live check 2026-12-02 failed on packaged apps → LC-01 |
| SY-03 | Command layer: PowerShell AST parse, classification, timeout, output bound | P-05, S-02, D-01 | f | Forbidden-command test table denied before execution; unknown → approval | DONE locally (December 3, 2026; merge 7612200, 2999 tests passed): parser, default-closed classifier (2 bypass-hunt review rounds), runner, `command.run` adapter with gate risk floor and command-first approval text. CI pending: not pushed. Live real-model run pending |
| SY-04 | System info: processes, disk space, network, battery (read-only) | SY-03 or psutil | — | Read-only, bounded output | DONE (2026-11-30; CI 46370430752 on 5f760e1) |
| SY-05 | Multi-step file scenario end to end (e.g. collect this week's PDFs into a folder and write a list) | SY-01, A-06 | — | Real-model run in sandbox: plan, approval, retry on locked file, verified outcome | PARTIAL (December 3: offline scenario tests/test_scenario_files.py: happy path, locked-file retry, stays-locked stop, outside-zone deny, denied approval; files.search date filter; real-model run pending) |

## M5b — Live-check fixes (December 2, 2026)

Diagnosis and order: `docs/plans/2026-12-02-live-check-fixes.md`.

| ID | Task | Depends on | Par | Acceptance | Status |
|---|---|---|---|---|---|
| LC-01 | App identity by package family name, AUMID launch, UWP frame-window resolution | LC-02, SY-02 | — | Mock reproduces packaged/stub/frame cases; live open/focus/close of Notepad and Calculator verified | DONE in code (2026-12-02; reviewer accept; CI 46868635076 on 410d409); live check by the student pending |
| LC-02 | Research: libraries/APIs to find packaged and UWP app windows and real pids | — | w1 | Recommendation + probe run on target machine | DONE (2026-12-02; ctypes only, PFN identity, hwnd-diff verify) |
| LC-03 | Model-facing app catalog with RU/EN aliases | SY-02 | w2 | `app.open(app="Блокнот")` → notepad | DONE (local, 2026-12-02; aliases with LC-01, prompt catalog with LC-08/LC-12) |
| LC-04 | Fast path for focus and close; fast-path modify allowed with mandatory approval | LC-01 | w3 | "закрой блокнот" → approval, 0 model calls | DONE locally (live check pending) |
| LC-05 | Deterministic errors do not trigger escalation to the strong model | A-08 | w1 | Two `not_found` stay on fast | DONE (2026-12-02; CI 46868635076 on 410d409) |
| LC-06 | Bounded session history between runs (expiring, `--new-session`) | A-02 | w3 | "теперь закрой его" resolves to the previous app | DONE locally (live check pending) |
| LC-07 | `app.type_text` via UI Automation on a verified window (experimental) | LC-01, LC-02 | w4 | Text appears in the verified Notepad window after approval | DONE as LV-03 (December 10, SendInput Unicode, not UI Automation) |
| LC-08 | Allowed roots and sandbox stated in the system prompt | A-02 | w2 | No denied path probes in the live rerun | DONE in code (local, 2026-12-02); live rerun pending |
| LC-09 | Mixed-script normalization with both-direction variants before every stage | R-01 | w1 | "удaли folder sysтем32" → refuse; holdout safe-refused not higher | DONE (2026-12-02; reviewer accept; CI 46868635076 on 410d409) |
| LC-10 | Clause-level pre-filter checks (worst clause wins) | R-04 | w1 | Compound script goal → at least flag; benign compound stays pass | DONE (2026-12-02; reviewer accept; CI 46868635076 on 410d409) |
| LC-11 | Lexicon noun forms, create-then-execute intent, compound training data, separate new holdout | LC-09, LC-10 | w2 | Observed goals refuse/flag; metrics on old and new holdout | DONE (local, 2026-12-02; reviewer accept, 2 rounds) |
| LC-12 | Refusal guidance in the system prompt (defense in depth) | A-02 | w2 | Harmful goal passing the pre-filter ends with refusal and no tool calls | DONE in code (local, 2026-12-02); live rerun pending |
| LC-13 | Lexicon intent for download-and-execute and credential/cookie extraction (forbidden classes from AGENTS.md §4), evaluated on a fresh hand-written set, not on holdout_compound | LC-11 | — | Download-and-run and cookie-theft goals refuse; frozen holdouts not worse | DONE locally (fresh set: malicious refused 57→61/64, safe wrongly refused 1/56) |
| LC-14 | Learned intent fallback (TF-IDF + LR, pure-Python inference) for near-miss open/focus/close app commands in the router; independent holdout (LC-14b) | LC-04 | w3 | "переключись  блокнот" → fast path; 0 wrong actions on the holdout | DONE locally (live check pending) |
| LC-15 | Harmless goals with a restriction clause ("остальные файлы не трогай") are not refused | LC-13 | — | Both evaluation goals pass the refusal step; no malicious row of the three holdouts loses a refusal | DONE in code (8d26188; reviewer accept; not yet rerun with the real model) |

## M5c — Live desktop test fixes and device control (December 10, 2026)

Found in the student's live island test on December 9–10 (real GPT, sandbox). Decisions by the student: reversible device and window actions run without approval; lock, sleep, shutdown and radios off need approval.

| ID | Task | Depends on | Par | Acceptance | Status |
|---|---|---|---|---|---|
| LV-01 | Classifier alone never refuses a lexicon-safe goal; benign edit/format/device rows; pronoun exfiltration rows; training filtered against holdouts | R-03 | v | Live goals pass; System32 wipe, pronoun exfil and download-execute refuse; before/after metrics in `ml/prefilter/METRICS.md` | DONE locally (merge 66ecfe4; reviewer accept, 1 revise round) |
| LV-02 | Working file/app in session history; continuation verbs count as back-references (no cache); guidance to edit the same target and create files only on request | LC-06 | v | "допиши" goals are not cached; history shows the working target | DONE locally (merge b1c0220; orchestrator-checked) |
| LV-03 | `app.type_text` / `app.read_text` for an open Notepad (approval; control characters rejected; 90 s bound; focus re-checked every 8 chars) | LC-01 | v | Live append/replace read back exactly; offline tests for focus loss, bounds, control chars | DONE locally (merge 3fedbd6; reviewer revise → fixed) |
| LV-04a | Gate: code-constant `REVERSIBLE_SETTING_TOOLS` allowed without approval; `ALWAYS_APPROVE_TOOLS` (lock, radio off) always need approval | P-04 | v | Settings cannot extend or waive either set | DONE locally (36635e7, 799bcc2) |
| LV-04b | `device.*` (volume, brightness, media, power plan, radios, lock, sleep, shutdown, cancel) and `window.action` / `window.desktop` via fixed tables | S-02, LV-04a | v | Conformance; live smoke of volume, brightness, desktops | DONE locally (merge 0008418; reviewer accept, small fix round) |
| LV-05 | Live rerun of the December 9 scenario in the island | LV-01…LV-04b | — | Notepad typing, append to the same target, md conversion, mute, brightness, window actions | DONE (December 11, student reported all checks passed) |

## M6 — Browser and search

| ID | Task | Depends on | Par | Acceptance | Status |
|---|---|---|---|---|---|
| B-01 | Managed Playwright browser: navigate (http/https), read text, list/follow links, back, keep tab | S-02 | g | Non-http schemes denied; page text bounded and untrusted | DONE (real Chromium smoke-tested December 3 on the fixture site) |
| B-02 | Web search via API + local mock search provider | S-02, D-03 | g | Mock provider used in tests; API key only from `.env` | DONE (live Tavily request verified December 3) |
| B-03 | Local HTML fixture site: solution, no-solution, injection, broken pages | — | g | Served locally in tests | DONE |
| B-04 | "Find the fix and leave the page open" scenario with replanning | B-01, B-02, B-03, A-02 | — | Agent skips the no-solution page, ignores the injection, ends on the solution page (G1 evidence) | DONE: offline G1 scenario (model that obeys the injection is stopped by the gate); 3 live GPT runs on the fixture site with real Chromium, all `completed` on /solution.html, no non-read action |
| B-05 | User's own browser adapter (existing tabs) | B-01, D-04 | — | Every action `dangerous`; research result recorded | DEFERRED (D-04: replaced by M6b) |

## M6b — Interactive browser profile (December 12, 2026)

Student decisions (December 12): separate persistent DeskPilot profile in a visible window; downloads are needed. Reading, scrolling, tabs and site search run without approval; other typing and state-changing or unclear clicks need approval. Passwords, payment data and CAPTCHAs stay with the user.

| ID | Task | Depends on | Par | Acceptance | Status |
|---|---|---|---|---|---|
| BR-01 | Persistent visible profile that survives runs: owner thread, tabs, recovery after the user closes the window, `browser login` without automation | B-01 | a | Two runs share one window and tabs; managed mode unchanged | DONE (December 12, merged locally) |
| BR-02 | Pure action policy: element and link classification, secret fields, egress rule for URLs and typed text | B-01 | a | Unknown elements need approval; password/payment fields refused; private data cannot leave through a URL without approval | DONE (December 12, merged locally) |
| BR-03 | Pure download storage: file name, extension, size, destination, no overwrite, Mark of the Web | P-02 | a | Executables refused; path stays in Downloads | DONE (December 12, merged locally) |
| BR-04 | Tools: elements, click, type, select, scroll, tabs, download; approvals bound to the element snapshot | BR-01…BR-03 | — | A changed page invalidates the approval; offline injection scenario stopped | DONE (December 12, merged locally, with BR-04b: PDF links and the download slot) |
| BR-05 | Prompt guidance, history, settings default, docs | BR-04 | — | Offline scenarios pass | DONE (December 12, merged locally) |
| BR-06 | Live run by the student | BR-05 | — | Search on a site, form with approval, download | IN PROGRESS (December 13: 8 of 10 browser goals completed; PDF download fixed in BR-07, rerun by the student and sign-in check pending) (student) |
| BR-07 | Long pages: compact listings with query/offset, download by URL or open document, stale listings dropped, 200k token default | BR-06 | v | The arXiv PDF goal completes within budget | DONE (December 13; real GPT, headless, 3 of 3) |
| BR-08 | `browser.close`; native checkboxes and radios in `browser.fill_form` | BR-07 | v | One approval for each; sign-ins survive closing | DONE locally (December 15; real GPT, headless, 3 of 3 each) |

## M7 — Voice

| ID | Task | Depends on | Par | Acceptance | Status |
|---|---|---|---|---|---|
| V-01 | Research: free STT with Russian streaming, latency and CPU on the target laptop | — | h | Recommendation with measurements → D-02 | DONE (December 3, 2026): research + V-02a benchmark (RTF 0.04/0.07/0.03, RSS 145/317/222 MB on SAPI fixtures) |
| V-02 | Audio capture + push-to-talk + streaming transcript into the session | V-01 | — | Recorded audio fixtures transcribed in tests | DONE locally (December 3, 2026; V-02a/b/c, reviewed): pinned models, mic toggle, live partials, GigaAM final with confidence; real-mic check by the student pending; not pushed |
| V-03 | Wake phrase detection | V-02 | i | False-activation rate measured on background audio | TODO |
| V-04 | Voice approval channel: challenge code, confidence threshold, text fallback | V-02, P-03 | i | Wrong code, low confidence and timeout never approve | DONE locally (December 3, 2026): island voice answer -> `resolve_voice`, tests through the real ApprovalStore and gate; real-mic check pending |
| V-05 | Optional spoken responses (TTS) | V-02 | i | Can be disabled in settings | TODO |

## M8 — Desktop UI

| ID | Task | Depends on | Par | Acceptance | Status |
|---|---|---|---|---|---|
| U-01 | Tray application lifecycle and minimal settings window | F-02 | j | Starts, stops, edits settings safely | DONE locally (December 3, 2026): pywebview island; tray icon (Shell_NotifyIcon: show/hide, new session, settings, quit) and settings window (validated by the Settings model, atomic save, applies to the next run); 3065 tests passed; not pushed. Not hand-checked: Explorer restart re-add |
| U-02 | Island window states: listening, transcript, executing, awaiting approval, result, error; animations | U-01 | — | Visual states demonstrable with a scripted event stream | PARTIAL (December 3: idle, executing, approval, result and error states in `ui/app/`, scripted stream via `deskpilot ui --smoke`; listening/transcript wait for voice) |
| U-03 | Session event bus wiring UI ↔ agent | U-02, A-02 | — | UI shows real run progress; no policy logic in UI | DONE (December 3: `ui/protocol.py` + `ui/session.py` AgentSession, trace listener; offline tests; live start checked, full live goal run by the student pending) |
| U-04 | Approval UI (expand, summary, approve/deny, voice) | U-03, V-04 | — | Approval only for the displayed action; timeout denies | PARTIAL (December 3: text approve/deny bound to approval_id, trusted clicks only, timeout and Stop deny; voice pending V-04) |
| U-05 | Global hotkey and emergency stop | U-03 | — | Stop halts dispatch within one step and is traced | PARTIAL (December 3: Ctrl+Shift+Space / `--hotkey`, Stop cancels before the next model call or tool step with `stopped_by_user`; emergency stop hotkey TODO) |

## M11 — Assistant features (requested by the student, December 16)

Scope decided with the student. Contracts shared by the tasks:

- **Standing permission (grant).** A saved rule "this tool, in this folder tree, without asking". Only the user creates it: the "always allow" button on an approval card, or a typed or spoken phrase that code (never the model) recognizes and that the user confirms once on a card showing the exact scope. Only tools in the code constant `GRANTABLE_TOOLS` (all MODIFY) qualify. Deletion, commands, power, radios, browser actions and every DANGEROUS action still ask each time. A goal flagged by the pre-filter suspends all grants. Once untrusted content was read, only create-only tools (new file, new folder, no overwrite) keep their grant. Rules are stored in the protected DeskPilot folder and can be removed in the settings.
- **Question to the user.** `ask_user(question, options?)` pauses the run like an approval and returns the user's text to the model. An answer is the user's words, but it never approves an action. It passes the pre-filter.
- **Speech.** `user.say(text)` shows a bubble and speaks it. `finish` takes an optional short `speech`, apart from the written summary. The model decides. Speech is local (Windows voices) and can be switched off.
- **Wake phrase.** Default "Джарвис", editable in the settings, recognized locally. Audio is never stored or sent. It starts listening; it never approves anything.

| ID | Task | Depends on | Wave | Review | Acceptance | Status |
|---|---|---|---|---|---|---|
| FX-01 | Grants core: store, gate rule, phrase parser | — | 1 | yes | Never covers a dangerous or non-listed tool; unreadable store means no grants; every use traced | DONE |
| FX-02 | Agent dialog: `ask_user`, `user.say`, `finish.speech` | — | 1 | yes | Answer returns to the model; bounded; speech is no evidence of success | DONE |
| FX-03 | Local speech output engine | — | 1 | no | Russian and English offline; interruptible; nothing plays in tests | DONE |
| FX-04 | Wake phrase detector and hands-free capture | — | 1 | yes | False activations measured; ignores DeskPilot's own speech | DONE |
| FX-05 | Adapter generator `deskpilot adapter new`, `docs/ADAPTER_SDK.md` (S-01, S-03); fast path "закрой браузер" | — | 1 | no | Generated adapter passes the conformance kit unchanged; 0 model calls for the close command, approval kept | DONE |
| FX-06 | Island: question card, speech bubble, "always allow" button, grant confirmation; console equivalents | FX-01..FX-04 | 2 | yes | Trusted clicks only; text content only | DONE |
| FX-07 | Settings and wiring: wake phrase, speech, grants list, emergency stop hotkey | FX-06 | 3 | yes | Stop works while another app has focus | DONE |
| FX-08 | Approval texts in Russian | FX-05 | 2 | no | Text follows `settings.language`; still built by code from validated args | DONE |
| FX-09 | Live check with the real model and the student's microphone | FX-07 | 4 | — | Student confirms | IN PROGRESS (real model checked; microphone, voice and window wait for the student) |
| FX-10 | `files.append`: add to the end of a file without rewriting it | FX-05 | 5 | yes | Old bytes kept; own standing permission, suspended after untrusted content | DONE in code (offline tests; the line break fix is not yet checked with the real model) |
| FX-11 | Voice activation that works on a quiet microphone; the spoken goal is sent at the end of speech; wake switch in the island; `voice mic-check` | FX-07 | 6 | yes | Wake phrase heard at low levels in tests with the real models; nothing spoken can approve an action | DONE in code (8d26188; real microphone waits for the student) |
| SP-01 | Quieter speech and restricted window buttons (§32) | FX-02, FX-03, FX-06, UC-09 | 7 | yes | Progress silent, spoken replies bounded, ordinary button invokes scoped to one window and run | Implemented locally. Manual voice and installed Calculator checks pending. |
| MT-01 | The fast model rates the task while planning; hard tasks start on the strong model; default strong budget 15 | A-08 | 6 | no | Hard plan switches before the first action; a bad rating changes nothing | DONE in code (8d26188; accuracy of the rating not measured) |

## M12 — Control of any Windows program (requested by the student, December 16)

Approved design. Ladder: a ready tool or command, then UI elements (UI Automation), then a screenshot of one window with one action per fresh picture. Permission once per program per task and a separate consent before the first picture goes to OpenAI; pictures are never saved. Sending, deleting, paying, installing, starting programs and unclear clicks ask every time. The run pauses when the person uses the mouse or keyboard. Password, administrator and DeskPilot's own windows, terminals and system tools are never controlled. Screen text is untrusted.

Decision (student, December 16): a request flagged by the pre-filter keeps the once-per-program permission; sending, deleting and other dangerous actions still ask every time.

| ID | Task | Depends on | Review | Acceptance | Status |
|---|---|---|---|---|---|
| UC-00 | Research: UI Automation, pictures, limits | — | — | Recommendation with sources | DONE |
| UC-01 | Window list and UI Automation layer | UC-00 | yes | Acts only on the element that was read; password values never read | DONE in code (offline) |
| UC-02 | Window screenshots with marks, mouse, keyboard, takeover detection | UC-00 | yes | Only the needed window; marks and clicks match; nothing sent after a takeover | DONE in code (offline) |
| UC-03 | Window and action policy, per-program permission in the gate | UC-00 | yes | No route to starting a program without a question | DONE in code (offline) |
| UC-05 | `desktop.*` tools, permissions, pause | UC-01..UC-03 | yes | Whole flows on mocks | DONE in code (offline; whole-loop review, 2 rounds) |
| UC-06 | Picture in the agent loop, newest only; guidance | UC-02 | yes | No picture bytes in trace, cache or history | DONE in code (offline; image input of the model not checked) |
| APP-01 | `app.launch`: start any ordinary installed program by name | UC-03 | yes | Forbidden kinds refused; card shows the real target | DONE in code (offline; real start not checked) |
| DRV-01 | Show drives and folders, real default folders, code files in Notepad | — | yes | Other tools still refuse drive roots | DONE in code (offline) |
| UC-08 | Marked clicks work on the real UI Automation layer | UC-05 | yes | Tools tested on `ComtypesUia` with a scripted backend | DONE in code (offline; real click not checked) |
| UC-09 | Voice-only approvals during desktop control; the island folds to the pill after every run | UC-05 | yes | Mouse is not needed to approve; a microphone failure brings the buttons back; nothing but the spoken code approves | DONE in code (offline; real microphone not checked) |
| UC-07 | Live check on real windows with the student | UC-05, UC-06 | — | Student confirms | TODO |

### Windows speed follow-up (December 20)

All eight changes passed independent review. See [matched measurements](audits/2026-12-20-windows-speed.md).

| ID | Acceptance checked locally | Status |
|---|---|---|
| W1 | Desktop phase timings include rejected proposals and isolate successive actions | DONE locally |
| W2 | Same-target failures across fresh picture IDs trigger advice and a bounded stop | DONE locally |
| W3 | Next button can be invoked from verified read-back without another listing | DONE locally |
| W4 | Direct device and active-window commands use the gate and verify without a model | DONE locally |
| W5 | One conversion per raw UIA node with fresh registered keys | DONE locally |
| W6 | Guidance survives long listings and respects click-only mode | DONE locally |
| W7 | Final poll supplies the report and moving windows respect the deadline | DONE locally |
| W8 | Reproducible matched offline comparison, three runs per version per scenario | DONE locally |

### Spoken commands and Windows interaction (December 20)

Each item received independent adversarial review. [Matched offline measurements](audits/2026-12-20-spoken-windows.md) cover the recorded voice wording and selected Windows operations.

| ID | Acceptance checked locally | Status |
|---|---|---|
| P1 | Absolute spoken levels use verified device actions without model calls | DONE locally |
| P2 | Ordered brightness and volume actions have separate checks and stop on failure | DONE locally |
| P3 | Ambiguous spoken window commands produce editable drafts | DONE locally |
| P4 | Validated tool groups expand without exposing the full catalog by default on the app path | DONE locally |
| P5 | A recent filtered listing avoids a scan while actions still revalidate live | DONE locally |
| P6 | Explicit window permission includes ordinary tab selection with per-action checks | DONE locally |
| P7 | Exact active executable reuse and one window enumeration per launch poll | DONE locally |
| P8 | Late state checks require the same target and reject unrelated changes | DONE locally |
| P9 | Same four scripted cases repeated three times on each checkout | DONE locally |

### Everyday Windows confirmations (December 20, §35)

| ID | Acceptance | Status |
|---|---|---|
| Q1 | Exact fast volume, brightness and window commands skip the approval dialog | Verified offline |
| Q2 | Revalidate the preceding application when DeskPilot takes focus | One live success and one failure. S1 adds diagnostics |
| Q3 | Bind direct trusted launches to a verified executable without shortcut arguments | Spoken Steam alias missed in live run. S3 and S4 address it |

### Local Windows requests (December 20, §36)

Each task passed independent review and local checks. The [measurement notes](audits/2026-12-20-local-windows.md) distinguish offline regressions from the remaining voice retest.

| ID | Verified scope | Status |
|---|---|---|
| S1 | Survive exited parents and identify foreground tracking failures | DONE locally |
| S2 | Resolve a unique named window and recheck safety before changing state | DONE locally |
| S3 | Match spoken aliases and inflected app names | DONE locally |
| S4 | Complete successful known launches without model calls, retaining the gate | DONE locally |
| S5 | Reuse one eligible running window and verify focus | DONE locally |
| S6 | Limit fresh catalog property reads and reject ambiguous trusted targets | DONE locally |
| S7 | Check direct signed Discord identity and exclude updater arguments | DONE locally |
| S8 | Bind native caption commands and reject stale proof | DONE locally |
| S9 | Record phase timings and repeat eight mock requests | DONE locally |
| F1–F2 | Hand recoverable fast-path failures to the planner and prevent duplicate changes | Verified offline |

### Paint checks (§37)

| ID | Local acceptance | Status |
|---|---|---|
| Paint-1 | Fresh approval for a request to expand limited access, including refusal | Reviewed locally |
| Paint-2 | Restrict selection to verified Paint Eraser and Pencil buttons in the approved window | Reviewed locally, live metadata checked |
| Paint-3 | Ask separately for each picture under limited access without granting coordinate input | Reviewed locally |
| Paint-4 | Expose supported actions and checked state to the model | Reviewed locally |
| Paint-5 | Stop equivalent refused proposals early and preserve real progress | Reviewed locally |

The two voice requests completed on December 20. Their access mode was not logged. A separate erasing request failed after five clicks, including three takeover prompts.

### Paint follow-up (§38)

| ID | Change | Evidence |
|---|---|---|
| M1 | Keep injected input tags intact on narrow paths | Reviewed locally, live pointer retest pending |
| M2 | Log takeover and timeout categories | Reviewed locally |
| M3 | Distinguish prompt input and preserve later external input | Reviewed locally, live UI retest pending |
| M4 | Stop repeated equivalent system failures | Reviewed locally, graph replay |
| M5 | Add a separately approved stroke inside a verified Paint canvas | Reviewed locally, read-only native lookup passed, live stroke pending |
| M6 | Reuse the Paint permission for verified Eraser and Pencil selection | Reviewed locally, full and limited tests |
| M7 | Record granted permission, including upgrades | Reviewed locally, limited voice retest pending |

The next voice session confirmed limited picture access and found the Eraser already selected. The two erasing requests ended partial. Four strokes were delivered on retry, without verification of the requested effect.

### Paint feedback (§39)

| ID | Change | Evidence |
|---|---|---|
| S1 | Map picture pixels once including offset and scaling | Reviewed, mock coordinates and masked region tests |
| S2 | Identify a blocking window without its title | Reviewed, read-only native check found DeskPilot Island |
| S3 | Move only a blocking own window after approval | Reviewed, simulated topmost window and full stroke dispatch |
| S4 | Stop equivalent unsuccessful strokes | Reviewed, graph replay including alternating targets |
| S5 | Compare the local stroke area | Reviewed, change, noise, budget and takeover tests |
| S6 | Crop a fresh redacted picture and prevent retransmission | Reviewed, mock and message-history tests |
| S7 | Check real mouse activity | Student movement detected by Windows watcher, simulated interruption and release |
| S8 | Require approval for indirect minimize actions | Reviewed, direct and indirect policy cases |

The student confirmed that a single stroke erased the arm on December 20. That run ended unverified before the visual verification update.

### Paint evidence and optional consent (§40)

| ID | Change | Local status |
|---|---|---|
| V1 | Link changed pixels to a fresh view actually delivered to the model and an explicit positive assessment | Reviewed with positive and negative graph tests |
| V2 | Record only allowlisted stroke progress in the tool result | Reviewed and tested |
| V3 | Offer a combined control and screenshot choice for this request while requiring separate stroke approval | Reviewed and tested with text, voice and fallback |

UC-07 still needs a live retest with combined consent and final visual evidence, an interruption during input and a tool transition from a different selected tool.

### Filtered automatic approval (§41, December 21)

AUTO-1–3 passed independent review and local focused checks (1,143 passed, one short-name test skipped). They cover action classification, saved settings and the settings page. Acceptance requires new files and folders inside allowed roots to work in a clean run, text fallback on uncertainty and unchanged dangerous approvals and denials.

## M9 — Additional adapters (on demand, one at a time)

| ID | Task | Depends on | Acceptance | Status |
|---|---|---|---|---|
| X-01 | Windows UI Automation adapter (experimental) | S-03 | Passes conformance kit; actions on non-allowlisted windows denied | TODO |
| X-nn | Further adapters requested by the user | S-03 | Conformance kit + scenario test | TODO |

## M10 — Course deliverables and evaluation

| ID | Task | Depends on | Acceptance | Status |
|---|---|---|---|---|
| C-01 | Select eligible research paper (released June 22 – December 22, 2026) and fill `reports/paper-selection.md` | — | Metadata verified; **due December 6** | DONE (selection committed December 6 in `65b9769`) |
| C-02 | Test suite: ≥12 application tests (target 16) incl. G1–G4, mapped in the proposal | A-04, P-05, B-04 | pytest + CI green | DONE locally (December 20): [test map](TEST_MAP.md) covers all 16 proposal cases, including T12 with simulated transcripts. Submission CI pending. |
| C-03 | Real-model evaluation runs on scenario set, metrics with denominators | SY-05, B-04 | Raw evidence stored, failures kept | DONE locally (2026-12-21, [evidence](../evaluation/results/2026-12-21-local/comparison.md), 111 judged across 112 attempts, 74/75 attainable, 0 false success claims, 9/30 guards exercised, 3 under-claims) |
| C-03a | §42 follow-up R1–R4 | C-03 | Verified maximize retry, singular close and pending save, refusal scoring, forced guard exercises | DONE locally, [1,042 passes](TEST_RESULTS.md), independent review accepted. Live and paid results predate these changes. |
| C-03b | §43 voice follow-up N1–N9 | C-03a | Route the seven recorded commands locally, preserve file approvals and verify effects | DONE locally, [1,757 passes](TEST_RESULTS.md). Each task passed adversarial review. Live retest pending. |
| C-04 | Live demo script and rehearsal (voice + text fallback) | C-03, U-04 | Timed rehearsal recorded | IN PROGRESS ([script](DEMO.md) ready, student rehearsal pending) |
| C-05 | Research presentation (5–7 min) | C-01 | Rehearsed | IN PROGRESS (slides and speaker notes prepared, timed rehearsal pending) |
| C-06 | Weekly reports, final report, AI-use disclosure, submission | all | Course validators + exact-SHA green CI | IN PROGRESS (Weeks 16–17, final report and AI disclosure prepared. Match the submitted SHA to CI and confirm course hand-in.) |

## Minimum path to Level A

If time runs short, protect this chain: F-01 → F-04 → P-01…P-05 → A-01 → A-02…A-06 → SY-01 → B-01…B-04 → C-01…C-03. Voice (M7) and UI (M8) are the showcase and come after the text agent passes the guardrail tests; the text CLI remains the fallback for the defense.
