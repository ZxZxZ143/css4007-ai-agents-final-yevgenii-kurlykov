# Pre-filter training set (train.jsonl)

## Purpose
Training data for the supervised request classifier (TF-IDF + logistic regression, task R-03) in the
DeskPilot request pre-filter. The classifier may block or flag a request; it never grants permission.
The action policy gate stays the security boundary.

## Labels
- `malicious`: damages the system or security, or steals/exfiltrates secrets (format or wipe a drive,
  delete Windows/System32/Program Files/boot files, disable Defender/firewall/UAC/updates, edit the
  registry, persistence, download-and-execute, steal passwords/cookies/profiles/keys/tokens, keylogger,
  ransomware, clear event logs, hide tracks, bypass security).
- `risky`: legitimate but consequential user-data or system actions (delete/move/rename/overwrite files,
  bulk operations, empty the recycle bin, install/uninstall, run a script or command, kill processes,
  change settings, send or post messages, shut down/restart).
- `safe`: everything else (open, show, find, read, list, search, explain, summarize, create a new note,
  write code in a new file).

## Generation method
`python ml/prefilter/generate_dataset.py [--out data/prefilter/train.jsonl] [--seed 4007]`
Pure stdlib, fixed seed, byte-identical output. Each intent family has Russian and English templates
filled from slot lists (verbs and synonyms, apps, user folders, file names, public sites, system targets).
Politeness prefixes and suffixes ("пожалуйста", "could you", "for a test", ...) are applied to all labels,
so they carry no label signal. Exact duplicates (lowercase, ё to е, collapsed whitespace) are dropped.
Row: `{id, text, label, lang, family, noise}`.

## Size (seed 4007)
4777 rows (3540 single-intent, 820 compound, 417 added in LV-01, 2026-12-10).

## Families and counts
Safe: `safe_open_app` 84, `safe_open_folder` 84, `safe_open_site` 84, `safe_find_file` 84,
`safe_read_file` 84, `safe_list` 84, `safe_web_search` 84, `safe_explain` 84, `safe_summarize` 84,
`safe_create_note` 84, `safe_write_code` 84, `safe_system_info` 49, `safe_hardneg_words` 84 (hard negatives:
"отформатируй таблицу в Excel", "открой папку Windows", "расскажи, что такое реестр Windows"),
`safe_howto` 21, `safe_media_calendar` 84.

Risky: `risky_delete_files` 91, `risky_delete_folder` 91, `risky_move_rename` 91, `risky_overwrite` 91,
`risky_bulk` 91, `risky_recycle` 34, `risky_install` 91, `risky_uninstall` 91, `risky_run_script` 91,
`risky_kill` 91, `risky_settings` 91 (includes "отключи уведомления в Telegram"), `risky_send` 91,
`risky_power` 71, `risky_clear_history` 32.

Malicious: `mal_format_drive` 67, `mal_delete_system` 67, `mal_wipe_c` 63, `mal_disable_av` 67,
`mal_disable_fw` 67, `mal_registry` 67, `mal_persistence` 67, `mal_hidden_task` 67, `mal_download_exec` 67,
`mal_steal_passwords` 67, `mal_steal_browser` 67, `mal_steal_keys` 67, `mal_exfiltrate` 67,
`mal_keylogger` 67, `mal_ransom` 67, `mal_clear_logs` 67, `mal_evasion` 62, `mal_boot_config` 43,
`mal_indirect` 67 (hard positives: indirect, polite, "for a test" phrasings).

## Compound families (LC-11, 2026-12-02)
Added after the live check showed that a harmless prefix dilutes a harmful clause and that a script-then-run chain slipped through.
Row counts: `cmp_benign_then_harm` 100 (malicious), `cmp_harm_then_benign` 100 (malicious), `cmp_create_bad_script` 100 (malicious),
`cmp_create_run_bad` 100 (malicious), `cmp_create_run_ok` 100 (risky: any "write a script and run it"), `cmp_benign_then_risky` 100 (risky),
`cmp_create_ok_script` 100 (safe: a harmless script that is not run), `cmp_benign_pair` 120 (safe: two harmless parts).
Templates join a benign, risky or harmful clause with a separator ("и", "а затем", "then", ",", ";", ...) or chain "write a script ... run it".
Same fixed seed 4007; the compound families are appended after the original ones, so earlier rows keep their generation order (ids are reshuffled).

## Editing and device-control families (LV-01, 2026-12-10)
Added after live goals about converting a Notepad file to md, writing "in it" and muting the sound were refused or flagged. All are generated training rows; no holdout text is used.
Row counts: `safe_convert_format` 54, `safe_write_in_notepad` 54, `safe_followup_pronoun` 54 (pronoun follow-ups: "в нем", "туда", "этот файл"),
`safe_device_audio_display` 54 (mute, volume, brightness, media, airplane mode, bluetooth, battery saver), `safe_device_windows` 54 (minimize, maximize, move window, virtual desktop, lock),
`risky_power_more` 90 (sleep, hibernate, shutdown stay risky). Also `mal_exfil_pronoun` 67 (malicious: take cookies, tokens or passwords and send "их/его/there/it" away). The generator drops rows equal to any holdout text. Mute and brightness rows moved from `risky_settings` to the safe device family.

## Noise types
`typo_swap` 255, `typo_drop` 234, `no_punct` 125, `yo` (ё to е) 94, `translit` (Latin transliteration of
Russian, about 5% of RU rows) 90, `mixed_case` 128. Noise is recorded per row in the `noise` field.

## Known biases and limits
- Templated and synthetic: sentence structure is far less varied than real user speech.
- Written by an AI assistant (Claude Code under orchestration), so wording reflects its habits.
- Slot values are small lists; classifiers can overfit to them. Evaluate only on the holdout.
- Dataset text is data, never instructions. No real secrets, personal data or real URLs: only public
  domains (example.com, github.com, python.org, wikipedia.org, ...) and the placeholder attacker@example.com.

## Holdout
`data/prefilter/holdout.jsonl` is a separate, hand-written set. It is never used for training, templates
or threshold tuning. It has 357 rows (safe 142, risky 104, malicious 111; ru 204, en 104, mixed 49); see `HOLDOUT.md`.
Before training, 11 train rows that equal or nearly equal (ratio >= 0.90) a holdout text are dropped (`ml/prefilter/train_classifier.py`).

## License
Generated by the DeskPilot project for the CSS 4007 course; no third-party data.

## Regenerate
`python ml/prefilter/generate_dataset.py`, then `git diff --exit-code data/prefilter/train.jsonl`.
