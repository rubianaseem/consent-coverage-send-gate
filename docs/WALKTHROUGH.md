# Walkthrough of the demo

Run `python run_demo.py --out outputs/demo`. Every line below is real output from that command on the synthetic sample.

**1. Vendored code is checked.** `vendored files differing from their SHA-256 pins: 0 of 311`. Slices 1 to 3 and F2's coverage check are used unchanged.

**2. What slice 3 would have done.** `slice 3 as shipped would send to 7: D01, D02, D03, D04, D12, D13, D15`, and 5 of them are must_not_send by `sample_truth.csv`. D02 opted out as a Salesforce Lead outside the inclusion segment. D03 opted out as a Lead and the sync has not landed. D12 opted out as a Lead under an email that differs only by case and spaces. D15 is a converted Lead that opted out while the Contact did not. D04 opts out in Salesforce after approval.

**3. Held values become proposals.** 6 values are queued, and 1 is hidden because it looks like an instruction. The offline proposer suggests four exact keys: Mailchimp `cleaned` -> block (sourced enum), a tick in `global_unsubscribe` -> block, a tick in `marketing_contact` -> allow, and `\u2713 Subscribed` -> allow (the tick defers to the words). `claude` and `n8n-bot` try to approve and are refused. I approve with the hash and acknowledge 2 loosening entries.

**4. Coverage reads at plan time.** All four reads come back OK. The Lead read got one injected 429 and waited as told (`waited [1.0] s`).

**5. The plan.** `SEND 5, HOLD 2, SUPPRESS 8`. Coverage stopped D02, D03, D12 and D15, all of which slice 2 would have sent. The sync gap report has 5 rows with a suggested fix for each.

**6. Approval refusals.** An agent identity, a wrong count and a missing count are all refused. Then `approved by rubia (Rubia Naseem)` with the bundle hash and 5 recipients.

**7. Tampering.** Editing `release_plan.json` after approval voids it.

**8. Send-time read fails.** With the Lead endpoint returning 503 five times, execution holds everything: `HELD_UNVERIFIED, sent 0`.

**9. Crash and resume.** The process dies after the ESP accepted one row. On resume, the idempotency key stops a second send.

**10. Execute.** D14, who joined after approval, is refused. D04 is removed because the send-time re-read shows a new Salesforce opt-out on a contact that is not syncing. Final recipients at the mock ESP: D01, D07, D09, D13. `must_not_send contacts sent: 0 of 9; sendable contacts sent: 4 of 4`.

Files to open afterwards: `release/release_review.md`, `release/sync_gap_report.csv`, `release/audit.jsonl`, `registry_review/registry_review.md`.
