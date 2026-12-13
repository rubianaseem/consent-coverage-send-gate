# Vendored slice 2 (and slice 1 inside it)

`consent-failclosed-send-guard/` is copied unchanged from my slice 2 repo
[consent-failclosed-send-guard](https://github.com/rubianaseem/consent-failclosed-send-guard) at commit
`e6138fd7d5e8873364c206043b2ca5e4ead266fe` (MIT, same author). It already vendors slice 1,
[campaign-preflight-orchestrator](https://github.com/rubianaseem/campaign-preflight-orchestrator), under `cpo/`.

`VENDOR.sha256` pins every file. `tests/test_vendored.py` fails if any file differs, so a silent edit to slice 1 or 2
cannot pass. Fixes to those slices belong upstream. Slice 3 imports them and only adds code around them.
Regenerate the pin only when deliberately re-vendoring a new upstream commit.
