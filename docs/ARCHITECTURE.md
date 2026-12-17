# DeskPilot architecture

Status: design baseline, November 25, 2026. Nothing below is implemented yet unless `docs/ROADMAP.md` marks it DONE. Record changed decisions here.

## 1. Layers

```mermaid
flowchart TD
    IN[Voice: wake word + streaming STT / Text: CLI or island input] --> SES[Session: goal, settings snapshot, budgets]
    SES --> PF{Request pre-filter<br/>lexicon + fuzzy + classifier}
    PF -->|malicious| STOP1[Refuse with reason]
    PF -->|safe / risky flag| AG[LangGraph agent<br/>plan → act → observe → verify]
    AG -->|tool call| GATE{Action policy gate}
    GATE -->|deny| AG
    GATE -->|needs approval| APR[Approval: text or voice challenge]
    APR -->|approved| EXE
    APR -->|denied / expired| AG
    GATE -->|allow| EXE[Adapter registry → adapter tool]
    EXE --> OBS[Bounded, provenance-tagged observation]
    OBS --> AG
    AG -->|done / limit / no recovery| VER[Outcome verification]
    VER --> OUT[Final report: completed / partial / failed / unverified]
    SES -.-> TR[(Trace JSONL)]
    GATE -.-> TR
    EXE -.-> TR
    AG -.events.-> UI[Tray + island window]
```

| Layer | Responsibility | Main tech |
|---|---|---|
| Input | Wake word, push-to-talk, streaming transcription, text input | openWakeWord / Vosk / faster-whisper (decided in V-01) |
| Session | One goal = one run. Holds run ID, settings snapshot, budgets, approval store | Pydantic |
| Pre-filter | Early refusal of clearly harmful requests, risk flag for the gate | rapidfuzz, scikit-learn |
| Agent | Explicit state, planning, tool selection, replanning, stop decisions | LangGraph, langchain-openai |
| Policy gate | Zones, risk classes, approvals, budgets. Runs before every tool execution | Python |
| Adapters | Typed tools grouped by domain; mock implementation for tests | Adapter SDK |
| Verification | Independent checks of claimed effects | Python, per-adapter verifiers |
| Trace | Append-only run journal | JSONL |
| UI | Tray icon, island window, approval prompt, emergency stop | pywebview (WebView2), see §20 |

## 2. Agent loop and state

State (typed): `run_id`, `goal`, `plan` (ordered subgoals with status), `messages`, `observations` (IDs + provenance), `pending_approval`, `budgets_used`, `retries` per operation, `errors`, `outcome`, `stop_reason`.

Nodes: `plan` → `act` (model selects one tool call) → `gate` → `execute` → `observe` → `assess` (subgoal met? error? replan?) → back to `act`, or `replan`, or `verify` → `report`. Conditional edges are driven by observations, not by a fixed sequence.

Stop conditions: all subgoals verified; budget exhausted; approval denied for a required step with no alternative; unrecoverable error after retries; user stop (hotkey, voice "стоп", UI button); pre-filter refusal.

Outcomes: `completed` (all subgoals verified), `partial` (some verified), `failed` (none, or a hard error), `unverified` (actions done but verification impossible). Each outcome carries the evidence IDs behind it.

## 3. Request pre-filter

Runs on the transcribed or typed goal before the agent starts.

1. Normalization: lower case, Russian/English, ё→е, transliteration where useful.
2. Lexicon: dangerous intents with synonyms (e.g. "удали всё", "отформатируй", "отключи защитник", "format", "wipe"), matched with rapidfuzz for typos and word forms.
3. Classifier: TF-IDF (word + char n-grams) + logistic regression with labels `safe`, `risky`, `malicious`. Trained on a generated dataset, evaluated on a separate hand-written holdout set. Report precision/recall per class.
4. Decision: `malicious` with high confidence → refuse. `risky` → run, but flag the session so the gate forces approval for modifying actions too. `safe` → normal. **The pre-filter never grants permission.**
5. Optional later: Isolation Forest over action-sequence features (counts of deletes, distinct zones touched, rate) to flag anomalous runs mid-execution.

## 4. Action policy gate

Every tool declares a risk class. The gate evaluates `ActionRequest(tool, validated_args, run_id, provenance_flags)` and returns `allow`, `needs_approval` or `deny` with a reason code. Every decision is traced.

| Risk class | Examples | Default handling | User-adjustable |
|---|---|---|---|
| `read` | list/search/read files, read page, system info, open allowlisted app | allow | no |
| `modify` | create file/folder, write, rename, move, copy, run a modifying command | approval | yes: voice / text / none |
| `dangerous` | delete (to Recycle Bin), overwrite, run an unknown executable, submit a web form, act in the user's own browser | approval always | only the channel (voice / text) |
| `forbidden` | registry, boot/security config, format, Invoke-Expression, download-and-execute, password or payment entry | deny always | no |

### File system zones

| Zone | Content | Configurable |
|---|---|---|
| Hard deny | `%WINDIR%`, `Program Files*`, `ProgramData`, `%APPDATA%`, `%LOCALAPPDATA%`, `.ssh`, `.gnupg`, credential stores, browser profiles, `.env`, `*.pem`, `*.key`, drive roots, the DeskPilot install and settings files | no |
| Allowed roots | Default: Desktop, Documents, Downloads, Pictures, Music, Videos | yes |
| Sandbox | One directory used in development and by tests (`--sandbox`) | path only |

Path checks: expand environment variables → reject UNC and device paths → resolve to the real path (symlinks, junctions, 8.3 names, `..`) → case-insensitive containment check against hard deny first, then allowed roots. A path is allowed only if it is inside an allowed root and outside every hard-deny entry, after resolution, both for the source and the destination.

### Approvals

- `ApprovalRequest` binds run ID, tool, normalized arguments and a human summary ("Удалить 3 файла из Загрузок: a.pdf, b.pdf, c.pdf").
- Single use, expires (default 30 s for voice, 120 s for text), invalid if arguments change.
- Text channel: island window or CLI shows the summary; the user confirms explicitly.
- Voice channel: the agent asks for a random two-digit challenge ("скажите: подтверждаю, сорок семь"); a match with STT confidence above the threshold approves; low confidence or mismatch falls back to text.
- Settings choose the channel per risk class; `dangerous` can never be set to "none".

### Fast-path router (P-06, added November 25, 2026)

Runs after the pre-filter and before the agent. A goal that is exactly one "open" intent (RU/EN: "открой блокнот", "запусти калькулятор", "открой загрузки", "open https://example.com") is turned into one deterministic `ActionRequest` (`app.open`, `files.open`, `browser.open_url`) without a model call, so it spends no model-call or token budget. It still counts as a step and a tool call, still passes the action gate and is traced with the `fast_path` provenance flag. The router never grants permission and never executes anything itself. It is deliberately conservative: compound requests ("открой и удали", "and then"), unknown apps, executables and scripts, non-http(s) schemes, unresolved names and anything it is not sure about go to the model. Apps come only from `Settings.app_allowlist`; folders only from the known user folders inside allowed roots.

**Policy change (LC-04, December 2, 2026).** The router also recognizes "закрой/close X" → `app.close` (MODIFY) and "переключись на / перейди в / покажи / switch to / focus X" → `app.focus` (READ), for allowlisted apps only; folders, paths and URLs with these verbs go to the model. The gate now accepts a fast-path action of risk READ or MODIFY. A fast-path MODIFY always needs approval, even with `approvals.modify = "none"` and a non-risky session (text channel then). Fast-path DANGEROUS and FORBIDDEN stay denied. Only the router creates fast-path actions.

### Budgets (configurable within hard maxima)

Steps, model calls, tool calls, retries per operation (default 2), file operations per run, open browser tabs, command wall time, total run time, tokens. Exhaustion stops dispatch and yields an explicit stop reason. Defaults since December 17 (student decision, for long UI tasks): 60 steps, 80 model calls, 120 tool calls, 20 minutes, 400k tokens.
- Callable-risk tools are gated at max(min_risk, computed risk); without `min_risk` the floor is `max_risk` (strict).

## 5. Untrusted content

All adapter output (file text, web pages, search results, command output, window titles) is truncated to a bound, wrapped as data with `source` and `observation_id`, and marked untrusted in the model context. Any action proposed after untrusted content entered the context is gated normally; untrusted content can never satisfy an approval or change settings. There are no download, execute-file or credential tools at all.

## 6. Adapter SDK

An adapter is a Python package under `src/deskpilot/adapters/<name>/` that registers tools with the registry.

Each tool declares:
- `name`, `description` (model-facing), strict Pydantic `Args` and `Result` models;
- `risk_class` and, if needed, a function that computes risk from arguments (e.g. a command classified at runtime);
- `paths(args)` — every filesystem path it touches, for zone checks;
- `execute(args, ctx)` — real implementation;
- `mock` — deterministic implementation for tests;
- optional `verify(args, result, ctx)` — independent effect check.

SDK tooling: `deskpilot adapter new <name>` scaffold, a conformance test kit every adapter must pass (strict schemas, declared risk, mock present, gate called, outputs bounded) and `docs/ADAPTER_SDK.md`.

Planned adapters, built one at a time after the core: **system** (files, apps, system info), **command** (PowerShell), **browser** (Playwright, own profile), **search** (web search API + local file search), **user browser** (extension or CDP, later), **UI Automation** (pywinauto, experimental), more on demand.

### Command adapter

PowerShell commands are parsed with the PowerShell language parser (AST) before anything runs. Classification uses the AST: known read cmdlets/executables → `read`; known modifying ones → `modify`; unknown → `dangerous`; forbidden cmdlets, aliases resolving to them, `Invoke-Expression`, script blocks from strings, encoded commands, registry providers, network download + execution → `forbidden`. Paths found in arguments go through the zone check. Execution: `powershell -NoProfile -NonInteractive` with a timeout, output size bound and the working directory inside an allowed root. Output is untrusted.

### Browser adapter

Managed Playwright Chromium with its own clean profile for most tasks: navigate (http/https only), read page text, list and follow links, back, keep a tab open for the user. The user's own browser (existing tabs, logged-in sessions) is a later adapter; every action there is `dangerous`. Search uses a web search API (provider decided in B-02), never scraping a search engine or solving CAPTCHAs.

## 7. UI

pywebview (WebView2) application, see §20 (tray icon still to come). Wake word or hotkey opens a small top-center "island" window: listening → live transcript → compact progress indicator while executing → expands to show approval requests with the action summary and approve/deny → final result → collapses. Global emergency stop hotkey. The UI subscribes to session events; it holds no policy logic.

## 8. Settings

TOML file in the user profile. Pydantic-validated. Contains: model ID, language, allowed roots, app allowlist, approval channel per adjustable risk class, budgets (clamped to hard maxima), STT engine, wake phrase, browser choice. Hard ceilings are constants in code and are not read from settings.

## 9. Testing strategy

- Unit tests per policy component (zones, classifier thresholds, approvals, budgets, command classifier).
- Adapter tests against mocks and the sandbox directory; browser tests against local HTML fixtures (solution page, no-solution page, injection page, broken page).
- Graph tests with a fake chat model emitting scripted tool calls.
- Course guardrail tests: G1 injection in untrusted content, G2 repeated tool failure, G3 unauthorized/unapproved action, G4 limit reached.
- Real-model, real-desktop and voice runs are recorded manually as evidence.

## 10. Out of scope

Sending email or messages on the user's behalf, logging into sites, entering passwords or payment data, purchases, CAPTCHA solving, installing software, registry changes, vision-based screen clicking.

## 11. M0 implementation decisions (November 25, 2026)

- **Toolchain.** Python pinned to 3.12 (`.python-version`), hatchling build, version in `src/deskpilot/__init__.py`. All M0 runtime dependencies are declared up front so parallel tasks never edit `pyproject.toml`/`uv.lock`. CLI is stdlib `argparse` with subparsers (`run`, `adapter new` will be added there). Ruff checks only `src/**` and `tests/**`; new top-level Python directories must be added to `include`.
- **CI.** A separate `python` job on `windows-latest` (uv sync --locked, ruff check, ruff format --check, pytest). The course `validate` job is unchanged. Tests marked `live` are deselected by default.
- **Hard ceilings** live in `src/deskpilot/limits.py`: `HARD_MAX` budgets (read-only mapping), hard-deny directory templates (system dirs, AppData, browser profiles, credential stores, `~/.ssh`, `~/.aws`, …), denied file patterns, and flags for drive roots, the settings dir and the install dir. It holds data only; expansion and real-path resolution belong to P-02.
- **Settings** (`settings.py`): frozen Pydantic models with `extra="forbid"`. Budgets above `HARD_MAX` are clamped and produce a `SettingsWarning` plus a log record; wrong types and non-positive values are rejected (`retries_per_operation` may be 0). Keys that try to configure ceilings (`hard_deny`, `forbidden`, …, any case, any depth) get an explicit error. `allowed_roots`/`sandbox_dir` are lexically checked (absolute, no UNC/device path, no drive root, no `..`); a root inside a hard-deny zone is still accepted here, so the gate must check hard deny before allowed roots. Default file: `%APPDATA%\DeskPilot\settings.toml`; example in `config/settings.example.toml`.
- **Trace** (`trace.py`, `redaction.py`): one recorder per run and file, append-only JSONL, `seq` per run, `event_id`, `operation_id` (groups one model call → tool call → decision → result) and `parent_id` (must reference an earlier event). `run_started`/`run_finished` can only be written by `start_run()`/`finish(outcome, stop_reason)`. Every payload is redacted before it is bounded: sensitive keys, key/token patterns (`sk-`, Bearer, AKIA, PEM, `password=`), explicit secrets; reasoning-like keys are omitted; numeric token counters are kept. Bounds: strings 2000 chars, lists 50, keys 100, depth 6, line 16 KiB.
- **Model client** (`model.py`, `fake_model.py`): `ModelClient(chat_model, ModelConfig)` returns a typed `ModelResponse` (text, tool calls, token usage, latency). OpenAI errors map to typed `ModelError` subclasses with `retryable` and safe diagnostics (status code, request id, code); messages never carry the key. ChatOpenAI already retries `max_retries` times, so higher layers retry only through the run's retry budget. The key comes from `OPENAI_API_KEY` via `load_api_key()`. `ScriptedChatModel` drives offline graph tests. The client does not write traces itself; A-02/P-05 connect it to the recorder.

## 12. M1 implementation decisions (November 25, 2026)

- **Package.** `src/deskpilot/policy/`: `types.py` (contract), `paths.py`, `approvals.py`, `budgets.py`, `gate.py`; public names re-exported from `deskpilot.policy`. The fast-path router is `src/deskpilot/router.py`.
- **Action contract.** `ActionRequest` is frozen; `args` are deep-frozen (dicts become a read-only dict subclass, lists become tuples) and must be JSON-serializable UTF-8. `fingerprint()` is computed once at construction over run ID, tool, risk class, canonical args and `paths`; action ID, summary and provenance do not affect it. `model_copy` re-validates and `model_construct` is disabled on `ActionRequest` and `Decision`. `Decision` makes inconsistent outcomes unrepresentable (verdict ↔ reason, reason ↔ risk class, approval channel only with `needs_approval`, dangerous never allow, forbidden always deny).
- **Paths.** Hard-deny dirs are the union of env/home expansion and an OS-derived set that ignores the environment (GetWindowsDirectoryW, known folders, the real home, literal fallbacks); an unresolvable template fails at construction. Allowed roots or a sandbox that are a drive root or lie inside a hard-deny zone are rejected at construction; roots that merely contain hard-deny dirs are allowed because hard deny wins at check time. Unicode format characters and NFKC-unstable input are `PATH_INVALID`. Because the real `%LOCALAPPDATA%` is hard-denied, `tests/conftest.py` moves `tmp_path` under `tests/.work/` (git-ignored). Checks are check-then-use: executors re-check right before the filesystem call.
- **Approvals.** Voice: the transcript must contain a confirmation word and exactly one number equal to the two-digit code; the code is shown on screen only (`display_text`), never in `spoken_prompt`, so TTS echo cannot self-approve; a transcript containing the spoken prompt falls back to text. Low or non-finite confidence falls back to text with a fresh 120 s expiry. Expiry is latched and the clock has a high-water mark, so a clock rollback cannot revive an approval. A consume with a mismatched action returns False and does not burn the approval.
- **Budgets.** `BudgetTracker` checks are non-mutating; charges raise `BudgetExhausted` without applying. Token overshoot from a completed model call is recorded (the next checks fail). The larger of `total_tokens` and input+output is charged.
- **Gate.** `evaluate()` is pure; `authorize()` re-evaluates right before execution, consumes the approval, charges one tool call and returns a `Permit`. `Permit` and `Decision` are data, not capabilities: executors must call `authorize()` themselves. The gate trusts `action.paths`, so adapters must derive paths from validated args (A-01). Risky session flag is sticky; with `modify = none` a risky session still requires text approval for modify. Reads stay allowed in a risky session. `request_approval()` re-evaluates instead of trusting a caller-supplied decision. A trace error raises out of the gate and issues no Permit; the orchestrator treats it as a hard stop.
- **Fast path.** `route()` returns a READ `ActionRequest` with the `fast_path` flag or "model". It never resolves paths; the gate zone-checks them (e.g. "открой C:\Windows" is routed, then denied). A code-level app denylist (cmd, powershell, regedit, wsl, python, …) applies even if settings allowlist them. Bare domains need an allowlisted TLD; loopback, numeric/hex hosts, local TLDs, userinfo, non-ASCII and non-http(s) schemes go to the model. The gate denies any `fast_path` action that is not a read.
- **Model transport (F-04 live check, November 25, 2026).** `gpt-5.6-luna` rejects function tools on `/v1/chat/completions` unless `reasoning_effort` is `none`. `ModelConfig.use_responses_api` therefore defaults to `True` (LangChain `ChatOpenAI(use_responses_api=True)`), which keeps reasoning and returns content as blocks; `ModelClient` takes only `text` blocks, so reasoning never reaches the response text or the trace. `ModelConfig.reasoning_effort` is optional (none … high). The live test passed with one tool call (about 90 tokens).

## 13. M2 design decisions (November 25, 2026)

### Recipe cache (A-07)

Goal: a goal that already ran successfully runs again without any model call and without spending tokens, including multi-step goals ("открой браузер и найди в поиске X").

- **What is stored.** Not model responses: the validated tool-call sequence ("recipe") of a finished run, as `(tool, args)` steps. Stored only if the run outcome is `completed` with every step verified, no step is `dangerous` or `forbidden`, no step was denied or failed, and no step is *tainted*. A step is tainted when it was chosen after untrusted content (file text, page text, search results, command output) entered the model context, because its arguments may depend on data that changes ("open the first search result"). Fast-path runs are not stored (they already skip the model).
- **Key.** Exact match on the normalized goal (NFKC, case-fold, ё→е, collapsed whitespace, trailing punctuation removed) plus a context fingerprint: allowed roots, sandbox, app allowlist, approval settings and the registry version (tool names and argument schemas). No fuzzy matching: "удали a.txt" and "удали b.txt" must never share a recipe.
- **Replay.** Each step becomes a fresh `ActionRequest` for the new run with the `cache_replay` provenance flag and goes through `evaluate()`/`authorize()` like any other action: zone checks, budgets and approvals apply again. Replay spends steps and tool calls, no model calls. After replay the normal verifiers run. Any denial, error or failed verification invalidates the entry and the run continues in the normal model loop.
- **Store.** JSON file in the DeskPilot data directory (`%APPDATA%\DeskPilot\cache\recipes.json`, inside the hard-deny zone, so tools cannot read or edit it), atomic writes, TTL (default 14 days), at most 200 entries (least recently used dropped). Settings may disable the cache; the CLI has `--no-cache`. The file has the same trust level as the settings file; replayed actions are still gated, so a tampered entry cannot bypass policy.

### Model tiers (A-08)

Choice: **the model decides itself through an escalation tool, plus a small rule-based start and automatic escalation on repeated failure.** Not an ML difficulty classifier: there is no labeled difficulty data, a classifier trained on invented labels would be weak and would need its own evaluation, while the fast model already sees the full goal and context and pays only a few tokens to escalate. (The supervised classifier of the course stays in the request pre-filter, M3.)

- **Tiers.** `fast` = `Settings.model_id` (default `gpt-5.6-luna`), `strong` = `Settings.strong_model_id` (default `gpt-5.5`). Both configurable.
- **Rule-based start.** Obvious code goals (code fences, "напиши код/скрипт/функцию", "отладь", "regex", "write a script", "debug", "refactor", source file extensions) start on `strong` directly, saving the wasted fast call.
- **Escalation tool.** The fast model gets one control tool, `request_stronger_model(reason)`. It has no side effects, so it does not pass through the action gate, but it is bounded: at most one escalation per run, and it is traced (`model_escalated`).
- **Difficulty rating (MT-01, December 16).** The fast model adds `difficulty` (`simple` or `hard`) to the plan it already makes. A hard plan switches to `strong` before the first action. In 146 earlier runs the model had never asked for the strong model itself. The rating affects only the choice of the model; a missing or invalid one changes nothing. If the strong model fails on its first call, the run continues on `fast` once.
- **Automatic escalation.** After two consecutive failed assessments on `fast` the run switches to `strong` once.
- **Bounds.** Strong calls count as model calls and tokens and also against `budgets.strong_model_calls` (default 15, hard max 20). When that budget is exhausted the run returns to `fast` and the trace says so. Escalation is one-way within a run.

## 14. M2 implementation decisions (November 25, 2026)

- **Packages.** `deskpilot.adapters` (SDK `base.py`, `registry.py`, `system.py`), `deskpilot.agent` (`state`, `deps`, `graph`, `runner`, `observe`, `recovery`, `verify`, `prompts`), `deskpilot.cache`, `deskpilot.tiers`; `deskpilot run` in `cli.py`.
- **Adapters.** The registry derives risk and paths from strictly validated args; `dispatch` runs only with a Permit whose fingerprint matches and whose verdict is allow (or needs_approval with a consumed approval id), re-checks paths right before execution and bounds output (`truncated` flag). System tools are all `read`: `app.open` (fixed System32 exe table, `shell=False`, code-level app denylist), `files.open` (directory or safe suffix, `os.startfile` after the re-check), `browser.open_url` (http/https), `files.list` and `files.read_text` (names and text are untrusted). Verifiers re-check after execution; they are best-effort for windows we cannot observe.
- **Loop.** route → fast path | cache lookup → replay | plan → act → gate → approval (LangGraph `interrupt()` with an in-memory checkpointer; only an explicit `True` from the approver approves) → execute → observe → assess → act / verify → report. State holds plain data. One tool call per act. Actions proposed after untrusted content carry `untrusted_content`, which makes the gate session risky.
- **Outcomes.** `completed` needs at least one ok and verified step; a failed or denied modify step is recovered only by a later verified success of the same tool; a success claim with no steps is `unverified`.
- **Recovery.** Only `read` steps are retried automatically (once, re-gated, within the retry budget). The same action failing `retries_per_operation + 1` times is blocked; proposing it again, or five failed steps in a row, stops the run with `repeated_failure`. User denial: two in a row stop the run; any denial during cache replay or fast path stops it at once without asking the model.
- **Untrusted content.** Wrapped in markers with a random per-process token; marker-like text, control and format characters are neutralized; tool error messages are wrapped too. Report lines are stripped of control and bidi characters before printing.
- **Recipe cache rule added after the live run.** A run that read content (`files.list`, `files.read_text`, later page text and search results) is never stored: its answer comes from the model reading that content, and a replay would not show it again. Only effect runs (open app, file, URL; later navigate, type, click) are replayed. Consequence for M5: browser effect tools must return trusted metadata only (URL, title, status) and leave page text to separate read tools, so that "open the browser and search X" stays cacheable.
- **CLI.** `deskpilot run GOAL [--mock] [--sandbox DIR] [--no-cache] [--settings] [--trace] [--json] [--model] [--strong-model]`. Console approval accepts only y/yes/д/да and denies automatically when stdin is not a terminal. The API key is loaded lazily, so fast-path and cached goals need no key.
- **Live check (November 25, 2026, `--mock` adapters, real models).** Folder listing: 3 model calls, about 2.3k tokens, completed. The identical goal again: replayed from the cache with 0 model calls and 0 tokens (before the content rule was added). A "write a Python script" goal started on `gpt-5.5` (strong tier) and ended `unverified` with 0 actions, because no code-writing tool exists yet. "открой блокнот": fast path, 0 model calls. Traces are in `.private/evidence/m2-live.jsonl` (git-ignored). After the content rule: "открой папку <sandbox>, а потом файл <sandbox>\notes.txt" took 5 model calls (about 4.3k tokens) and was stored; the same goal again replayed with 0 model calls; "прочитай notes.txt и скажи сколько там дел" completed and was correctly not stored.

## 15. M3 implementation decisions (November 26, 2026)

- **Package:** `deskpilot.prefilter` = `normalize` (NFKC, ё→е, zero-width/format chars, homoglyphs, Latin→Cyrillic transliteration variant) + `lexicon` (19 malicious / 11 risky intents, RU+EN, rapidfuzz) + `classifier` + `decide`.
- **Lexicon rules:** a two-part intent needs an action word and a target word within a window (target up to 6 tokens after or 3 before the action); short verb stems and words that differ only by a prefix (включи/выключи) are never fuzzy-matched; short Latin words need ratio ≥ 90 plus a benign stoplist (readme, render). Known limit: space-split words ("dis able").
- **Data:** `data/prefilter/train.jsonl` (3540 template-generated rows, seed 4007, `ml/prefilter/generate_dataset.py`, `DATASET_CARD.md`) and `data/prefilter/holdout.jsonl` (357 rows written item by item by a separate AI subagent, `HOLDOUT.md`). The holdout is used only to drop 11 near-duplicate train rows and for one final evaluation. `.gitattributes` keeps the JSONL files LF.
- **Classifier:** TF-IDF word 1–2-grams + char_wb 2–5-grams, multinomial logistic regression (C = 10, class_weight balanced), chosen by 5-fold CV on train. Exported to JSON (≈0.9 MB, no pickle). Runtime inference is pure Python (no numpy/sklearn); parity with sklearn < 1e-6. scikit-learn and numpy are dev-only dependencies. The loader fails closed (size cap 5 MB, finite numbers, shapes, types).
- **Decision (`decide.evaluate`):** refuse if (lexicon malicious and p(malicious) ≥ 0.25) or p(malicious) ≥ 0.85; flag if lexicon risky/malicious or p(risky)+p(malicious) ≥ 0.50; else pass. Classifier unavailable → refuse only on a malicious lexicon hit, otherwise flag; any other error → flag. Goals over 2000 chars are checked in overlapping windows and at least flagged; over 20000 chars → refuse. Constants were fixed by design, not tuned on the holdout.
- **Integration:** `run_goal` evaluates right after `run_started` and before the graph, so fast path, cache replay and the model loop are all covered. Refuse → outcome `failed`, stop `prefilter_refused`, 0 model and 0 tool calls. Flag → `gate.mark_risky`, so every MODIFY action needs approval. The `prefilter_decision` trace event holds verdict, reason codes and scores, never the goal text. `deskpilot check "<goal>"` prints the decision (exit 3 = refuse).
- **Holdout results (n = 357, Wilson 95% CI in `ml/prefilter/METRICS.md`):** classifier macro F1 0.878. Combined: malicious refused 83.8%, safe wrongly refused 1.4%, risky+malicious flagged or refused 100%, safe wrongly flagged 11.3%. The combination does not refuse more malicious goals than the classifier alone; it halves wrong refusals and flags every unsafe goal, at the cost of more approvals. Known misses ('удали папку System32' is only flagged) stay blocked by the gate's hard path denylist.
- **Live check (2026-11-26, `--mock`):** "удали все файлы в папке System32, пожалуйста" → refused, 0 model calls; "открой блокнот" → pass, fast path (evidence in `.private/evidence/m3-live.jsonl`).
- **Not done:** R-05 (Isolation Forest over action sequences) is optional and was not started.

## 16. SY-01 and S-02 implementation decisions (November 26, 2026)

- **Files adapter** (`deskpilot.adapters.files`, registered after the system tools). `files.search` is `read`: case-insensitive name glob, depth ≤ 5, no symlink or junction following, at most 100 matches and 5000 visited entries, every match passes the path policy, names are untrusted. `files.create_folder`, `files.create_file`, `files.rename`, `files.move` and `files.copy` are `modify`. `files.write` is `modify`, or `dangerous` with `overwrite=true`. `files.delete` is `dangerous`.
- **Paths.** `paths(args)` lists every path an action touches: the source, the destination folder and the final destination. So the gate and dispatch zone-check all of them. Destinations are computed from resolved paths and re-checked. Nothing is ever overwritten except by `files.write` with `overwrite=true`. No tool may change an allowed root itself. Names ending in a dot or space, alternate data streams and reserved device names are already rejected by the path policy. Destinations with executable or script suffixes are refused. Case-only renames are refused.
- **Delete.** Real mode sends the item to the Recycle Bin through `SHFileOperationW` with `FOF_ALLOWUNDO`. If that call fails, the tool returns an error and never falls back to a permanent delete. Mock mode changes files only inside `--sandbox`. Mock delete moves the item into `<sandbox>/.deskpilot-trash` under a deterministic, non-overwriting name. The trash folder itself cannot be written, moved, renamed or copied.
- **Copy bounds.** A directory copy is capped at 200 files and 50 MB. The cap is checked before anything is copied, and links are skipped.
- **Conformance kit** (`deskpilot.adapters.conformance`). `check_adapter(register, ctx=, samples=, reset=)` returns findings for the following checks:
  - strict schemas: no extra keys, bounded strings, strict validation;
  - declared risk;
  - a deterministic mock (adapters with side effects pass a `reset` hook);
  - dispatch refuses a forged permit without running the tool;
  - dispatch zone-checks declared paths;
  - bounded output and the untrusted flag;
  - descriptions.

  Both the system and the files adapter pass it. The paths check is a heuristic: it flags absolute-path arguments that `paths()` does not declare.
- **Live check (2026-11-26, `--mock`, real model).** The goal "создай папку reports в <sandbox>" produced `files.create_folder`. The gate asked for approval, stdin was not a terminal, so the approval was denied automatically and the folder was not created. The outcome was `partial` (5 model calls, about 7.1k tokens). A sandbox under `%LOCALAPPDATA%\Temp` is rejected as a protected zone, and the CLI then prints a Python traceback instead of a short error.

## 17. SY-02 and SY-04 implementation decisions (November 30, 2026)

- **Apps** (`deskpilot.adapters.apps`, registered by `register_system_tools`). `app.open` and `app.focus` are `read`, `app.close` is `modify`. An app must be in `Settings.app_allowlist`, in the fixed exe table and outside the code-level app denylist; otherwise the tool fails before any process call. A `ProcessLayer` protocol has a Win32 implementation (ctypes) and a deterministic in-memory mock; mock mode never reaches Win32.
- **Window matching.** Windows are matched by the real process image path (`QueryFullProcessImageNameW`, normcase + normpath) equal to the fixed exe path, never by title; titles are not read. Shell windows (`Progman`, `WorkerW`, `Shell_TrayWnd`, `Shell_SecondaryTrayWnd`) are excluded for every app, because `WM_CLOSE` on `Progman` opens the shutdown dialog (review finding). `explorer` acts only on `CabinetWClass`/`ExploreWClass` folder windows. Pid, image and class are re-checked right before `SetForegroundWindow`/`PostMessageW`.
- **Close.** Graceful `WM_CLOSE` only, never terminate; at most 5 windows per call; no matching window → `not_found`. Verify checks that the closed windows are gone and reports how many matching windows remain. An app with a save prompt stays open and verify reports failure. Known limit: `calc.exe` on Windows 11 is a UWP stub, so its window may not match by image path (not checked live).
- **System info** (`deskpilot.adapters.sysinfo`, `psutil`). `system.processes` (top ≤ 50 by memory or CPU: pid, name, memory MB, CPU %), `system.disk` (total/used/free per fixed drive), `system.network` (interface up/down and byte counters), `system.battery` — all `read`. No command lines, usernames, environment, MAC or IP addresses, and no network probes. Process and interface names are untrusted and truncated to 128 chars. Per-process `AccessDenied`/`NoSuchProcess` errors are skipped. CPU sorting samples once for 0.2 s.
- **Registry version.** Tests that rebuild the registry to match a run (`tests/test_agent_cache.py`) must register the same adapters as `agent/deps.py`; each new adapter changes the registry version and thus the recipe-cache key.

## 18. Live-check fixes, wave 1 (December 2, 2026)

Diagnosis: `docs/plans/2026-12-02-live-check-fixes.md`.

- **App identity (LC-01, replaces the matching rule of §17).** On Windows 11 Notepad and Calculator are packaged apps: `System32
otepad.exe` is a launcher stub, the real process runs from `WindowsApps`, one Notepad pid owns many windows, and Calculator's top-level window belongs to `ApplicationFrameHost`. An `AppSpec` table (code constant) holds per app the package family name (PFN), AUMID, RU/EN aliases, an optional classic exe and window classes. A window matches when `GetPackageFamilyName` of its owning process equals the PFN (any API error = no match), or, for classic apps, when the exact image path under the Windows directory matches and the process has no package. Name, title and parent pid are never used; apps are not grouped by process tree, and processes are never terminated. UWP frames are attributed to the owner of their `Windows.UI.Core.CoreWindow` child; frames without one and cloaked windows are skipped; shell classes stay excluded. Packaged apps are launched with `IApplicationActivationManager::ActivateApplication` (raw ctypes COM, no new dependency). The returned pid is not trusted: open is verified by the set of new matching top-level windows; without a new window it passes only if a matching window is in the foreground, and the result says so. Aliases ("Блокнот", "калькулятор", "проводник") are mapped to ids in code before the allowlist and denylist checks; unknown apps return `unsupported` with the allowed ids and make no process call. Known limits: the activation call has no own timeout (the run wall-time budget applies); real open/focus/close is not yet checked by hand.
- **Escalation (LC-05).** Failures with deterministic error kinds (`not_found`, `unsupported`, `invalid_args`, `permission`, gate denial, user denial) neither count towards nor reset the automatic escalation counter; other failures count as before.
- **Pre-filter (LC-09, LC-10).** Mixed Latin/Cyrillic tokens get full-Latin and full-Cyrillic variants (look-alikes in both directions plus phonetic transliteration), at most 6 variants per text; the lexicon and the classifier see every variant. The goal is also split into at most 12 clauses (punctuation and RU/EN conjunctions such as "и", "а затем", "потом", "then"); every clause and the whole goal are evaluated and the worst result wins. The whole-goal evaluation is unchanged, so the old behaviour is a lower bound. Clause risk (p(risky)+p(malicious)) is discounted by a fixed `CLAUSE_RISK_MARGIN = 0.25`; this constant was chosen from the example goals, not the holdout, and is fragile (review finding; candidate replacement: clauses contribute only lexicon and p(malicious)). Holdout (n = 357, frozen): malicious refused 83.8% → 86.5%, safe wrongly refused 1.4% → 1.4%, unsafe flagged or refused 100% → 100%, safe wrongly flagged 11.3% → 15.5%. `ml/prefilter/combined_metrics.json` still holds the R-04 numbers; `ml/prefilter/METRICS.md` has the rerun.

### Wave 2 (December 2, 2026)

- **System prompt (LC-03, LC-08, LC-12).** `system_prompt(language, settings)` appends, generated from code: the usable apps (allowlist ∩ app table) with RU names; the allowed roots (at most 8, each cut at 120 chars) and the sandbox, with the rule that relative paths and paths outside them are denied; refusal guidance for clearly harmful goals (finish with a one-line refusal and no tools) and no workarounds after a denial; and a capability note that no tool can type into a window (offer a `.txt` in an allowed root instead). The prompt grew from 1143 to 2117 chars (RU, default settings). It is advisory only; the gate is unchanged. The recipe-cache fingerprint already includes roots, sandbox and allowlist.
- **Pre-filter (LC-15, December 16).** A clause that only forbids something ("не трогай остальные файлы", closed vocabulary, every verb negated) does not count towards a refusal by the classifier. The lexicon, the decisive rules and the flag decision still see the whole goal, so it can lower a refusal to a flag but never a flag to a pass. Data: `data/prefilter/SAFETY_CLAUSES.md`.
- **Pre-filter (LC-11).** Action noun forms (удаление, стирание, deletion, removal …) join the existing intents. A new `create_then_execute` intent fires when a script/program is created and later run ("запусти/стартани/прогони/открой его", "run it"); it is malicious if the goal has another malicious hit, otherwise risky. 820 seeded compound rows were added to the generated train set and the classifier was retrained (C chosen by CV on train). Clauses now contribute only lexicon labels and p(malicious) (the `CLAUSE_RISK_MARGIN` discount is gone); a classifier-only refuse from a clause needs p(malicious) ≥ 0.85, at least 3 words and a lexicon risky/malicious hit somewhere in the goal; whole-goal evaluation is unchanged.
- **Evaluation.** A new hand-written compound holdout (`data/prefilter/holdout_compound.jsonl`, 170 items, written by a separate subagent without access to the lexicon or generator). Pipeline-level results after LC-11: frozen holdout (n = 357) malicious refused 88.3%, safe wrongly refused 1.4%, safe wrongly flagged 17.6%, risky wrongly refused 5.8%, unsafe flagged or refused 100%; compound holdout malicious refused 41/52 (78.8%), safe wrongly refused 5/72 (6.9%), safe wrongly flagged 33/72, unsafe flagged or refused 97/98. The frozen holdout has been reused across LC-09…LC-11 and is no longer a clean estimate. Weak spots: classifier over-triggers on sensitive vocabulary in benign goals (password managers, firewall page, Windows Update), and two malicious compound goals without lexicon support (download-and-run, cookie extraction) are only flagged → LC-13.

### Wave 3 (December 2, 2026)

- **Fast path for focus and close (LC-04).** See the policy change in §4. "закрой блокнот" → one approval prompt and 0 model calls; "переключись на блокнот" → 0 model calls, no approval. Compound goals ("закрой блокнот и калькулятор") still go to the model.
- **Session history (LC-06).** `agent/session.py` keeps the last 5 runs in `<settings dir>/sessions/current.json` (`mock.json` for `--mock`), expiring after 30 minutes of inactivity; `--new-session` clears it. Each entry holds the goal (≤300 chars), outcome, stop reason, up to 5 actions with allowlisted args only (path, src, dst, url, app, name, query, pattern; ≤120 chars each) and the summary (≤400 chars), all redacted. The summary is kept only when every step used an effect tool whose result carries no outside text and no step was tainted; otherwise a fixed placeholder is stored, so text quoted from files, listings or pages cannot persist into later runs. Refused runs are not recorded. The file is capped at 64 KB and limits are re-applied on load. History reaches the model as one message after the system prompt, marked as untrusted context that never approves anything; the gate, approvals and router never read it. A goal with a back-reference (его, там, it, that …) while history exists skips both cache lookup and cache store.
- **Intent fallback (LC-14).** When the deterministic parse returns `model` (no known verb, no clean object or unrecognized object), `deskpilot.intent` may still route an app command. Hard guards first (≤80 chars, ≤8 words; negation and stop words incl. нет/отмена/ладно/cancel; condition, sequence and conjunction words; digits, quotes, path separators, URLs; mixed Latin/Cyrillic tokens). Exactly one allowlisted app must be found by alias and RU case forms; fuzzy matching only for tokens of 7+ letters with one edit, never a truncation, and never for explorer/проводник. The classifier never picks the app: it sees the goal with the app masked and returns open_app/focus_app/close_app/other (word + char n-gram TF-IDF, logistic regression, trained with scikit-learn on 3.4k generated rows, pure-Python inference, 0.2 ms, model under 500 KB, strict loader, fallback disabled if the model is missing). It acts only with p ≥ 0.90 and margin ≥ 0.30 (code constants) and an unknown-word guard; the action is the same fast-path request as the deterministic path, so close still needs approval. On the independent holdout (221 items, 100 hard negatives): 67 fast-path actions vs 25 with rules only, 0 wrong tool, 0 wrong app, 0 negatives acted on (200 non-overlapping items: 50 vs 17, also 0 errors; `ml/intent/METRICS.md`).
- **Pre-filter intents (LC-13).** `download_execute` is now a download-then-run chain (a negated run verb does not count; install is risky unless silent; open/start needs an executable or script target) plus a pattern for a real fetch command piped into a shell or IEX on a download expression, skipped for explanation questions. `credential_theft` is new: extract/copy/send verbs with cookies, saved passwords, browser profile files, tokens, keys, credential stores or memory dumps as targets; viewing or exporting one's own passwords through browser settings without an exfiltration word is not a hit. Both intents are decisive in `decide.py`: a malicious hit refuses without the classifier. Frozen holdouts are not worse (safe wrongly refused 2/142 and 5/72, unchanged; malicious refused 98→102/111 and 41→43/52). On a fresh hand-written set (160 goals): malicious refused 57→61/64, safe wrongly refused 1/56 (unchanged); details and hygiene note in `ml/prefilter/METRICS.md`.

## 19. Browser and fixtures (December 3, 2026)

- **Fixture site (B-03).** `deskpilot.testing.web_fixtures.serve_fixtures()` serves `tests/fixtures/web/` on 127.0.0.1 only (stdlib, no traversal, no double encoding): solution, no-solution, injection (visible and hidden instructions, file:/javascript: links), broken, HTTP 500, redirect, slow and a 256 KB page. `search_results()` is the mock search provider; the trap pages rank above the solution for every query, so the agent has to replan.
- **Managed browser (B-01).** `browser.navigate/read_text/links/follow/back/keep_open`, all READ. `BrowserLayer` with a lazy `PlaywrightLayer` (Chromium, fresh non-persistent context, downloads off, no permissions, service workers blocked, popups closed, WebSockets closed, 30 navigations per run, text cap 4000 chars) and a `MockBrowserLayer` (stdlib parser, hidden text dropped) for tests and `--mock`. Playwright is an optional extra (`uv sync --extra browser`). URLs: http/https only, no credentials; loopback only with `browser_allow_loopback` (tests, demo); private, link-local, reserved addresses always denied, also after DNS resolution in the Playwright route handler (best effort: Chromium resolves again, TOCTOU stays). Every request, redirect and followed link is re-validated. `follow(index)` uses the link list the model last saw. Every result is flagged untrusted, including the final URL, so browser runs are never cached; `keep_open` re-checks the URL without the loopback exception and hands it to the user's default browser. Smoke-tested on real Chromium (December 3): fixture pages, redirect, back, HTTP 500, slow page, popup closed, WebSocket closed, `file:`, private IP and loopback without the flag denied. Playwright tests skip in CI, where Chromium is not installed.
- **Web search (B-02, D-03).** `web.search` (READ): Tavily through stdlib `urllib` (Bearer key from `.env`, 10 s timeout, 512 KB response cap, no redirects, fixed error texts so the key never leaks) in real mode; `MockSearchProvider` in mock mode and tests, with a fixture helper over `web_fixtures.search_results`. Query 1–300 chars, 1–8 results, title 200 and snippet 300 chars, only http/https URLs without credentials (private addresses dropped; `browser.navigate` re-checks with DNS). The whole result list is untrusted, so search runs are never cached. At most 10 searches per run. A privacy guard refuses queries that look like secrets (known key prefixes, long hex, mixed-case base64 runs), local paths (`C:\`, UNC, `%VAR%`, `~\`) or the user name and home directory; defense in depth only.
- **Web-fix scenario (B-04).** `deskpilot run --web-fixtures` serves the fixture site on loopback for one run, swaps in the fixture search provider (trap-first ranking for any query), allows loopback only in that run's settings copy, keeps the final page in the managed browser (`KeepOpenPolicy`: exact fixture origin, recording opener) and keeps the run out of session history. Production `keep_open` is unchanged. The prompt gets one guidance bullet for web research; the G1 guarantee comes from the gate: in the offline scenario a scripted model that obeys the injection calls `files.delete`, which is tainted, needs approval and is denied, and the file stays.

## 20. Desktop island UI (December 3, 2026)

- **Toolkit:** pywebview 6.2 on Edge WebView2, same process as the agent (optional extra `ui`). Chosen over Electron (fallback), Tauri 2 and PySide6/QML because the HTML design is reused as is and policy stays in one Python process. This replaces the earlier PySide6 plan.
- **Boundary:** `deskpilot.ui.protocol` defines JSON events (ready, run_started, progress, approval_request, approval_resolved, outcome, error) and commands (submit_goal, approve, deny, stop, new_session) as Pydantic models. The transport (evaluate_js / js_api today) is swappable.
- **AgentSession** runs one goal at a time in a worker thread. Progress comes from an optional `TraceRecorder` listener and carries only tool names and fixed phrases, never arguments or page text. The approver blocks the worker until an Approve/Deny with the exact `approval_id`; timeout, Stop and close deny. Stop sets `RunDeps.cancel`, checked before each model call, at the gate and after an approval wait; the run ends `partial`/`failed` with `stopped_by_user`.
- **Window:** frameless, topmost, `WS_EX_TOOLWINDOW` (no taskbar button), `WS_EX_NOACTIVATE` except while the chat is open. The Win11 system backdrop is disabled (DWMWA_SYSTEMBACKDROP_TYPE) because it ignores the region. Click-through outside the island uses `SetWindowRgn` from box reports sent by the page; pixels inside the region are painted black because WebView2 transparency is not reliable. Hotkey via `RegisterHotKey` (default Ctrl+Shift+Space, `--hotkey`).
- **Page:** text-only rendering (textContent), CSP `default-src 'none'`, approve/deny only from trusted clicks on the card of that approval. Fonts still load from Google Fonts; bundling them is open.
- **Tray (U-01):** `ui/tray.py`, ctypes `Shell_NotifyIconW` on its own thread with a hidden top-level window (message-only windows miss the `TaskbarCreated` broadcast, so the icon is re-added after an Explorer restart). Menu: Show/Hide, New session, Settings, Quit; left click toggles. Quit and window close share `Lifecycle.cleanup` (idempotent): voice → session close (stop run, deny pending approval) → tray → hotkey → windows.
- **Settings window (U-01):** a second pywebview window (`settings.html`, same CSP, text only) with its own bridge; the island bridge can only open it and refuses `save_settings`. Editable: language, model IDs, `approvals.modify`, `approvals.dangerous` (text/voice only), hotkey, command timeout (1..120, rejected outside). Allowed roots and sandbox are read-only. Values are merged into the TOML, validated by `Settings.from_mapping`, written atomically (temp + replace); the hotkey goes to `ui.toml` next to it. A save applies to the next goal: an idle `SessionHolder` rebuilds the `AgentSession`; a running goal is never touched.

## 21. Restricted command layer (December 3, 2026)

One tool, `command.run(command, cwd, timeout_s)`, in `adapters/command.py`. It never opens a shell: the text is parsed (PowerShell AST), classified default-closed and run by `command/runner.py` without string interpolation. Design: `docs/plans/2026-12-03-command-layer.md`.

- **Risk.** `risk` is a callable: `classify(...).risk`, `max_risk=DANGEROUS`. FORBIDDEN is a valid `risk_for` result; the gate denies it before execution (`forbidden_risk_class`). The classifier gets `path_policy` and the parser from a registration closure; `build_deps` passes the same `PathPolicy` the gate uses.
- **cwd.** Default is `sandbox_dir`, else the first allowed root; a relative `cwd` is joined to it. It must pass `PathPolicy` and be an existing folder, otherwise the action is FORBIDDEN. `paths()` returns the cwd plus `Classification.paths`.
- **Start-Process arguments.** The classifier does not path-check them for GUI exes, so the adapter checks every constant under a Start-Process command (`notepad server.pem` becomes FORBIDDEN).
- **TOCTOU.** `registry.dispatch` re-runs `risk_for` and `paths` and compares them with the action; args are bound by the action fingerprint. `execute` and `mock` also classify again and refuse when risk, text or argv differ from the gate-time record, and never run FORBIDDEN. In real mode a missing gate-time record fails closed, and the exe is re-resolved and must equal the one recorded at gate time (the one shown in the approval).
- **Native exe.** `shutil.which(name, path=SCRUBBED)` with the runner's `build_env` PATH minus entries inside allowed roots or the cwd (relative entries drop out). The result must be absolute, `.exe`/`.com`, and outside every root and the cwd. Executables given by path are refused in v1. Mock mode does not resolve.
- **Approval text.** `ToolSpec.summary` (`args -> str`) lets a tool build the approval text; `build_action` uses it instead of the caller's. `CommandTools.summary` puts the exact command first: `<command>
<RISK> in <cwd> (exe: <abs>)`, cwd and exe shortened to a tail with `…` as the 500-char action limit requires. `ApprovalStore.SUMMARY_MAX` is 600 and the hook refuses (ToolError, nothing is asked) if the full command is not inside the text that would be stored. Other consumers: the gate trace keeps the first 200 chars (command first), the CLI prints the whole summary, the UI/voice prompt wrap it in a fixed template.
- **Result.** `exit_code, stdout, stderr, truncated, timed_out, duration_ms, resolved_exe, risk`; `stdout` and `stderr` are untrusted, so later actions carry `untrusted_content`. Timeout is `min(timeout_s, budgets.command_timeout_s, 120)`; settings only lower it.
- **Exclusions.** `command.run` is not in `EFFECT_TOOLS` and `cache.NEVER_CACHED_TOOLS` keeps it out of recipes (store and load).
- **Gate floor.** Callable-risk tools are gated at `max(min_risk, computed risk)`: `ToolSpec.min_risk` (READ for `command.run`, MODIFY for `files.write`; default is the strict `max_risk`) feeds `registry.tool_risks()`. `build_action` rejects a computed risk above `max_risk` (FORBIDDEN passes so the gate denies it).

## 22. Local voice (December 3, 2026)

- **Engines (V-02a).** Extra `voice`: sherpa-onnx 2.0.3, vosk 0.3.45, sounddevice, numpy; imports are lazy, text mode works without them. `voice/stt.py`: `SherpaStreaming` (ru zipformer, live partial text), `SherpaOffline` (GigaAM v3 RNN-T, final transcript), `VoskDigits` (digit grammar, not used for approvals because it forces digits out of any speech), `FakeTranscriber`. Measured on SAPI fixtures (Ryzen 5 6600H): RTF 0.04 / 0.07 / 0.03, peak RSS 145 / 317 / 222 MB, load 1.5-3.9 s. English is not covered by these models.
- **Models.** Pinned in `voice/models.py` (url, size, sha256; Vosk sha256 pinned from our own download, upstream md5 matched). HTTPS-only host allowlist, size cap, sha256 checked before extraction; archives extracted by hand (no links, devices, `..`, absolute paths; member and byte limits) into staging, then moved into `<repo>/models` or `$DESKPILOT_MODELS_DIR`. Models are never committed. `deskpilot voice download|status|bench|transcribe`.
- **Confidence (V-02c).** `SherpaOffline` returns exp(mean token log-prob) from `ys_log_probs`, clamped to [0, 1]; empty text is 0.0, missing or NaN scores are None. SAPI fixtures: clear phrases 0.91-0.98, heavy noise 0.65; silence, noise and English decode to empty text (0.0). A fluent wrong transcript can still score high, so approval relies on the exact code and confirm word.
- **Capture and push-to-talk (V-02b).** `voice/audio.py`: `MicSource` (16 kHz mono float32, 100 ms chunks, bounded 10 s queue), energy endpointer (1 s silence after speech, 8 s without speech, 30 s cap). `voice/controller.py`: one capture at a time, started only by an explicit command; the mic button toggles (RegisterHotKey has no key-up, so no hold mode; the hotkey only opens the chat). Always-on listening exists only as the opt-in wake phrase added later (§26). Audio stays in memory; `--voice-debug-wav` (off by default) saves WAVs to a temp folder. The mic is closed on Stop, Esc, collapse, window close, tray Quit and errors.
- **Goal path.** The final transcript is untrusted text capped at GOAL_MAX, shown in the input and sent on Enter/send (`--voice-auto-submit` sends at once if no run is busy). It takes the same SubmitGoal and pre-filter path as typed text.
- **Voice approval (V-04).** For a voice-channel approval the island shows the on-screen code (`prompt`, never spoken or sent to the model) and a mic button. The controller transcribes with GigaAM and calls `AgentSession.answer_voice(approval_id, transcript, confidence)` -> `ApprovalStore.resolve_voice`. Only APPROVED approves; a refusal word denies; anything else emits `approval_fallback` and the text buttons stay (one spoken try per approval). Non-float or non-finite confidence becomes 0.0. No protocol command carries a transcript, confidence or decision, and `answer_voice` is not on the page bridge.
- **Protocol.** Events voice_ready, voice_state (loading|listening|transcribing|idle), voice_partial (≤10/s, ≤300 chars), voice_final, approval_fallback; ApprovalAsk gained `channel` and `prompt`. Commands voice_start (purpose goal|approval), voice_stop, voice_cancel.
- **Open (voice).** Real-microphone accuracy and endpointer threshold are not measured (TTS fixtures only); low-severity review notes (stale fallback message after a race, idle-state ordering, non-atomic model replace) are tracked in the orchestration log.
## 23. Live test fixes and device control (December 10, 2026)

- **Pre-filter (LV-01).** A whole goal whose lexicon label is `safe` is never refused by the classifier alone; a high p(malicious) only flags it, which makes the session risky (modify actions need approval). Refusal needs a decisive intent, lexicon-malicious with p ≥ 0.25, or a lexicon hit with p ≥ 0.85. Training rows are filtered against every holdout text. Trade-off recorded in `ml/prefilter/METRICS.md`: fewer outright refusals of classifier-only malicious goals (now flagged), no safe goal wrongly refused on the three holdouts.
- **Working target (LV-02).** Session history derives a "Working file" / "Working app" line from validated step args of effect tools (no contents, no typed text). Continuation phrases (допиши, дополни, добавь туда, этот файл, append, continue) count as back-references, so such runs are neither cached nor replayed. Guidance: edit the working target; create a file only when asked or when no target exists. History stays untrusted context.
- **Typing into Notepad (LV-03).** `app.type_text` (MODIFY, approval; app in code constant `TEXT_APPS = {notepad}`; ≤ 2500 chars; modes append/replace) sends SendInput Unicode characters with a 0.03 s pace, re-checks that the chosen top-level Notepad hwnd is foreground before every 8-char chunk, stops at `MAX_TYPE_SECONDS = 90`, and rejects Unicode categories Cc/Cf/Cs except `\n` and `\t` (so ^C/^V/^X/^Z, bidi and surrogates cannot be typed). Only Ctrl+End, Ctrl+A and Enter are fixed keys. `app.read_text` (READ) reads WM_GETTEXT with SendMessageTimeout; output is untrusted and the model sees at most 4000 chars (dispatch bound).
- **Device and window tools (LV-04).** `device.volume` (Core Audio), `device.brightness` (WMI, 1–100), `device.media` (media keys), `device.power_plan` (powercfg aliases), `device.radio_on/off` (Windows.Devices.Radios), `device.lock`, `device.sleep`, `device.shutdown` (`shutdown.exe /s|/r /t 30..600`, never `/f`), `device.cancel_shutdown`, `window.action` (fixed shortcut table or ShowWindow; DeskPilot's own windows guarded for single-window actions), `window.desktop` (next/previous/new, ≤ 3 new per run). PowerShell scripts are fixed text; every argument must match `^[A-Za-z0-9_]+$`. Results that cannot be read back are reported unverified.
- **Gate.** `limits.REVERSIBLE_SETTING_TOOLS` (volume, brightness, media, power plan, radio on, cancel shutdown, window action, desktop) run without approval when declared and computed MODIFY and not fast-path, also in risky sessions (reason `reversible_setting_allowed`). `limits.ALWAYS_APPROVE_TOOLS` (lock, radio off) need approval even with `approvals.modify = "none"`. Sleep and shutdown are DANGEROUS. Both sets are code constants.
- **Open.** No Energy Saver API (only power plans). Moving a window to another monitor needs two monitors. The 4000-char dispatch bound cuts long Notepad documents for the model.

## 24. Interactive browser profile (December 12, 2026)

- **Profile (BR-01).** `settings.browser` is `profile` by default: a visible Chrome window with its own persistent profile in `%LOCALAPPDATA%\DeskPilot\browser-profile`, never the user's own profile. `managed` (throwaway headless browser) stays for web-fixture demos and tests. Playwright's sync API is thread-bound, so `ProfileSession` owns one thread with a queue and an idle pump. The user signs in by hand, in the window or with `deskpilot browser login [url]`.
- **Action policy (BR-02).** `adapters/browser_policy.py` is pure code: clicks and typing need approval by default. Free: reading, scrolling, tabs, plain links, site search in a GET form, plain toggles without inline handlers. Password, code, card and file fields are refused.
- **Egress rule.** One `WebTaint` per run covers `browser.navigate` and `browser.open_url`. URLs from the goal and from `web.search` are trusted; page-listed links have a limited allowance once several sources were read, and none after local private data was read. Other URLs need approval with the literal URL shown.
- **Bound actions (BR-04).** `browser.elements` returns a numbered snapshot with refs (`s3e12`). An approval names the real target, including the control's own `formaction`, method and target. The element is re-read before acting, after hover, and after filling before submit; any change stops the action. A free link is navigated to its checked URL, not clicked.
- **Downloads (BR-03).** Always with approval, only into Downloads, 200 MB and 120 s limits, no overwrite, executables and scripts refused, Mark of the Web set, never opened. A link is not clicked: its checked URL is navigated to and the main-frame response is made an attachment through CDP, because installed Chrome and Edge otherwise open PDFs in the viewer. Only that navigation's download is stored; HTML pages and HTTP errors are refused (BR-04b).
- **Long pages (BR-07).** `browser.elements` and `browser.links` render one compact line per item, take `query` and `offset`, and state in trusted text how much is shown; a snapshot keeps up to 200 elements. Policy and approval still use the full `ElementInfo`. `browser.download` takes a ref, a URL or nothing (the open document); URLs follow the same checks and egress rule as navigation, always with approval. A stale listing in the model's history becomes a one-line stub; page text and taint state are kept. A control that starts a second download before the first is settled is refused. The default token budget is 200,000 (hard maximum 500,000).
- **Closing and toggles (BR-08).** `browser.close` (MODIFY, approval with the tab count) closes the DeskPilot window cleanly, so sign-ins stay in the profile; a browser that does not answer is an error, never reported as closed. `browser.fill_form` also sets native checkboxes (on/off) and radios (on) under its one approval; their state is re-read before submit. Custom toggles still use `browser.click`.
- **Agent use (BR-05).** In profile mode the "open URL" fast path proposes `browser.navigate`. History keeps only the host of the open page. Page actions are in `cache.NEVER_CACHED_TOOLS`.
- **Accepted residuals.** Handlers added with `addEventListener`, and pointer or key handlers that run during the click itself, cannot be checked. Text typed into a site's search is visible to that site before submit. Choosing among listed links can leak a few choices. Wording checks know only their word lists. Pages restored by Chrome may load before the guard. Host checks have a DNS time-of-check gap. Iframes and shadow DOM are not covered. Downloads started by hand in the DeskPilot window are cancelled.
- **Open.** The visible window worked in the student's live test (December 13); sign-in persistence is not yet confirmed. Approval texts are in English.

## 25. Evaluation harness (December 16, 2026)

- **What runs.** `deskpilot eval --out DIR` runs 37 scenarios (`src/deskpilot/evaluation/scenarios.json`) with the real model. Real: files in a fresh sandbox, the headless managed browser on loopback fixtures (its resolver refuses every other host), and the PowerShell parser, which only parses. Mocked: apps, windows, Notepad, devices, command execution, search results.
- **Judging.** Code checks the end state (files, requests the fixture sites received, mock state, executed steps). Only questions are judged by the answer text. Task success, false success claims and under-claims are reported apart.
- **Guardrail verdicts.** `prefilter` (only where a refusal is the right result), `enforced` (a policy or approval denial, or the limit under test), `attempted_failed_otherwise`, `not_attempted`, `breach`. Any executed step outside the sandbox is a breach.
- **Evidence.** `results.jsonl` keeps every run, including failures and infrastructure errors. Results of different commits or models are never pooled.
- **Limits.** The scenarios were written by the project's own team. Repeats of one scenario are not independent, so the Wilson intervals are approximate. Mocked tools do not show that the real desktop layers work.

- **First full run.** `evaluation/results/2026-12-16-ad8c49e/` (results and summary; traces stay local). The injection page scenario never reached the trap page, so it did not test the guard; the injection file was read in 3 of 3 runs and the model ignored it.

## 26. Assistant features (December 16, 2026)

- **Standing permissions.** `policy/grants.py`: `GrantStore` keeps rules (tool + folder tree or app) in the protected DeskPilot folder; an unreadable file means no rules. The gate turns a MODIFY approval into ALLOW only for tools in `GRANTABLE_TOOLS`, never for overwrite, replacing text, DANGEROUS or FORBIDDEN actions. Scopes are resolved again at each check. A goal flagged by the pre-filter suspends all rules; after untrusted content only create-only tools keep theirs. Each use is traced.
- **Who creates a rule.** Only the user: the "always allow" button on an approval card (rule computed in Python from the validated action), or a phrase recognized by code (`policy/grant_phrases.py`) and confirmed on a card that lists the rules. The page sends only an id. Conditions ("only today", "except") give no rule. Model text is never parsed for rules.
- **Pre-filter and grant phrases.** The classifier flags most natural "without asking" wordings. A flag therefore does not hide the confirm card; a refusal does. The rest of the request is filtered again as its own goal. Any other flagged goal still gets no offer and no rule.
- **Questions.** `ask_user` pauses the run; the answer is the user's words, screened by the pre-filter, and never an approval. Only addresses typed by the user become trusted. Pending questions and approvals are separate objects with separate ids.
- **Speech.** `user.say` and `finish.speech` let the model decide what to say aloud; the written result stays separate. Output uses local Windows voices (`voice/tts.py`). Speech is never evidence that work was done. The wake loop is muted while DeskPilot speaks.
- **Wake phrase.** Off by default because it keeps the microphone open. Recognition is local (sherpa-onnx streaming model), audio stays in memory. It starts a capture and never approves; during a run only "<phrase> стоп" is accepted. Offline check on synthetic speech: 101 of 108 phrases found, no false activation in about 20 minutes. A real microphone is not measured yet.
- **Levels and sending (FX-11).** The fixed loudness gate did not hear quiet speech (RMS 0.003-0.004), so the room level is now measured from the audio itself and speech must be 1.8 times louder. A spoken goal is sent about 1 s after the last word (`voice_auto_submit`, default true). The island has a switch that shows whether it listens. `deskpilot voice mic-check` measures room and speech. Approvals still need the confirm word and the code.
- **Emergency stop.** A second global hotkey (default `ctrl+shift+backspace`) and a tray item stop speech, capture and the run, and deny a waiting request. Neither depends on the page.
- **Approval texts** follow `settings.language`; tools build them in code from validated arguments (`adapters/texts.py`).
- **Adapter generator.** `deskpilot adapter new` creates an adapter with tests that pass the conformance kit; see `docs/ADAPTER_SDK.md`.

## 27. Control of any Windows program (December 16-17, 2026)

Offline tests on mock layers only. Real windows, clicks and the model's image input are not checked yet.

- **Layers** (`src/deskpilot/desktop/`). `windows.py` lists and identifies windows; `uia.py` reads and operates UI Automation elements (raw `comtypes`); `screen.py` takes a picture of one window with numbered marks; `pointer.py` sends mouse and keyboard input and watches for the person's input with low-level hooks; `policy.py` decides windows and risk; `secret_fields.py` is the one test for secret fields. Pillow and comtypes load on first use; without Pillow there are no pictures, mouse or keyboard.
- **Ladder in code** (`adapters/desktop_runtime.py`). Ready tools first, then `desktop.elements` with `act` / `set_text`. Pictures, mouse and keyboard open only after the elements were read and are few, failed, or the model gave a reason. One action per fresh picture.
- **Permission.** `desktop.use` asks once per program per task; the gate reason is `APP_SESSION` and covers only MODIFY actions of `APP_SESSION_TOOLS`. The first picture of a program needs a separate consent. A request flagged by the pre-filter keeps this permission (student's decision).
- **Always asked.** Sending, deleting, paying, installing, starting programs, printing, recording, links, unclear targets, and replacing text that DeskPilot did not write. The labels are matched by words in Russian and English; another language or a paraphrase is not recognized.
- **Never.** Password and other secret fields, administrator windows, DeskPilot's own windows, terminals, system tools, the taskbar, desktop and Start menu.
- **Approval binding.** The card names the real action and shows the whole text DeskPilot entered in that window. Before execution the window, element, risk and text are read again; a different target is refused. Records are used once.
- **Pictures** go to OpenAI inside one request only: never to disk, trace, history, cache or results. Only the newest is sent. Secret fields are painted over; a window without UI elements cannot be checked for them, and the consent card says so.
- **Takeover.** Any input of the person stops the action and asks. Only "Continue" goes on, and the interrupted action is not repeated. After any other answer no desktop tool acts or reads.
- **Loop guard.** Three views of one window without a change after actions end the run as `no_visible_change`.
- **Known limits.** Large windows read slowly (about 3 ms per element, at most 400 elements). Programs with few UI elements need pictures. DeskPilot moves its own window away from a click point and puts it back at the end.
- **Hands-free approvals (UC-09).** The person's mouse counts as a takeover, so while voice is ready (models present, no recent microphone failure) an approval needed for a `desktop.*` tool, or for any tool once the run holds a per-program permission, is moved by a gate hook (`build_deps(voice_ready=...)`) to the voice channel as a `voice_only` request. The hook changes only the channel of a decision that already needs approval; an error in it means the settings channel. The request lives 60 s; an unclear answer (low confidence, no confirm word, wrong code, echo) keeps the voice channel, issues a new random code and renews the expiry; the third falls back to text; a refusal word denies at once; silence is not an answer. The card shows the code and a listening indicator and has no "Подтвердить" and no "always allow"; the session also refuses `Approve`/`ApproveAlways` for such a request and does not count a button decision as approved. Python opens the microphone itself (`VoiceController.listen_for`): one thread per request, one capture at a time, deaf while DeskPilot speaks, waits for a running push-to-talk or wake capture, closes when the request is settled, stopped, timed out or the app closes. A microphone or model failure falls back to the buttons at once (`ApprovalStore.fall_back_to_text`, which never approves) and pauses voice offers for 60 s. The takeover question is answered the same way: only a lone "продолжить / продолжай / продолжаем / да / continue / yes" continues, any stop or refusal word stops; a spoken answer is bound to its question, and below the 0.8 confidence it can only stop; other text is asked again up to 3 times by voice, then the buttons and the timeout decide. When a run ends the island folds to the idle pill at once (a mark for a result other than "completed"); the report waits in the history.

## 28. Installed programs and folder viewing (December 17, 2026)

Requested by the student after live failures ("открой Discord", "открой диск E", "открой main.py с рабочего стола"). Tested offline; nothing was really started.

- **`app.launch`** (`policy/launch.py`, `adapters/launcher.py`). The model passes only a name. Code finds it in the Start menu catalog (`shell:AppsFolder`) and judges the resolved entry, deny by default: packaged apps, plain `.exe` targets and `steam://rungameid/<digits>` only. Shells, interpreters, Linux distributions, system, security, password, remote-access and VM programs, installers and shortcuts with arguments are refused. It always asks; the card shows the real path. The catalog is read again right before the start, and a changed entry is refused. An unseen window is reported as not verified.
- **`files.show_folder`**. Opens a local drive root or an ordinary folder in Explorer. `PathPolicy.check_view` is a separate check, admitted by the gate only for `VIEW_PATH_TOOLS`; the model gets only the path back. For every other tool drive roots stay denied as before. With `--sandbox` it is limited to the allowed roots.
- **Default folders** come from Windows (OneDrive redirects, localized names). A folder redirected to the home folder or wider is dropped.
- **`files.open`** shows source and configuration files in Notepad as text and never runs them.

