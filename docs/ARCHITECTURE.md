# Architecture and operator workflow

## Diagram

```
 sample CSVs / exports                     mock Salesforce + HubSpot servers (local, read-only)
        |                                          |  sf_contact  sf_lead  hs_memberships  hs_contacts
        v                                          v
 [1] value screen (screen4) --held--> [2] proposer (offline4 | optional Claude)      [3] connectors4.read x4
        |                                  | model may only tighten alone                retries, 429/Retry-After,
        |                                  v                                            freshness, counts, resume
        |                        registry_review.md + diff hash                                |
        |                                  | named human approves (hash, ack count)            v
        v                                  v                                   coverage_gate (vendored rig/coverage.py)
 [4] slice 2 guard (fcg.guard, vendored) with approved registry ------------------>  SEND / SUPPRESS / HOLD per contact
                                                                                            |
                                     [5] release.plan  ->  release_review.md, sync_gap_report.csv, bundle hash
                                                                                            |
                                     [6] named human approves (bundle SHA-256, recipient count, 24 h TTL)
                                                                                            |
                                     [7] release.execute at T1: verify approval, re-read all four sources,
                                         remove newly unsafe rows, refuse additions, MockESP with idem keys
                                                                                            |
                                                         audit.jsonl (hash chained), execution_log.jsonl
```

## Planning versus execution

Planning (steps 1 to 5) reads data and writes files in a new run folder. It never sends. Execution (step 7) is the only step that touches the ESP. It works from the approved plan and can only shrink it. If a send-time read fails, execution sends nothing and logs `HELD_UNVERIFIED`. Re-planning would let new contacts in, which is what the `replan_at_send` lane measures. It sent all late joiners in both splits.

## Where AI is used, and where it is not

| step | how it decides | why |
|---|---|---|
| value screen | regex and exact rules | instruction-shaped values must never reach a model |
| proposals for held values | deterministic proposer; Claude only if a key is set | wording varies, so a model can suggest; the rules decide |
| coverage verdicts | deterministic code (vendored `rig/coverage.py`) | sync state is a fact, not a judgement |
| approval | a named human, in code | accountability |
| execution | deterministic, remove-only | no judgement at send time |

## Operator workflow

1. Run `python agent.py registry-review`. Read `registry_review/registry_review.md`. Each proposal shows the value, the column, the rule that produced it and its source.
2. Approve the registry diff with the printed hash and `--ack-loosening` equal to the number of loosening entries, or reject it by doing nothing.
3. Run `python agent.py plan`. Read `release/release_review.md` (one row per contact with codes) and `release/sync_gap_report.csv` (what to fix in HubSpot or Salesforce).
4. Fix sync gaps in the source systems if you want those people included next time. This repo never writes the fix for you.
5. Approve the plan with the hash and `--ack-send-count`.
6. Run `python agent.py execute` close to send time. If it says `HELD_UNVERIFIED`, look at `execution_log.jsonl`, fix the read, and run execute again. It resumes without double sends.

## Permission boundaries

- Read-only scopes for Salesforce and HubSpot. The mock servers answer 405 to any write method (failure check `fixture_refuses_writes`).
- The ESP adapter is a mock with idempotency keys. A real adapter would be the only component holding a send credential.
- The model client gets screened values and column names only: no emails, no names, no IDs.
- Recipient emails live only in `recipients_private.csv` inside the run folder. Plans and logs carry salted pseudonyms (`OPS4_PII_SALT`).

## Trade-offs

- Holding the whole release on one failed read is blunt. It costs a delayed send, but a partial read could look clean when it is not.
- Treating sync-pending as SUPPRESS drops people whose opt-out is about to arrive anyway. At import time (F2) that was information only. At send time there is no later chance to catch it.
- Exact-key proposals mean every new spelling waits for a human once. That is slower than fuzzy matching, but a fuzzy match can turn "unsubscribed" into "subscribed".
