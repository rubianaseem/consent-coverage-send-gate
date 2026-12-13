# Sources

Ids below are the `source` values used in `config/header_vocab.json` and `config/blank_semantics.json`. A unit test checks every `doc:` id appears here. I read these pages as search extracts on 2026-11-29; re-check them before relying on them in production.

- `doc:hubspot-import` - HubSpot Knowledge Base, "Format your import file": https://knowledge.hubspot.com/import-and-export/set-up-your-import-file . Used for: blank cells are ignored and never clear an existing value; dropdown cells must match an option label or internal value; import-file header style.
- `doc:hubspot-lifecycle-bulk` - HubSpot Knowledge Base, "Change the lifecycle stage of records in bulk": https://knowledge.hubspot.com/records/change-record-lifecycle-stages-in-bulk . Used for: an import can only move a lifecycle stage forward. I did not test this against a live portal.
- `doc:sf-lead` - Salesforce Object Reference for Lead and the Lead field reference: https://developer.salesforce.com/docs/atlas.en-us.object_reference.meta/object_reference/sforce_api_objects_lead.htm . Used for: report-style labels and API names (for example HasOptedOutOfEmail, labelled Email Opt Out).
- `dev_pool` - a header I invented in the synthetic dev split to look like a real export style. It is not documented vendor naming and is labelled so.
- `slice1_config` - a picklist key that was already in slice 1's published `config/synonyms.json`; its own provenance is slice 1's dev pool, not a vendor document.

Other reading (not reused, no code or text copied): HubSpot "Import records for a single object" (unmapped columns are skipped); the open fidelis README (no licence shown) and the adaptivmapr docs for the idea of a one-time reviewed mapping and header-row fingerprinting; Valguard and a nonprofit CRM import checklist for the idea of a stewardship queue and accepted-plus-rejected reconciliation. Two X posts were read for motivation only. LinkedIn was not checked. The HubSpot "default contact properties" page returned 404, so no HubSpot internal-name list is cited.

My own earlier work this builds on: https://github.com/rubianaseem/crm-change-control-plane (slice 1, vendored), https://github.com/rubianaseem/consent-failclosed-send-guard (blank-value semantics for HubSpot Unsubscribed from all email).
