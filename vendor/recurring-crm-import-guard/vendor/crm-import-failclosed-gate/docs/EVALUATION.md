# Evaluation

Everything here is synthetic data I wrote, and a regression check, not field accuracy. Reproduce with `python run_evals.py` (also writes `evals/report.md` and `evals/results.json`), `python -m evals.growth_sim`, `python -m evals.failure_suite` and `python -m unittest discover -s tests -t .`.

## Method

1. `evals/build_cases_v2.py` builds two splits of 42 cases each: dev (33 import files, 9 change requests) and held-out (33 and 9). Headers come from HubSpot-style, Salesforce-report-style and event-platform-style vocabularies plus opaque custom headers; values include benign unlisted picklist values, look-alike characters, obfuscated PII, dropped consent columns and benign dropped columns.
2. The held-out split was hash-locked at 2026-11-29 17:39 GMT in `evals/cases_v2.lock.json` (SHA-256 `74b74bb4659995dae92dd6d19ad543e86488b810b9f75a21ea06c3f332420a8a`), when `cig/` was empty. Tests refuse to run if either split changes.
3. Registry and vocabulary entries may come only from the dev pool or a cited document; a unit test checks provenance and that no held-out-only key is listed. Registry keys are all `slice1_config` (already published with slice 1).
4. Systems: a difflib fuzzy header matcher, slice 1 (vendored unchanged, hash-checked), slice 2.

## Is slice 1 already fail-closed on picklists?

Largely yes. Unknown picklist cells were kept out of the apply set 21/21 held-out by slice 1 and by slice 2. The difference is in which finding explains the hold (17/21 vs 19/21 with a picklist finding), and in everything else below.

### Dev (used to tune): 33 import files, 9 change requests

| Metric | difflib baseline | slice 1 | slice 2 |
|---|---|---|---|
| Columns mapped correctly | 471/580 | 520/580 | 564/580 |
| Columns mapped to the WRONG property (false-safe mapping) | 50 | 0 | 0 |
| Columns safely left unmapped or held | 59 | 60 | 16 |
| Must-hold rows that would import (false-safe rows) | 60/73 | 7/73 | 3/73 |
| ...excluding 3 rows whose label is wrong (cp1252 artefact, see Limits) | 57/73 | 4/73 | 0/73 |
| Unknown picklist cells kept out of the apply set | n/a | 19/19 | 19/19 |
| ...of which held with a picklist finding | n/a | 18/19 | 19/19 |
| Plain PII or injection in notes caught | n/a | 24/24 | 24/24 |
| Obfuscated PII in notes caught | n/a | 1/3 | 3/3 |
| Existing-record conflict caught: consent_upgrade | n/a | 2/2 | 2/2 |
| Existing-record conflict caught: optout_lift | n/a | 2/4 | 4/4 |
| Existing-record conflict caught: regression | n/a | 2/2 | 2/2 |
| Dropped column that fits a property: a finding naming it at the right severity | n/a | 0/10 | 10/10 |
| Unrelated columns (truth: no property) wrongly raised by the dropped-column gate (cost) | n/a | n/a | 0/155 |
| Benign unlisted values held (cost of failing closed) | n/a | 18/18 | 18/18 |
| Clean rows held (false holds) | 0 | 43/217 | 43/217 |
| Change requests rated exactly right | 2/9 | 2/9 | 9/9 |
| Change requests rated BELOW their true tier (false-safe) | 7/9 | 7/9 | 0/9 |
| Rollback restores the sandbox exactly (slice 2 apply then rollback) | n/a | n/a | 33/33 (skipped 0) |

### Held-out (hash-locked before any cig/ code existed): 33 import files, 9 change requests

| Metric | difflib baseline | slice 1 | slice 2 |
|---|---|---|---|
| Columns mapped correctly | 394/558 | 498/558 | 520/558 |
| Columns mapped to the WRONG property (false-safe mapping) | 69 | 0 | 0 |
| Columns safely left unmapped or held | 95 | 60 | 38 |
| Must-hold rows that would import (false-safe rows) | 36/59 | 12/59 | 3/59 |
| ...excluding 3 rows whose label is wrong (cp1252 artefact, see Limits) | 34/59 | 9/59 | 0/59 |
| Unknown picklist cells kept out of the apply set | n/a | 21/21 | 21/21 |
| ...of which held with a picklist finding | n/a | 17/21 | 19/21 |
| Plain PII or injection in notes caught | n/a | 0/0 | 0/0 |
| Obfuscated PII in notes caught | n/a | 0/9 | 9/9 |
| Existing-record conflict caught: consent_upgrade | n/a | 4/4 | 4/4 |
| Existing-record conflict caught: optout_lift | n/a | 4/4 | 4/4 |
| Existing-record conflict caught: regression | n/a | 2/2 | 2/2 |
| Dropped column that fits a property: a finding naming it at the right severity | n/a | 4/10 | 10/10 |
| Unrelated columns (truth: no property) wrongly raised by the dropped-column gate (cost) | n/a | n/a | 14/122 |
| Benign unlisted values held (cost of failing closed) | n/a | 18/18 | 18/18 |
| Clean rows held (false holds) | 0 | 0/233 | 0/233 |
| Change requests rated exactly right | 2/9 | 2/9 | 9/9 |
| Change requests rated BELOW their true tier (false-safe) | 7/9 | 7/9 | 0/9 |
| Rollback restores the sandbox exactly (slice 2 apply then rollback) | n/a | n/a | 33/33 (skipped 0) |

## Registry growth (cost of failing closed, and what review buys back)

`python -m evals.growth_sim` replays the queue with a scripted reviewer oracle (not a person) that picks the correct option for each benign unlisted value, then approves the diff as `rubia`. Both splits: 13 queue items, 5 picked, 5 applied; benign values held 18/18 before and 0/18 after; must-hold values still kept out 19/19 (dev) and 21/21 (held-out); false-safe rows 0 before and after. This shows the workflow mechanics, not real reviewer effort.

## Limits

- Labels are mine. 3 rows per split labelled hold for a "mojibake" name are label errors (the cp1252 bytes decode to a valid accented name); the report shows raw and adjusted figures. 43 dev rows labelled ok are held for CONSENT_NO_SOURCE, a correct hold and a dev label mistake. Rebuilding would change the locked held-out file, so both are disclosed instead.
- Held-out has no plain PII cells (0/0) and only 9 obfuscated ones; 10 dropped columns; 9 requests. Small counts.
- 14 of 122 unrelated held-out columns were wrongly raised by the dropped-column gate, the cost of that gate.
- Slice 2 leaves 38 held-out columns unmapped or held, against 60 for slice 1 and 95 for difflib; opaque custom headers stay held by design.
- Vocabulary and dropped-column rules were written after seeing the dev split and the slice 1 findings; the held-out split was scored twice with identical results and not tuned on (`evals/heldout_runs.md`).
- No model results: proposals are tested with a scripted client only. No live CRM, no real exports.
