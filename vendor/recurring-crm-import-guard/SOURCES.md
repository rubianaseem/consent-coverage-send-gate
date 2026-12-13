# Sources

Nothing below was copied. Code and text in this repo are my own. Posts were used as motivation and quoted with links; documentation was used to shape fixture responses and checks.

## Documentation

- HubSpot Knowledge Base, "Sync Salesforce leads and contacts to HubSpot" (page shows last updated 31 Aug 2026): https://knowledge.hubspot.com/integrations/sync-salesforce-leads-and-contacts-to-hubspot. Quoted in the README; the first-sync opt-out gap is the basis of the coverage check, simplified.
- HubSpot properties API, `GET /crm/v3/properties/{objectType}`: https://developers.hubspot.com/docs/api-reference/crm-properties-v3/core/get-crm-v3-properties-objectType. Response without paging; `archived`, `archivedAt` and `updatedAt` per property. Used for the fixture shape and schema diff.
- HubSpot list memberships, `GET /crm/v3/lists/{listId}/memberships`: https://developers.hubspot.com/docs/api-reference/crm-lists-v3/memberships/get-crm-v3-lists-listId-memberships. Paging via `paging.next.after`, limit up to 250; `membershipTimestamp`.
- Salesforce REST API, sObject Describe: https://developer.salesforce.com/docs/atlas.en-us.api_rest.meta/api_rest/resources_sobject_describe.htm. `If-Modified-Since` returns 304 Not Modified with no body when unchanged.
- Salesforce field reference for Lead and Contact (`HasOptedOutOfEmail`, `SystemModstamp`): https://developer.salesforce.com/docs/atlas.en-us.sfFieldRef.meta/sfFieldRef/salesforce_field_reference_Lead.htm
- Anthropic pricing (checked 7 Dec 2026): https://platform.claude.com/docs/en/about-claude/pricing. Used only for docs/DETAILS.md.

## Posts (motivation only)

- SparkSMB on X, 24 Nov 2026: "One renamed picklist value and the sync goes blank." https://x.com/Spark_SMB/status/2125275121824776301
- Austin Rejepov on X, 6 Nov 2026, on data contracts: "enforced so Friday's picklist change fails in CI instead of quote-to-cash." and "Same API name with a new meaning is a silent break." https://x.com/AustinRejepov/status/2118733196443722013. Shaped the relabelled-option hold.
- Gunny Tweets on X, 20 Nov 2026, on CRM-to-CRM field mapping with LLMs: "It hallucinated fields that didn't exist." https://x.com/gunnytweets/status/2123877439994835099. Shaped the rule that a model only proposes, is validated against known properties, and never approves.
- Digitalegy on X, 30 Nov 2026: draft a HubSpot field map with Claude, "then validate every row by hand before import." https://x.com/DigitalegyRevOp/status/2127463192003498023. The manual review this repo tries to make cheaper the second time.
- Kayabyte on X, 6 Nov 2026: the HubSpot import tool "can't load dropdown options (it imports records)." https://x.com/kayabyte/status/2118755104161771757

## Prior art seen in earlier scans (ideas, not code)

- adaptivmapr docs (https://adaptivmapr.com/docs): fingerprint the normalised header row to reuse a confirmed mapping. My memory key is the same idea, with TTL, schema binding, re-profiling and deny entries added.
- fidelis (https://github.com/NGdust/fidelis, no licence shown): a model drafts a mapping once, a human reviews it, later runs are deterministic. Not reused.

## Original inspiration

- https://lnkd.in/p/eJhCh6P5, credited as reference only. I did not inspect its linked repo.

## Searched with nothing usable

- GitHub repository search (three queries on recurring import mapping memory and sync coverage): no relevant results.
- LinkedIn: not checked (no connector or browser on this run).

## Upstream slices (mine)

- Slice 1: https://github.com/rubianaseem/crm-change-control-plane
- Slice 2: https://github.com/rubianaseem/crm-import-failclosed-gate (vendored unchanged at 7ab75fe)
