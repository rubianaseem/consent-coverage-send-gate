# Vendored slice 1

`ccp/` is copied unchanged from my slice 1 repo
[crm-change-control-plane](https://github.com/rubianaseem/crm-change-control-plane)
at commit `262c612dff2d9ea6c28b9d0eff90f5184561d894` (MIT, same author).

It is vendored, not re-published: slice 2 in `cig/` runs slice 1's decoder, header mapper, validators, dry-run, risk scorer,
bundle writer and sandbox, and adds gates around them. `tests/test_core.py` checks these files still match `ccp/VENDORED.sha256`,
so a silent edit to slice 1 code fails the tests. Fixes to slice 1 belong upstream.
