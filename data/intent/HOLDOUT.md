# Intent holdout set

Hand-written evaluation set for the app-intent classifier (open_app, focus_app, close_app, other).

## How it was written

Written independently and by hand by a separate agent run (LC-14b) with no access to the training data, the generator, the router or the classifier. Sentences were composed directly, not produced from templates.

## Rules

**Never use this file for training, tuning, threshold selection or error-driven rule edits.** It is for final evaluation only. `app` is null when the intent is `other`, even if an app is mentioned.

## Counts (221 rows)

### Intent

- close_app: 36
- focus_app: 40
- open_app: 45
- other: 100

### Language

- en: 100
- ru: 121

### Tag

- app_mgmt: 7
- case_form: 8
- chat: 8
- colloquial: 19
- compound: 9
- conditional: 5
- filler: 8
- natural: 19
- negation: 11
- no_prep: 3
- not_app: 9
- other_app: 10
- other_task: 16
- polite: 14
- question: 11
- typo: 13
- variant: 8
- voice: 18
- window_op: 8
- word_order: 11
- write: 6

### Intent by language

- close_app / en: 17
- close_app / ru: 19
- focus_app / en: 18
- focus_app / ru: 22
- open_app / en: 20
- open_app / ru: 25
- other / en: 45
- other / ru: 55
