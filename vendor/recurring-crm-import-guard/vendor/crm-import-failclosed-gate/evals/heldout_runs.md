# Held-out run log (cases_v2)

Every time the held-out split is scored during development it is recorded here, so any later change is visible.
The split was locked at 2026-11-29 17:39 GMT, before any file in `cig/` existed (`evals/cases_v2.lock.json`).

## Run 1 - 2026-11-29 (first scoring of slice 2, validators and registry written from the dev split and cited docs only)
- Slice 2 first run: columns mapped correctly 520/558 (slice 1 498/558, difflib 394/558); wrong-property mappings 0 (slice 1 0, difflib 69); must-hold rows that would import 3/59 (slice 1 12/59, difflib 36/59); obfuscated PII caught 9/9 (slice 1 0/9); change requests rated at or above true tier 9/9 (slice 1 2/9).
- Two problems were found in the harness and labels on this run, not in the validators, and are recorded rather than hidden:
  1. The dropped-column metric first counted any tier of high or above, which slice 1 reached through unrelated TYPE_MISMATCH findings on junk columns. I changed the metric (for both systems) to require a finding that names the dropped column at the right severity, and to skip a column that was in fact mapped to its own property.
  2. The 3 rows per split labelled hold for 'mojibake' last names in the cp1252 files are label errors: the cp1252 bytes are valid UTF-8 for the accented name, so the file contains a normal name. The labels are locked, so the report shows the raw 3/59 and a second line excluding them (0/59).
- No registry key, vocabulary entry or detector was changed in response to a held-out miss. Held-out values that stay held (benign unlisted values, opaque custom headers) are the measured cost.
- Same finding for the dev split: 43 dev rows labelled ok are held by both slices for CONSENT_NO_SOURCE (consent 'granted' in files with no consent source column). That is a dev label mistake and a correct hold. Rebuilding dev would change the locked held-out file, so it is left and disclosed.

## Run 2 - 2026-11-29 (final, after the demo sample gained consent columns and the failure suite and tests were completed)
- Re-scored with `python run_evals.py`: held-out numbers identical to run 1 for every metric (520/558 columns, 0 wrong-property, 3/59 false-safe rows (0/59 excluding the 3 label errors), 9/9 obfuscated PII, 10/10 dropped columns, 9/9 requests at or above tier, 14/122 unrelated columns raised, 18/18 benign values held, 33/33 rollbacks). No validator, registry key or vocabulary entry changed in response to a held-out result.
