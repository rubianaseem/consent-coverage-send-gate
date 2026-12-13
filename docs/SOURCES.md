# Sources and credits

All text and code in this repo is mine. Nothing was copied from the posts or repos below. They shaped what I checked, and every quote is linked to its source. Checked on 13 Dec 2026.

## Primary documentation

- HubSpot Knowledge Base, "Sync Salesforce leads and contacts to HubSpot" (last updated 31 Aug 2026): https://knowledge.hubspot.com/integrations/sync-salesforce-leads-and-contacts-to-hubspot. Source of the first-sync opt-out gap, and the note that further updates outside the inclusion segment do not sync.
- Salesforce Lead field reference (`HasOptedOutOfEmail`, label Email Opt Out): https://developer.salesforce.com/docs/atlas.en-us.sfFieldRef.meta/sfFieldRef/salesforce_field_reference_Lead.htm
- Mailchimp Marketing API, list members (status values subscribed, unsubscribed, cleaned, pending, transactional): https://mailchimp.com/developer/marketing/api/list-members/
- Klaviyo: consent states https://help.klaviyo.com/hc/en-us/articles/360037101072, bulk subscribe https://developers.klaviyo.com/en/reference/bulk_subscribe_profiles, get profile https://developers.klaviyo.com/en/reference/get_profile
- HubSpot Node SDK, communication preferences status enum (pinned commit): https://github.com/HubSpot/hubspot-api-nodejs/blob/978abdda6b14d1734d7e1d37f088d6acd18dc524/codegen/communication_preferences/models/PublicSubscriptionStatus.ts

## Practitioner posts (X), patterns only

- Lalit (@lalitjangidx), https://x.com/lalitjangidx/status/2125439333695889492 (25 Nov 2026): unsubscribed and cleaned Mailchimp files belong on the suppression list. Shaped the sourced-enum entries for `cleaned`.
- @evvvvince, https://x.com/evvvvince/status/2126026373009444924 (26 Nov 2026): suppression and consent checks should sit below the tools so no call can skip them. Shaped execution re-checking at send time rather than trusting the plan.
- peter8.ai (@peter8ai), https://x.com/peter8ai/status/2125962509416865792 (26 Nov 2026): consent and deliverability as the control layer for agentic marketing.
- Smplfy (@smplfyteam), https://x.com/smplfyteam/status/2123780935565152690 (20 Nov 2026): the HubSpot inclusion list decides who reaches Salesforce. That is why non-members are treated as not syncing.

## Reference only

- Original inspiration for this portfolio series: https://lnkd.in/p/eJhCh6P5 (credited as a reference; its linked repo was not inspected).
- LinkedIn was not searched for this slice.

## My earlier repos reused here (vendored unchanged, SHA-256 pinned, see vendor/VENDORED.md)

- campaign-ops-orchestrator (slice 3), which includes consent-failclosed-send-guard (slice 2) and campaign-preflight-orchestrator (slice 1)
- recurring-crm-import-guard (F2 slice 3): the coverage check `rig/coverage.py` is reused as the send-time coverage engine
