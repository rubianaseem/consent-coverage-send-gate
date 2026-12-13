# Vendored slice 2 (and slice 1 inside it)

`crm-import-failclosed-gate/` is copied unchanged from my slice 2 repo
[crm-import-failclosed-gate](https://github.com/rubianaseem/crm-import-failclosed-gate) at commit
`7ab75fe1c4420565b6caf8ceb88afe40d083280c` (MIT, same author). It already vendors slice 1,
[crm-change-control-plane](https://github.com/rubianaseem/crm-change-control-plane), under `ccp/`.

`VENDOR.sha256` pins every file (129). `tests/test_vendored.py` fails if any file differs, so a silent edit to slice 1 or 2
cannot pass. Fixes to those slices belong upstream. Slice 3 imports them (rig/__init__.py appends this folder to sys.path)
and only adds code around them. Regenerate the pin only when deliberately re-vendoring a new upstream commit.
