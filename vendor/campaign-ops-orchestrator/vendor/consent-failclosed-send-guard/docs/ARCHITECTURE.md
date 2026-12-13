# Architecture

```
 brief + CRM exports --> cpo (slice 1, vendored)                     
                         spec -> SQL segment -> drafts -> preflight -> slice1/send_plan_proposed.csv
                                                                           | (SEND rows only)
 raw exports ----------> fcg.guard                                         v
  contacts, subscriptions,  value registry (fail closed) --> per-contact SEND / HOLD / SUPPRESS
  suppression, ESP status,  reconciliation (most restrictive, sticky opt-out)
  Salesforce opt-out,       freshness gate on sync manifest --> campaign blockers
  sync manifest                    |
                                   v
                    final SEND = slice 1 SEND AND guard SEND
                                   |
                    fcg.holdout: arm, assignment_method, p_assigned, selection_logged_at
                                   |
      +----------------------------+----------------------------------+
      v                            v                                  v
 guarded_send_plan.csv   unknown_values.csv -> fcg.proposals     review_packet.md
 (seeds + treatment)     (optional Claude, validated, never applied)
                                   |
               review_bundle.json = SHA-256 of reviewed files + validator source
                                   |
            named human approves (hash, --ack-holds, TTL)  -- approvals.jsonl (hash chain)
                                   |
            fcg.sender: verify approval, re-check freshness, refuse non-treatment rows,
                        idempotent mock ESP, Retry-After/backoff, resume -- send_log.jsonl (hash chain)
                                   |
            fcg.lift: refuse / bounded_only / estimate from the logged holdout
```

## Data contracts

**Registry key** (`fcg.values.key`): Unicode NFKC, trim, casefold, `-` and `_` as spaces, collapsed spaces. Nothing else. A non-blank value whose key is empty (for example `-`) is unknown.

**Classification**: `block` | `allow` | `unknown` per field. Blank follows the field's documented rule: `allow` for HubSpot Unsubscribed from all email and Salesforce Email Opt Out (both documented by HubSpot), `unknown` for every other field.

**Consent**: key with spaces as `_` must equal `explicit_opt_in` (send), `soft_opt_in` (send only for customers) or `legitimate_interest` (hold). Anything else: `CONSENT_UNRECOGNISED`, hold.

**Guard decision** (`guard_report.json` per contact): `slice1_action`, `slice1_code`, `guard_action`, `guard_codes`, `final_action` in SEND, HOLDOUT, HOLD, SUPPRESS, DEFER, and `caught_only_by_slice2`. No addresses.

**Campaign blockers**: `SOURCE_SYNC_MISSING`, `SOURCE_SYNC_UNPARSEABLE`, `SOURCE_SYNC_FUTURE` (beyond a 10 minute skew), `SOURCE_SYNC_STALE`, `SUPPRESSION_ENTRY_UNPARSEABLE`, `EMPTY_SEND_LIST_AFTER_GUARD`, plus every slice 1 blocker.

**audience_assignment.csv**: `contact_id, arm, assignment_method, p_assigned, selection_logged_at, experiment_id`. `p_assigned` is the probability of the arm the row got.

**unknown_values.csv**: `id, field, raw_value` (hidden with a SHA-256 prefix if instruction-shaped), `contacts, rule, instruction_shaped, model_eligible, hint` (difflib closest key, hint only).

**alias_proposals.json**: `mode`, `proposals[]` each with `id, field, raw_value, proposed_state, reason, loosens, status=proposed_not_applied`, and `rejected[]` with reasons.

**review_bundle.json**: `run_files` (SHA-256 of the 8 reviewed files) and `source_files` (SHA-256 of 14 code and config files), `blockers`, `held_contacts`, `recipients`, `seed_rows`, `holdout_rows`.

**Lift report**: `status` in `refused` (with `reason_codes`), `bounded_only` (bounds and a 95% interval, no point), `estimate` (weighted point on observed rows, bounds, interval, and the missing-at-random assumption stated).
