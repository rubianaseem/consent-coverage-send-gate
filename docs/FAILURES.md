# Failure modes and the failure-injection suite

Run with `python -m evals.failure_suite4` (34 checks; all 34 pass). Each check injects one fault and asserts the safe outcome.

## Connector reads (send-time coverage)

| check | fault | expected safe outcome |
|---|---|---|
| connector_429_recovers_with_retry_after | 429 with Retry-After | waits as told, then reads |
| connector_retry_after_over_cap_fails | Retry-After longer than the cap | refuses (no long silent wait) |
| connector_5xx_exhaustion_fails_with_backoff | repeated 503 | exponential backoff, then refuses |
| connector_truncated_refused | page missing or cut short | refuses |
| connector_count_drop_vs_last_accepted_refused | count drops more than 10% vs the last accepted read | refuses |
| connector_future_timestamp_refused | record timestamp in the future | refuses |
| connector_stale_server_date_refused | server Date older than allowed | refuses (stale data) |
| connector_missing_optout_field_refused | `HasOptedOutOfEmail` missing | refuses (never read as false) |
| connector_drift_forever_refused_drift_once_recovers | data changes during paging | re-reads once, refuses if it keeps changing |
| connector_malformed_json_retried | broken JSON | retried |
| connector_crash_resumes_from_checkpoint | process dies mid-read | resumes from the checkpoint |
| connector_old_checkpoint_restarts | checkpoint past its TTL | restarts from page 1 |
| fixture_refuses_writes | POST to the mock | 405; nothing can be written |

## Plan, approval and execution

| check | expected safe outcome |
|---|---|
| coverage_unverified_holds_everyone | any failed read: every contact HOLD |
| plan_with_unverified_coverage_cannot_be_approved | approval refused |
| plan_refuses_non_empty_folder | no overwrite of earlier runs |
| stale_slice2_sync_blocks_campaign | slice 2's stale-sync blocker still stops the campaign |
| approval_refuses_agents_unknowns_bad_hashes_and_wrong_counts | agents, unknown names, short or wrong hashes and wrong counts refused |
| execute_without_approval_refused | nothing sent |
| edited_reviewed_file_voids_approval | plan or review edited after approval: refused |
| edited_source_file_voids_approval | ops4 code, config or vendored guard edited: refused |
| edited_bundle_voids_approval | bundle edited: refused |
| expired_approval_refused | past the 24 h TTL: refused |
| tampered_approval_log_refused | broken hash chain: refused |
| send_time_read_failure_sends_nothing | HELD_UNVERIFIED, 0 sent |
| execution_only_removes_and_refuses_additions | late joiners refused, newly unsafe removed |
| esp_retries_then_resumes_without_duplicates | ESP 5xx: retry, resume, no duplicates |
| crash_after_esp_accept_is_not_a_double_send | idempotency key stops the second send |
| tampered_execution_log_stops_resume | resume refused |

## Registry and model

| check | expected safe outcome |
|---|---|
| model_can_never_loosen_alone | a model's allow is dropped unless the deterministic proposer agrees |
| consent_and_hidden_instructions_never_reach_the_model | consent values and instruction-shaped values are not in the prompt |
| edited_proposer_after_review_voids_apply | registry apply refused |
| edited_registry_diff_voids_apply | registry apply refused |
| vendored_slices_unchanged | all 311 vendored files match their pins |

## Known failure modes not covered

- A sync that is "syncing" but broken for one property mapping. Only the opt-out flag is checked.
- Contacts that match on a different email in each system. Matching is on normalised email only (case and spaces).
- Unsubscribes that arrive at the ESP after the send-time re-read and before the ESP sends. Narrow, but real.
- Real API quotas. Rate limits are only exercised against the mock.
