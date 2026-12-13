# Architecture

Slice 3 wraps slice 2 (fail-closed import gate), which wraps slice 1 (change-control plane). Nothing in `vendor/` is modified; slice 3 feeds slice 2 a snapshot, vocabulary entries and a registry overlay, then adds its own findings on top.

```
 weekly export CSV
        |
        v
 [1] connectors (GET only, local fixture today) ---- connector_evidence.json
     HubSpot properties, list memberships, contacts
     Salesforce Contact describe, SOQL
     verdict per source from the SOURCE's clock; refusal -> whole run blocked
        |
        v
 [2] schema diff vs last approved snapshot ---------- schema_diff.json
        |
        v
 [3] mapping memory (exact header fingerprint) ------ memory_reuse.json, memory_overlay.json
     TTL, per-property binding, re-profile ignored columns, deny entries
     near match -> proposals only (offline, or optional Claude) -> proposals3.json
        |
        v
 [4] slice 2 gate (vendored, unchanged) -------------- slice2/<run>/
        |
        v
 [5] sync coverage (opt-out reachability) ----------- coverage.json
        |
        v
 [6] findings, holds, review packet ----------------- findings3.json, diff3.json,
                                                       review_queue3.csv, review_packet3.md,
                                                       review_bundle3.json (hashed)
        |
        v
 [7] named human approves (full SHA-256, item count, 24h)  approval3.json
        |
        v
 [8] apply to sandbox JSON (re-reads live schema first; idempotent, resumable, rollback)
        |
        v
     trace3.jsonl (hash chain, emails masked)
```

Memory is grown separately: a person fills `memory_candidates.csv` from a run, `agent.py memory-diff` validates it into `memory_diff.json`, and `agent.py memory-approve` appends one entry to the hash-chained `mapping_memory.jsonl`.

## Data contracts

### Connector evidence (one object per source)

| Field | Meaning |
|---|---|
| `verdict` | OK, OK_SCHEMA_CHANGED, OK_NOT_MODIFIED, OK_RESUMED, or a refusal: FETCH_FAILED, QUARANTINED_METADATA, FUTURE_TIMESTAMP, STALE_SERVER_DATE, SYNC_FIELD_MISSING, SNAPSHOT_DRIFT, TRUNCATED_SUSPECT, STALE_REGRESSION |
| `server_time` | HTTP Date from the source, not the local clock |
| `watermark` | newest source timestamp seen (updatedAt, Last-Modified, membershipTimestamp, SystemModstamp) |
| `records`, `requests`, `passes`, `resumed`, `sleeps` | what was read and how (retries, Retry-After waits, resume from checkpoint) |
| `diff` | schema changes accepted into state |

### Memory entry (`mapping_memory.jsonl`, one line per approved diff)

`{"entry": {...}, "prev": <sha256 of previous line>, "sha256": <sha256 of this entry>}` where the entry holds `id`, `fingerprint` (SHA-256 of the sorted normalised header set), `headers` (normalised header to property or null, with the profile code seen at review), `values` (key to option, per property), `deny` (property, raw value), `binding` (property to SHA-256 of its definition at review), `approver_id`, `confirmed_by`, `confirmed_at`, `expires_at` (90 days), `diff_sha256`, `input_sha256`, `snapshot_server_time`, `source_label`. Consent and opt-out properties are refused at diff time.

### Memory decisions CSV (`memory_candidates.csv`, filled by a person)

`kind,subject,key,decision,target,suggested,note`. Header rows take `map` (with `target`), `ignore` or `skip`; value rows take `alias` (with `target` option), `deny` or `skip`. `decision` is always blank when written; only a person fills it. Each line is validated against the run evidence and rejected lines are listed with a reason.

### Findings (`findings3.json`)

`{"code", "severity", "row", "property", "detail"}`. Slice 3 codes: MEMORY_DENY_TOKEN, MEMORY_SCHEMA_CHANGED, MEMORY_PROFILE_ESCALATED, MEMORY_EXPIRED, MEMORY_STORE_INVALID, MEMORY_NEAR_MATCH, OPTION_CHANGED_SINCE_LAST_APPROVED, COVERAGE_OPTOUT_NOT_SYNCED, COVERAGE_HS_OPTOUT_NOT_IN_SF, COVERAGE_SYNC_PENDING, COVERAGE_UNVERIFIED, plus every slice 2 and slice 1 code.

### Review queue (`review_queue3.csv`)

`change_id,row,record,property,code,severity,detail,layer`, where `layer` is slice2 or slice3. Its row count is the number the approver must acknowledge.

### Review bundle and approval

`review_bundle3.json` lists the SHA-256 of every reviewed run file (including slice 2's own bundle), every config and `rig/` source file and `vendor/VENDOR.sha256`, plus the memory store head, review item count, risk tier and source server time. Its own SHA-256 is what the approver types. `approval3.json` records `approver`, `name`, `bundle_sha256`, `approved_at`, `expires_at` (24 hours) and `run_id`. Apply recomputes every hash and re-reads the live schema before writing.
