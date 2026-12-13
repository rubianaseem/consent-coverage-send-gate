# Held-out runs log (cases_v2)

Every time held-out results were looked at, in order. The lock (evals/cases_v2.lock.json) has not been regenerated.

1. 2026-12-13, about 17:45 GMT, faults family only, while writing ops4/connectors4.py. I ran all fault scenarios
   (dev and held-out) in one debugging loop. Mismatches came from fixture and connector bugs: the fixture's Date header
   used the host clock (BaseHTTPRequestHandler adds its own), drift was injected on a record outside the current page,
   and one-page reads could not exercise crash resume. I fixed ops4/fixtures4.py and ops4/connectors4.py; no case file
   changed. Because the held-out fault scenarios were seen while fixing these, treat the faults-family held-out numbers
   as development evidence, not independent evidence.
