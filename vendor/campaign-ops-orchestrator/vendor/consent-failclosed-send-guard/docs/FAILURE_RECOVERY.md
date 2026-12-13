# Failure recovery

What happens when something goes wrong, and what to do. Each row is exercised by a scenario in `evals/failure_suite.py`.

| Failure | What the code does | What you do |
|---|---|---|
| Source sync stale, future-dated, unparseable or missing at plan time (F11) | Campaign blocker; the bundle cannot be approved | Re-export from the source, update the sync manifest from the export itself, re-plan |
| Source goes stale between approval and send (F10) | Sender refuses before the first row | Re-export, re-plan, re-approve. An approval never makes data fresh |
| Unparseable suppression row (F21) | Campaign blocker, because it could be anyone | Fix the row at source |
| Unknown value in any guarded field (F18, F19, F20) | Contact held, value queued in `unknown_values.csv` | Check the value; fix the record or add a registry key with provenance, then re-run evals and re-plan |
| Reviewed file or validator edited after approval (F06, F07, F08) | Approval void at send | Re-plan and approve the new bundle |
| Approval older than 24 hours (F09) | Refused | Review and approve again |
| ESP 429 (F12) | Waits for Retry-After, retries | Nothing |
| ESP 5xx beyond the attempt budget (F13) | Stops, logs `send_stopped` | Run `send` again later; logged rows are skipped |
| Crash after the ESP accepted a row (F14) | On resume the ESP returns duplicate for that key; no second send | Run `send` again |
| Send log or audit trail tampered (F15, F16) | `verify` fails; sender refuses to continue | Investigate before any resend; do not repair the chain by hand |
| Model timeout, 429 or garbage (F24) | Retries, then offline fallback; plan unchanged | Nothing; proposals are optional |
| Compromised model output (F23) | Consent, unknown-id, mismatched and instruction-shaped proposals rejected; nothing applied | Read the rejected list in `alias_proposals.json` |
| Selection not logged, logged after send, non-random method, or holdout contaminated (F25) | Lift refused, descriptive counts only | Fix the assignment process for the next campaign; do not back-fill selection fields |
| Many unobserved outcomes (F26) | Bounds only, no point estimate | Improve identity matching for outcomes; report the bounds |
| Need to prove a run is reproducible (F27) | `agent.py replay` re-runs into a new folder and compares hashes | Keep the input exports with the run |

Every run folder is write-once (F30). Old runs are kept as the record; nothing in this repo deletes them.
