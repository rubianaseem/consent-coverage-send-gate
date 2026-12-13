# Held-out run log (cases_v2)

Every time the held-out split is scored during development it is recorded here, so any later change is visible.

## Run 1 - 2026-11-28 17:44 GMT (first run, guard and registry frozen at this commit)
- slice 2: must-not-send caught 107/107, unsafe sends 0, campaigns blocked correctly 3/3, false holds on clean contacts 0/92, false holds on benign variants 19/26.
- slice 1: caught 33/107, unsafe sends 74 (91 including sends in stale-sync campaigns), campaigns blocked 0/3.
- baseline: caught 0/107, unsafe sends 107 (124 including stale-sync campaigns).
- Finding: fail-closed works on safety, and the cost is false holds on benign values I had not listed (e.g. "Nee", "Abonniert", "double opt-in"). Not tuned afterwards: the registry stays dev-only; the fix path is the reviewed alias-proposal queue.
