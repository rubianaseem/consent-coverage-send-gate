# Walkthrough: three weeks of one event export

Run `python run_demo.py`. It uses a fixed clock, a local fixture server and a sandbox JSON file, so the output below is the same every time. All data is synthetic.

## Week 1: no memory yet

`sample_week1_event_export.csv` has the usual event-platform quirks: `Sales Zone`, `Biz Sector` and `Rev band GBP` instead of property names, `Eire` and `N. America` as values, `NA` meaning "not assigned", and two columns that must never be imported (`Newsletter edition`, `Dietary needs`).

```
1. connectors (judged by the source's own clock): hs_contacts OK, hs_memberships OK, hubspot_properties OK, salesforce_describe OK, sf_query OK
   week 1: slice 2 alone 6 review items; slice 3 7 (memory none); slice 3 holds rows [5]
   COVERAGE_OPTOUT_NOT_SYNCED row 5: Salesforce Contact is opted out; this contact is not syncing with HubSpot, so the opt-out will n
```

The connectors read HubSpot and Salesforce (fixture) and judge freshness by each source's Date and record timestamps. Slice 3 adds one review item: row 5 is opted out in Salesforce, not opted out in HubSpot and not in the inclusion list, so HubSpot will not learn about the opt-out. That row is held.

## Between weeks: a person records decisions once

The reviewer fills `memory_candidates.csv` (see `sample_memory_decisions.csv`): map three headers, ignore two columns, alias three values, deny `NA` for region, skip `Atlantis`.

```
2. reviewer decisions -> memory diff: 9 kept, 0 rejected, sha256 7af31dc056ffc71d...
   approve memory as 'claude' -> refused: 'claude' is an agent, model or service identity and can never approve memory
   approve memory as 'rubia' -> stored (mem-7af31dc056)
```

Nine decisions are kept (the `skip` line records nothing). An agent identity cannot approve; a named person with the full hash can.

## Week 2: same header set

```
3. week 2 (same header set): slice 2 alone 7 review items; slice 3 4 (memory applied); slice 3 holds rows [3, 5]
   MEMORY_DENY_TOKEN row 3
   COVERAGE_OPTOUT_NOT_SYNCED row 5
   approved as rubia; sandbox apply: 5 ops, post-check ok True
   rollback of week 2 restores the sandbox exactly: True
```

Memory applies, so the known aliases no longer reach the review queue. Row 3 writes `NA` to region and is held by the deny entry, which only ever tightens. The plan is approved, applied to the sandbox and rolled back exactly.

## Week 3: the source changed under the memory

`sample_week3_event_export.csv` keeps the same headers, but `Newsletter edition` now holds yes/no answers, and in HubSpot the region option `na` has been relabelled.

```
4. week 3 (yes/no answers in 'Newsletter edition'; region option 'na' relabelled): slice 2 alone 4 review items; slice 3 7 (memory partial)
   MEMORY_SCHEMA_CHANGED: property 'region' changed since memory mem-7af31dc056 was confirmed; its remembered decisi
   MEMORY_PROFILE_ESCALATED: column 'Newsletter edition' was confirmed as not imported when it looked like DROPPED_CONS
   OPTION_CHANGED_SINCE_LAST_APPROVED row 3: this row writes a region option whose definition changed since the last approved snapshot;
   COVERAGE_OPTOUT_NOT_SYNCED row 1: Salesforce Lead is opted out; this contact is new to HubSpot, so the opt-out will not arri
   approve with a short hash -> refused: approval needs the full 64-character SHA-256 of review_bundle3.json
```

Memory is only partly reused. Region decisions are dropped because the property changed. The ignored column is raised again because its contents now look like consent. Rows writing the relabelled option are held. Slice 3 asks for more review here than slice 2 (7 against 4), and that is the intended cost; note that the "slice 2 alone" figure uses slice 2's unrelabelled snapshot, so it is not a like-for-like comparison.

## What to open in a run folder

`review_packet3.md` (read this first), `review_queue3.csv`, `findings3.json`, `memory_reuse.json`, `coverage.json`, `connector_evidence.json`, `schema_diff.json`, and `trace3.jsonl` (check with `python agent.py verify-trace <run_dir>`).
