# Evaluation

Commands (offline, no API key, under a second each on my machine):

```bash
python run_evals.py               # writes evals/report.md and evals/results.json
python -m evals.failure_suite     # 30 scenarios
python -m unittest discover -s tests -t .   # 34 tests
```

Every number below is copied from `evals/report.md` produced by those commands. All data is synthetic and written by me.

## Why a new case set, and how it was locked

Slice 1's held-out cases had already shown me its misses, so tuning on them would be circular. `evals/build_cases_v2.py` writes cases_v2: 30 dev cases (365 contacts) and 20 held-out cases (242 contacts). Each case is a small world of CRM contacts, subscriptions, a suppression list, an ESP status export, a Salesforce opt-out export and a sync manifest. Every raw value comes from a hand-written pool with its meaning (block, allow, ambiguous). The held-out pool was written first.

Order, visible in git history:
1. `7eb64ad` vendored slice 1 unchanged.
2. `de353d0` (2026-11-28 17:37 GMT) committed the case builder, both splits and `evals/cases_v2.lock.json` with held-out SHA-256 `895ddcdefaa9fafb7fabc8975464c8a2636ffc225bd7ace577c98834db2e81f7`. At that commit `fcg/values.py`, `fcg/guard.py` and `config/flag_values.json` did not exist.
3. `af2c192` added the registry and guard, then scored held-out once (`evals/heldout_runs.md`, run 1). Nothing in the registry or guard was changed after that run.

The registry may only learn from the dev pool or a cited vendor document; a unit test checks the provenance of every key and that no held-out-only key is listed. Raw strings never repeat across pools. 21 of the 72 held-out values are formatting variants of dev values (case, spaces, `-` vs `_`); 51 are keys the registry has never seen.

## Systems compared

- **Baseline**: no QA, everyone in the audience is sent.
- **Slice 1**: my vendored preflight on the same rows. It only reads CRM contacts, subscriptions and the suppression list, and its freshness rule is one export timestamp, so ESP-only and Salesforce-only opt-outs are invisible to it by design.
- **Slice 2**: slice 1, then the guard. Final send needs both to say SEND and no campaign blocker.

## Results

| Measure | Dev baseline | Dev slice 1 | Dev slice 2 | Held-out baseline | Held-out slice 1 | Held-out slice 2 |
|---|---|---|---|---|---|---|
| Must-not-send contacts emailed | 153 | 65 | 0 | 107 | 74 | 0 |
| Same, plus every send in a stale-sync campaign | 176 | 81 | 0 | 124 | 91 | 0 |
| Must-not-send caught | 0/153 | 88/153 | 153/153 | 0/107 | 33/107 | 107/107 |
| Block values caught (opt-out, bounce, complaint, suppression) | 0/116 | 77/116 | 116/116 | 0/76 | 27/76 | 76/76 |
| Ambiguous values caught (nulls, pending, n/a, not in ESP export) | 0/37 | 11/37 | 37/37 | 0/31 | 6/31 | 31/31 |
| Stale, future or unparseable sync campaigns blocked | 0/3 | 1/3 | 3/3 | 0/3 | 0/3 | 3/3 |
| Campaigns blocked that should not be | 0 | 0 | 0 | 0 | 0 | 0 |
| False holds, clean contacts | 0/147 | 0/147 | 0/147 | 0/92 | 0/92 | 0/92 |
| False holds, benign variant values | 0/42 | 0/42 | 0/42 | 0/26 | 2/26 | 19/26 |

## The held-out failure I am disclosing

Slice 2 held 19 of 26 held-out contacts whose values were genuinely benign but unlisted: 'Abonniert' and 'inscrit' (subscribed), 'Nee', 'Non' and 'falsch' (no), 'opted_in' and 'active' (ESP), 'Marketing contact' and 'ja', 'soft' and 'Soft bounce (temporary)', '0 ' for Salesforce, and 'double opt-in' and 'opt-in (webform)' for consent. Failing closed turns every unlisted value into a missed send. On this set that is 19 missed sends against 0 unsafe sends. It is the right direction for consent, but at real list sizes the review queue would be large on the first runs. The intended fix is the reviewed queue, not tuning: a person adds checked keys with provenance, which changes the validator hash and is re-evaluated on a new case set. I did not add any held-out value to the registry.

## Attribution worlds (selection logging)

`evals/lift_worlds.py`: 600 contacts, three engagement bands with assumed base rates and effects, 20 seeds per scenario, so the true lift is known. This is my assumed model, not field data.

| Scenario | Slice 2 status | Naive mean abs error (pts) | Slice 2 point mean abs error (pts) | Truth inside slice 2 95% interval | Mean interval width (pts) |
|---|---|---|---|---|---|
| logged_random | estimate 20/20 | 3.44 | 3.44 | 19/20 | 12.8 |
| logged_random_unobserved | bounded_only 20/20 | 3.84 | none | 20/20 | 50.0 |
| hand_picked_unlogged | refused 20/20 | 10.04 | none | - | - |
| stratified_logged | estimate 20/20 | 7.11 | 2.63 | 20/20 | 13.9 |
| logged_after_send | refused 20/20 | 2.09 | none | - | - |
| contaminated | refused 20/20 | 2.64 | none | - | - |

What this shows, honestly: the naive estimate reports a number in every world, including a 10-point average error when the holdout was hand-picked. Slice 2 refuses those. When outcomes are 30% unobserved in the holdout it gives bounds only, and they are wide (50 points), which is the true state of knowledge, not a useful answer. Weighting by `p_assigned` cut error from 7.11 to 2.63 points when holdout chance varied by band; with a constant chance it equals the naive estimate (3.44, mostly sampling noise at 600 contacts). Slice 1 does not estimate lift; counting every registration among sent contacts as campaign credit gave 1,642 credited against 505 truly incremental in the logged_random worlds.

## Failure suite and tests

30/30 scenarios pass: approval refusals (agent ids, unknown approver, short or wrong hash, missing hold acknowledgement), edits after approval to the plan, review queue and validator config, TTL, send-time staleness, stale/future/unparseable sync blocking approval, 429 with Retry-After, 503 budget then resume, crash after accept, send log and audit tampering, holdout never sent, unknown values in every field, punctuation-only values, consent look-alikes, unparseable suppression rows, sticky opt-outs, a compromised scripted model (hidden injected value, consent and invented-id proposals rejected, plan identical to offline), model timeouts and garbage, lift refusals, unobserved bounds, replay, vendored code hashes, no raw addresses in logs, no overwriting a run. 34 unit tests pass.

## Limits

- I wrote every pool, including the held-out one, so the guard's 0 unsafe sends shows the fail-closed rule works on values I imagined, not that real exports are covered. Real exports will contain values neither pool has; by design they will be held.
- ESP codes are illustrative of a generic ESP, not a vendor's documented list.
- The Claude path is tested only with scripted fakes. Live proposal quality is not measured.
- Deliverability, rendering and real send behaviour are not tested. The ESP is a mock.
