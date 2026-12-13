# Vendored slice 1

`cpo/` is copied unchanged from my slice 1 repo
[campaign-preflight-orchestrator](https://github.com/rubianaseem/campaign-preflight-orchestrator)
at commit `ef5ee5f78a381f0fe86891fea0de28eac907388e` (MIT, same author).

It is vendored, not re-published as a new tool: this repo runs slice 1's planner and preflight first, then the
slice 2 guard in `fcg/` can only remove recipients from slice 1's plan, never add them. `tests/test_vendored.py`
checks these files still match the hashes in `cpo/VENDORED.sha256`, so a silent edit to slice 1 code fails the tests.
Fixes to slice 1 belong upstream.
