# Vendored slices (unchanged, SHA-256 pinned)

Both folders are exact copies (`git archive`) of my own published repos. MIT, same author.

| folder | upstream | commit | why it is here |
|---|---|---|---|
| `campaign-ops-orchestrator/` | [campaign-ops-orchestrator](https://github.com/rubianaseem/campaign-ops-orchestrator) (F4 slice 3) | `289adcd93afe2bb7badcd9635e54712b0c5adfce` | source-clock connectors, reviewed registry growth, holdout programme. It vendors slice 2 ([consent-failclosed-send-guard](https://github.com/rubianaseem/consent-failclosed-send-guard)), which vendors slice 1 ([campaign-preflight-orchestrator](https://github.com/rubianaseem/campaign-preflight-orchestrator)). |
| `recurring-crm-import-guard/` | [recurring-crm-import-guard](https://github.com/rubianaseem/recurring-crm-import-guard) (F2 slice 3) | `8431fba58140a287df11aa098a3ff4376972416e` | `rig/coverage.py`, my import-time model of HubSpot's first-sync opt-out gap, and `rig/connectors.py`'s GET-only HTTP client. Slice 4 calls them at send time. |

`VENDOR.sha256` pins every file. `tests/test_vendored.py` fails if any vendored file differs or goes missing, so a silent edit
to an earlier slice cannot pass. Fixes belong upstream; slice 4 only adds code around these folders (`ops4/`).
Regenerate the pin only when deliberately re-vendoring a new upstream commit.
