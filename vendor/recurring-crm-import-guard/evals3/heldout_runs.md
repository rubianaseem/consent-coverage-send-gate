# Held-out scoring log (cases_v3)

The held-out split was hash-locked at 2026-12-07 17:37 UTC (17:37 UK time), before any rig/ file existed (see the first commit).

| Run | When (UK time, GMT) | Code state | Result | Changes made afterwards |
|---|---|---|---|---|
| 1 | 2026-12-07 17:52 | rig/ complete; unit tests and failure suite passing | numbers in evals3/report.md | none to rig/ logic; one diagnostic run (below) |
| diag | 2026-12-07 17:55 | same | traced the 3 wrong-property mappings: 'Est revenue GBP' mapped by slice 1's substring rule in all three systems (2 files), and 'Rev (GBP)' mapped through memory in 1 meaning_changed file because slice 1's number fit counts any value containing a digit ('GBP 1m-5m') | none; disclosed as a limit |

Dev-split observations that changed code before the held-out run: none from dev scoring. Unit tests on a 4-row fixture
showed that a reviewer's header mapping failed the value-fit check when the same diff also confirmed the aliases for that
column; memory diffs now count same-diff aliases (two-pass validation) and accept values seen in any column mapped to the
property, not only the registry queue.
