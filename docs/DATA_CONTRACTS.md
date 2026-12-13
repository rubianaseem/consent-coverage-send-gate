# Data contracts

All sample files are synthetic. The first line of every CSV is a `# SYNTHETIC DATA` comment.

## Inputs

| file | columns | notes |
|---|---|---|
| `sample_contacts.csv` | contact_id, hs_id, email, firstname, lastname, lifecycle_stage, marketing_contact, consent_basis, global_unsubscribe, hard_bounced, updated_at, joined_after_approval | HubSpot side of the campaign audience. Values are deliberately messy (ticks, mixed case). |
| `sample_subscriptions.csv` | contact_id, subscription_type, status, updated_at | subscription-type status per contact |
| `sample_suppression.csv` | email, reason, added_at | your suppression list |
| `sample_esp_status.csv` | email, status, updated_at | ESP member status (Mailchimp/Klaviyo shapes) |
| `sample_salesforce_contacts.csv` | Id, Email, HasOptedOutOfEmail, SystemModstamp | served by the mock as `sf_contact` |
| `sample_salesforce_leads.csv` | Id, Email, HasOptedOutOfEmail, IsConverted, SystemModstamp | served as `sf_lead` (new in slice 4) |
| `sample_inclusion_members.csv` | recordId, membershipTimestamp | HubSpot Salesforce inclusion list members (`hs_memberships`) |
| `sample_send_time_changes.csv` | object, Id, HasOptedOutOfEmail, SystemModstamp | changes applied to the mock between T0 (plan) and T1 (send) |
| `sample_truth.csv` | contact_id, truth, why | labels for the demo only (sendable / must_not_send / not_approved) |
| `data/consent_value_sample_v1.csv` | id, split, source_system, field, raw_value_escaped, truth, release_expected, corroboration_esp, corroboration_sf, note | 80 labelled values exported from the locked eval set, ASCII-escaped |

## Coverage read result (per source, `coverage_evidence.json`)

`source, verdict (OK or a refusal reason), detail, records, requests, passes, resumed, server_time, watermark, sleeps, diff`. Any verdict other than OK makes the coverage inputs `None`. Vendored `rig.coverage.check` then returns `COVERAGE_UNVERIFIED` for every row, and the release is HELD.

## Coverage codes and actions (`config/coverage_policy.json`)

| code | meaning | action |
|---|---|---|
| COVERAGE_OPTOUT_NOT_SYNCED | Salesforce Contact or Lead opted out, contact is not syncing, so HubSpot will never hear | SUPPRESS |
| COVERAGE_SYNC_PENDING | Salesforce opted out, contact is syncing, but HubSpot does not show it yet | SUPPRESS (it was information only at import time) |
| COVERAGE_HS_OPTOUT_NOT_IN_SF | HubSpot opted out, Salesforce not | no change (slice 2 already suppresses); written to the gap report |
| COVERAGE_UNVERIFIED | a required read failed | HOLD everyone |

The final action is the stricter of slice 2's action and the coverage action (SUPPRESS beats HOLD beats SEND).

## Release plan (`release/release_plan.json`, `plan_version` ops4.release.v1)

Top level: `as_of, campaign_id, subscription_type, counts, coverage_verified, coverage_reason, campaign_blockers, registry_version, registry_sha256, registry_label, slice2_send_moved_by_coverage, recipients[]`.
Each recipient: `contact_id, address (salted pseudonym), slice2_action, slice2_codes, coverage_action, coverage_codes, final_action, syncing`.
Real addresses are only in `recipients_private.csv`.

## Bundle and approval

`release_bundle.json`: `bundle_version, send_count, run_files {name: sha256}, source_files {path: sha256}`. The source files include ops4 code, config and the vendored `rig/coverage.py`, `fcg/guard.py` and `fcg/values.py`. The approval hashes this bundle.
`approvals.jsonl` (hash chained): `event, approver, approver_name, bundle_sha256, send_count, expires_at, ts, seq, prev_hash, hash`.

## Execution and audit

`execution_log.jsonl` (hash chained): one row per ESP attempt with `contact_id, address, key (idempotency), message_id`.
`audit.jsonl` (hash chained): `planned, execution_held, additions_refused, executed`, with counts and reasons.
`sync_gap_report.csv`: `contact_id, code, severity, detail, fix`.

## Eval set (`evals/cases_v2/`, locked by `evals/cases_v2.lock.json`)

Three families: `values` (raw value, field, source system, truth, release_expected, corroboration), `coverage` (campaign worlds with per-contact state at T0, changes before T1 and truth), `faults` (fault per read and the expected verdict). Dev has 46 cases, held-out 76.
