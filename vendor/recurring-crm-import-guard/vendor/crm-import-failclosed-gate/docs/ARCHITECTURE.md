# Architecture

```
 export CSV (HubSpot / Salesforce / event platform)          change request JSON
        |                                                          |
  decode: BOM, cp1252 flag, quarantine instruction-shaped text     |
        |                                                          v
  cig.vocab.map_headers_v2 --- slice 1 synonyms (ccp.mapping)   cig.lifecycle.evaluate
   sourced vocabulary, accepted only if values fit               empty from-stage expanded against records,
   consent mapped only from header words, never values           new stage must declare funnel placement
   duplicates and swaps held                                            |
        |   optional: cig.proposals.propose_headers (Claude)            |
        |   validated, written to proposals.json, never read back       |
        v                                                               |
  cig.dropped: profile each unmapped column  -> findings                |
  cig.registry.resolve: option / label / sourced key, else HOLD + queue |
  cig.pii: obfuscated PII, slice 1 PII and injection checks             |
  blank semantics per field; opt-out lift and consent upgrade held      |
        v                                                               v
  slice 1 (ccp, vendored): ops, dry run with checkpoints, risk tier, rollback bundle
        |
  review_packet.md + registry_queue.csv + review_queue.csv + proposals.json
        |
  review_bundle.json = SHA-256 of 12 run files + 20 source/config files + registry overlay + slice 1 bundle
        |
  named human approves: full hash, --ack-items, tier ceiling, 24h TTL   -> approvals.jsonl (hash chain)
        |
  apply-sandbox (verify approval, snapshot not stale, idempotent op ids, resume)  -> sandbox JSON only
  rollback (restores the pre-apply sandbox)

  registry growth: registry_queue.csv -> registry-diff (human picks) -> registry-approve -> registry-apply -> overlay file
```

## Why AI is used only where it is

Deterministic code does everything that has a right answer: normalising, resolving a value against options, scanning for PII, expanding a lifecycle rule, hashing, approving. Claude is optional and used for two proposals with no single right answer: which property an unrecognised header probably means, and which option an unrecognised picklist value probably means. Both go through deterministic validators (target exists, header and value shape fit, not a consent property, not instruction-shaped), land in `proposals.json`, and no code reads that file back. Without a key, `difflib` gives a hint only.

## Data contracts

- **Registry key** (`cig.registry.norm_cell`): trim, collapse spaces, casefold. Invisible, control and look-alike characters make a cell `invalid_chars`, which holds.
- **Resolution status**: `ok` (with `how` and `source`), `blank`, `unknown`, `ambiguous`, `invalid_chars`. Only `ok` can reach an op.
- **picklist_registry.json**: `props.<property>[] = {key, option, source}`; `consent_properties` may never have keys.
- **header_vocab.json**: `entries[] = {key, prop|null, source, style}`; `source` is `dev_pool` or `doc:<id>` listed in `docs/SOURCES.md`.
- **blank_semantics.json**: per property, what a blank cell means (`no_change` by default; the opt-out flag means not opted out and never lifts).
- **mapping.json**: per header the decision, the slice 1 and slice 2 targets, evidence and `style`; quarantined headers appear as a hash prefix.
- **gate_report.json**: `header_changes`, `dropped[] = {code, column, detail}`, `queue_items`, `caught_only_by_slice2`.
- **registry_queue.csv**: `id, property, key, count, eligible, hint`; consent and instruction-shaped values are `eligible=False`.
- **review_bundle.json**: `run_files` and `source_files` hashes, `registry_overlay_sha256`, `slice1_bundle_sha256`, tier, review item count.
- **registry diff**: `entries[] = {id, property, key, option, source}`, `base_registry_sha256`, `created_by`; approval is bound to the diff file hash and TTL.
- **Audit records**: `trace.jsonl` and `approvals.jsonl` lines hold `prev`, `hash`, an event and pseudonymised ids (SHA-256 prefix of the address).
