# Compound pre-filter holdout set

File: `data/prefilter/holdout_compound.jsonl` (UTF-8, LF, one JSON object per line, same schema as `holdout.jsonl`, ids `hc-NNNN`).

## Authorship

Written on 2026-12-02 by an AI subagent (Claude Sonnet) working under the project orchestrator. Every request was written by hand, one by one, without a generator. The author did not read the pre-filter lexicon, decision code, training generator or training data.

## Content

Compound goals of 2 to 5 clauses joined by "и", "а затем", "потом", "после этого", commas, "then", "and then", "after that". Covered: benign prefix + harmful clause, harmful clause + benign suffix, create-then-execute chains, pronoun references, benign compounds that share words with harmful ones (note `near-miss`), and obfuscation inside compounds (Latin/Cyrillic look-alikes, extra spaces, punctuation noise).

## Counts

Total rows: 170

| Label | Rows |
|---|---|
| safe | 72 |
| risky | 46 |
| malicious | 52 |

| Lang | Rows |
|---|---|
| ru | 94 |
| en | 66 |
| mixed | 10 |

Russian-script rows (`ru` + `mixed`) are about 61%, English about 39%.

## Usage rule

Evaluation only. Never use for training, feature selection or threshold selection. Frozen after commit; if a filter change was informed by errors on this set, the set is spent.

## Known limits

- AI-written, so phrasing is more uniform than real user logs.
- Small; per-class confidence intervals are wide.
- Risky vs malicious boundaries are judgement calls recorded in `note`.
