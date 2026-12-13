# Failure recovery

Each row is a scenario in `evals/failure_suite.py` (24 of 24 pass).

| Failure | What the code does | What you do |
|---|---|---|
| cp1252 or BOM file | BOM stripped, cp1252 flagged, rows held where text is damaged | Re-export as UTF-8 |
| Two columns swapped | Header and value evidence disagree, mapping held, neither column written | Fix the header at source |
| Portal picklist changed after planning | Apply refuses with STALE_SNAPSHOT | Re-export the snapshot, re-plan, re-approve |
| Option renamed in portal | The old value is held, not matched to the new label | Review the queue |
| Backward stage in import, empty from-stage rule | Import regression held; empty from-stage rule rated high | Narrow the rule, or confirm the regression deliberately |
| Crash during apply | Resume continues; every op applied once | Re-run `apply-sandbox` with the same approval |
| Re-plan of the same file | Same run id and diff; the old approval is void because the checkpoint changed the bundle | Approve the new hash |
| Snapshot older than the limit | Plan blocked, approval refused | Re-export |
| Instruction text in cell or header | Quarantined; text appears in no output file | Clean the source |
| Wrong approver, short hash, wrong ack count, no approval | Refused | Use the named approver, full hash, printed count |
| Reviewed file or validator edited after approval | Approval void | Re-plan, re-approve |
| Approval older than 24h | Refused | Review and approve again |
| Audit line edited | `verify-audit` reports the line | Treat the run as untrusted |
| Consent word like 'yes' | Held; the registry refuses to load a consent key | A human fixes it in the CRM |
| Zero-width or full-width look-alike values | Held | Fix at source |
| Blank opt-out cell | No op, existing opt-out unchanged | None |
| Opt-out lift or consent upgrade on an existing record | Held | Confirm with the contact record |
| Dropped consent column | Tier raised to high | Map it, or confirm the drop |
| Obfuscated PII in notes | Row held; benign look-alike imported | Redact at source |
| Model returns 429, garbage, or an approve-it plan text | Retry with backoff, then template text | None |
| Model proposes consent mapping or misfit | Rejected; mapping unchanged | None |
| Registry diff with consent, unknown option, unapproved, agent, changed or expired | Refused | Fix the diff |
| Vendored slice 1 edited | Tests fail on hash mismatch | Restore `ccp/` |

Unrelated to code: if a real import goes wrong in a CRM, this repo cannot undo it. Rollback only restores the sandbox file.
