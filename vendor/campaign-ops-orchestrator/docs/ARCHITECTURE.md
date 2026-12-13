# Architecture

```
 sample CSVs ──► mock servers (127.0.0.1, GET only)
                 hubspot  salesforce  esp
                       │  paginate, 429 Retry-After, 5xx backoff, checkpoint/resume
                       ▼
              ops3/connectors.py  ── accept snapshot only if: no future record, no drift, not truncated,
                       │              ESP lag ok, watermark not older than last accepted
                       │  OK            └─ not OK: no export, no manifest entry
                       ▼
        synced exports + sync_manifest (source's own server time)
                       │
                       ▼
   vendor/ slice 2 ──► slice 1 plan ──► fail-closed guard ──► SEND / HOLD / SUPPRESS      (unchanged)
                                              │ HOLD: unknown values
                                              ▼
              ops3/registry_growth.py
     queue + evidence (what ESP / Salesforce say) ─► offline proposer (+ optional model: tighten only)
                       ▼ validator (exact key, corroboration, risk tokens, caps, consent refused)
              registry_diff.json + registry_evidence.json + review packet ─► bundle SHA-256
                       ▼ named human approves hash + loosening count (24 h TTL)
              apply ─► NEW registry file ─► slice 2 re-run (config copy; vendor/ and config/ untouched)

   ops3/holdout_program.py + programme.py
     persistent global holdout ─► plan filter ─► per-campaign logged assignment ─► hash-chained ledger
     external send logs ─► contamination + global-holdout violation detection ─► IPW lift + bounds / refusal
```

Deterministic controls: snapshot acceptance rules, validator, approval, holdout filtering, lift refusal. AI is optional and sits only in "propose", never in a decision path.

Audit trail: `registry_approvals.jsonl` and `holdout_ledger.jsonl` are hash-chained (`cpo/audit.py`); `sync_evidence.json` records every snapshot verdict; slice 2 keeps its own `audit.jsonl`.
Review queue: `registry_review.md`, `registry_evidence.json` (including every refused proposal) and slice 2's `review_packet.md`.

## What slice 3 changes against slice 2

| area | slice 2 | slice 3 |
|---|---|---|
| freshness | manifest the export job writes about itself | source's own Date header and record timestamps; failed snapshot removes the manifest entry |
| unknown values | held forever, human edits a JSON file | reviewed diff bound to a hash; exact keys only |
| model | proposals never applied | proposals validated; model can tighten, never loosen alone |
| holdout | per campaign | persistent global holdout, cross-campaign contamination, external send logs |
