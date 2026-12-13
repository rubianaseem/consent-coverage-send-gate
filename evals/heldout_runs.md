# Held-out runs log (cases_v2)

Every time held-out results were looked at, in order. The lock (evals/cases_v2.lock.json) has not been regenerated.

1. 2026-12-13, about 17:45 GMT, faults family only, while writing ops4/connectors4.py. I ran all fault scenarios
   (dev and held-out) in one debugging loop. Mismatches came from fixture and connector bugs: the fixture's Date header
   used the host clock (BaseHTTPRequestHandler adds its own), drift was injected on a record outside the current page,
   and one-page reads could not exercise crash resume. I fixed ops4/fixtures4.py and ops4/connectors4.py; no case file
   changed. Because the held-out fault scenarios were seen while fixing these, treat the faults-family held-out numbers
   as development evidence, not independent evidence.
2. 2026-12-13 17:53 GMT, first full `python run_evals.py --write` after committing the slice 4 code (54b1c6a). It crashed
   before printing anything: a formatting bug in run_evals.py and a KeyError on the "missing" corroboration value used
   in slice 3's cases_v1 (the seen regression set). No held-out number was displayed. Fixed both (report formatting and
   harness world builder only; no ops4/ change).
3. 2026-12-13 17:54 GMT, `python run_evals.py --write`, first time held-out numbers were displayed. Recorded in
   evals/report.md and evals/results.json. Slice 4 misses on held-out values: vh07 "transactional only" (held, not
   suppressed), vh38 "Desinscrit" with an accent (held, not suppressed), vh46 "Subscribed (API)" (benign, still held).
   All three fail safe (nothing sent). I did not change ops4/ after this run; later commits change docs, report wording
   and tests only. A footnote explaining rh31 in the seen set was added to the report text.
