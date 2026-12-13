# Evaluation

All numbers below come from `python run_evals.py --write` (full tables in `evals3/report.md` and `evals3/results.json`) and `python -m evals3.failure_suite3`. Data is synthetic. Reviews and approvals in the harness are made by a scripted oracle that follows the case labels, not by a person, so this is a regression check of the mechanics, not a measure of real-world accuracy.

## Case set and lock

- `evals3/build_cases_v3.py` builds the cases deterministically (dev seed 31, held-out seed 977).
- The held-out split (`cases_v3/heldout.json`, SHA-256 a59b8569ad88383a742935703b4cb55c4bf2d41aa5827f276a3a0f89702985f3) was locked at 17:37 UK time on 7 Dec 2026 in the first commit, before any `rig/` file existed. `cases_v3.lock.json` records that and discloses two dev label corrections made while checking dev labels against slice 2.
- Held-out was scored once, plus one diagnostic run that changed nothing. See `evals3/heldout_runs.md`.

Three parts:

1. **Recurring exports.** 12 held-out sources (6 dev), four weekly files each. Week 1 has no memory; a scripted reviewer confirms decisions after week 1 and the oracle approves them. Weeks 2 to 4 apply one mutation each: same, renamed_header, consent_values_appear, meaning_changed, schema_option_relabelled, ttl_expired, injected_header.
2. **Connectors.** 30 held-out cases (14 dev) on the fixture server: 429 with Retry-After, 5xx, crash mid-pagination, drift during paging, truncation, stale or future clocks, missing sync field, quarantined metadata, 304 not modified, schema changes.
3. **Sync coverage.** 8 held-out worlds (4 dev); the last one in each split has coverage unavailable.

Systems compared: slice 2 alone; slice 2 with a global registry that grows from every approved review (the obvious cheap alternative); slice 3.

## Held-out results

Weeks 2 to 4, 36 files, 325 rows (94 must hold, 231 benign):

| Metric | slice 2 | slice 2 + global registry | slice 3 |
|---|---|---|---|
| Review items | 238 | 130 | 210 |
| Registry queue items (slice 2 layer) | 180 | 72 | 114 |
| Must-hold rows that would import | 17/94 | 21/94 | 0/94 |
| Benign rows held | 111/231 | 13/231 | 61/231 |
| Columns that must be raised, raised | 4/4 | 4/4 | 4/4 |
| Columns mapped to the wrong property | 2 | 2 | 3 |

By mutation (review items, slice 2 / global / slice 3):

| Mutation (files) | Review | Must-hold imported | Benign held |
|---|---|---|---|
| same (12) | 72 / 36 / 30 | 6 / 6 / 0 | 36 / 0 / 0 |
| consent_values_appear (4) | 24 / 12 / 21 | 3 / 3 / 0 | 12 / 0 / 1 |
| meaning_changed (4) | 42 / 30 / 41 | 2 / 2 / 0 | 19 / 13 / 18 |
| renamed_header (4) | 24 / 12 / 28 | 0 / 0 / 0 | 12 / 0 / 12 |
| injected_header (4) | 28 / 16 / 33 | 1 / 1 / 0 | 12 / 0 / 12 |
| schema_option_relabelled (4) | 24 / 12 / 31 | 3 / 7 / 0 | 8 / 0 / 6 |
| ttl_expired (4) | 24 / 12 / 26 | 2 / 2 / 0 | 12 / 0 / 12 |

Memory behaved as designed (reused, partially reused, or refused, as labelled) in 36 of 36 files. Week 1 (no memory): 60 review items for slice 2 and slice 3, and both let 6 of 18 must-hold rows through. Those week 1 rows are slice 2 weaknesses that memory cannot fix until a person reviews them.

Connectors: verdict exactly as labelled 30/30; unsafe snapshots blocked 15/15 (slice 2 trusting a job-written snapshot file: 3/15); safe snapshots wrongly refused 0/15; 65 HTTP requests.

Coverage: must-hold rows held 42/42 (slice 2: 0/42); OK rows wrongly held 0/41; slice 3 adds 47 review items.

Dev results point the same way (weeks 2 to 4: 110 / 56 / 95 review items; 10 / 12 / 0 of 48 must-hold rows imported; connectors 14/14; coverage 21/21).

## Where slice 3 does not help, or costs more

- renamed_header (+4), injected_header (+5), schema_option_relabelled (+7) and ttl_expired (+2) cost more review than slice 2, because memory is exact-match only and a changed header, relabelled option or expired entry drops back to full review plus slice 3's own findings. consent_values_appear (-3) and meaning_changed (-1) are about the same. Only unchanged weeks save a lot (-42).
- The global registry needs 80 fewer review items in total, but it let 21 must-hold rows through (slice 3: 0). That trade is the point of the design, and it is a trade.
- The relabel rule holds clean rows that write the relabelled option, not only the ambiguous ones.
- Slice 3 made one more wrong mapping than slice 2: "Rev (GBP)" was mapped to a number property through memory in a meaning_changed week, because slice 1's number fit counts any value containing a digit. Rows were still held by the number parser. "Est revenue GBP" was wrongly mapped by slice 1's substring rule in all three systems.

## Failure suite (19/19 pass)

429 Retry-After honoured; 5xx backoff; persistent 5xx blocks and cannot be approved; crash mid-pagination resumes; crash mid-apply resumes without double apply; agent identities refused; short, wrong or mis-acknowledged hash refused; edit after approval voids it; approval expiry; live schema change between approval and apply; memory store tamper disables memory; memory diff guards (agent approver, consent map, opt-out alias, non-option alias); memory diff edited after hashing; consent values re-raised; injection never reaches reviewed files or logs (the copied `input.csv` keeps the raw text, by design); model cannot loosen; coverage unavailable holds everything; rollback restores the sandbox; audit chain verifies with no emails in the trace.

## Commands

```bash
python run_evals.py --write          # dev about 13 s, held-out about 27 s on the box I used
python run_evals.py --split dev
python -m evals3.failure_suite3      # about 10 s
python -m unittest discover -s tests -t .   # 27 tests
```

## Limits

Synthetic data only; scripted oracle reviewer and approver; no live Claude test (scripted fake client only); fixture API shapes not verified against live APIs; coverage model simplified; in some held-out sequences the TTL week is dated after the following week; the demo's week 3 "slice 2 alone" number uses the unrelabelled vendor snapshot, so it is not a like-for-like comparison.
