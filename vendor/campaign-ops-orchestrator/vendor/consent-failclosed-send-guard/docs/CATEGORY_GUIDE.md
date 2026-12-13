# Category guide: Marketing Automation

Marketing automation decides who gets what message, when, and what it caused. With agents drafting campaigns, the hard part is proving the audience, consent, timing and numbers are right. This guide maps the layers and where my repos fit.

| Layer | Question | Typical failure | Where I've built it |
|---|---|---|---|
| 1. Data and identity | Is this one person, with clean fields? | duplicates, messy picklists | [event-lead-import-agent](https://github.com/rubianaseem/event-lead-import-agent), [account-hierarchy-agent](https://github.com/rubianaseem/account-hierarchy-agent) |
| 2. Consent and suppression | May we email them, according to every system? | an unknown flag value read as "no"; an opt-out only the ESP knows | this repo (fail-closed registry, reconciliation, freshness gate), [email-marketing-agent](https://github.com/rubianaseem/email-marketing-agent) |
| 3. Audience and segmentation | Who is in the send, and why? | the wrong segment from a vague request | [campaign-preflight-orchestrator](https://github.com/rubianaseem/campaign-preflight-orchestrator) |
| 4. Content and personalisation | Does every variant render? | blank tokens | [abm-personalisation-agent](https://github.com/rubianaseem/abm-personalisation-agent), slice 1 |
| 5. Lifecycle and routing | What happens after they act? | leads stuck between teams | [lifecycle-marketing-agent](https://github.com/rubianaseem/lifecycle-marketing-agent), [webinar-follow-up-agent](https://github.com/rubianaseem/webinar-follow-up-agent) |
| 6. Orchestration and sending | Did each person get it once? | double sends on retry | slice 1 and this repo (idempotent mock send, send-time re-check) |
| 7. Governance | Is the setup approved? | unreviewed changes | [utm-governance-agent](https://github.com/rubianaseem/utm-governance-agent), [hubspot-admin-agent](https://github.com/rubianaseem/hubspot-admin-agent) |
| 8. Measurement | What did it cause? | lift from a hand-picked holdout | this repo (mandatory selection logging), slice 1 (SQL attribution) |
| 9. Evaluation and audit | How do we know it is safe? | no baseline, no held-out | [gtm-agent-eval-harness](https://github.com/rubianaseem/gtm-agent-eval-harness), [agent-decision-log](https://github.com/rubianaseem/agent-decision-log) |

## Rules I apply across the category

1. The model proposes, code decides.
2. Unknown means hold. A missed send costs less than an unwanted one, and the cost should be measured, not hidden.
3. Most restrictive wins across systems; opt-outs are sticky.
4. One approval covers one exact set of files, including the rules that produced them.
5. Every side effect is idempotent.
6. No lift without a logged, random holdout. Unobserved is not negative.

## Build order

Slice 1 (planning and preflight), then this slice (consent fail-closed and selection logging). Next: read-only live connectors and a reviewed registry workflow.
