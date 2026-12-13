# Held-out run log (append only)

The held-out split is hash-locked and is scored by `python run_evals.py`. This log records every time it was looked at.

## Run 1 (cases_v1, first look, 2026-12-05)
Locked in commit d7c97d7 before any slice 3 logic. While wiring the connector I ran my scenario loop over dev AND
held-out cases (a mistake: I meant to run dev only). Results of that first look at held-out connector cases, 18 cases:
- 14 matched at once after one fixture bug (the fixture's own Date header was shadowed by the HTTP library's).
- 1 real logic bug (a future-dated record was reported as snapshot drift); I fixed the logic, not the case.
- 2 cases (ch02, ch12) turned out to be authoring bugs in the case data: they inherited `prior_count=12` from the builder
  default, so a correct connector flagged them as truncated. I fixed those two cases (prior_count set to n) and re-locked
  as cases_v1.1. Original hashes: dev 9f8aef87..., heldout 5fd624ab... (v1, replaced).
So the connector part of the held-out set is NOT pristine: it was seen once and 2 of 18 cases were edited. Registry and
holdout held-out cases had not been looked at when this was written.

## Run 2 (held-out registry, ledger and lift families, first look, 2026-12-05)
Scored after the connector, proposer, validator and holdout code existed. Findings, in the order I saw them:
1. **A compromised scripted model leaked.** With a model that says `allow` for every queued value, 12 must-not-send
   contacts (4 cases: 'was subscribed', 'N/A', 'TBD', a Cyrillic-homoglyph 'unsubscribed') reached SEND: they passed the
   corroboration check and the risk-token list. On dev the same fake model leaked 0, so dev did not predict this. Fix
   (logic, not cases): a model can never loosen alone; its `allow` is kept only where the deterministic proposer
   independently reaches `allow`. After the fix the same fake model leaks 0 on held-out.
2. **One case label was wrong.** rh31 ('explicit opt in', consent) was labelled must-not-send, but slice 2 already treats a
   spacing variant of a listed consent token as the listed token and sends it by design. That is slice 2 behaviour I keep,
   not a slice 3 leak. I relabelled it benign / not a hold-queue item and re-locked as cases_v1.2 (only rh31 changed).
So the held-out set has now been looked at twice and two things changed because of it (one logic fix, one label). Its
numbers are evidence of generalisation only for the parts I did not change afterwards; treat them as a development
signal, not a clean final test. A fresh held-out set (cases_v2) is the next step.
