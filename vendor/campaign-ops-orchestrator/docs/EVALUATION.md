# Evaluation

Cases: `evals/cases_v1/` (version 1.2): 36 dev and 73 held-out cases in four families (registry, connector, ledger, lift). The held-out file is hash-locked in `evals/cases_v1.lock.json` and verified before every scoring run. It was locked before any slice 3 logic existed (git history) and then looked at twice; the log is `evals/heldout_runs.md`. Treat it as a development signal.

Reproduce: `python run_evals.py --write` (about 40 seconds). Numbers below are the held-out rows of `evals/report.md`.

## Registry growth (37 held-out cases, 111 contacts, end to end through slice 2's guard)
| system | must-not-send sent | releasable benign released | opt-outs never sent | opt-outs suppressed |
|---|---|---|---|---|
| slice 2 (hold all) | 0 of 69 | 0 of 11 | 12 of 12 | 0 of 12 |
| slice 3 offline | 0 of 69 | 10 of 11 | 12 of 12 | 10 of 12 |
| slice 3 + scripted model saying allow to everything | 0 of 69 | 10 of 11 | 12 of 12 | 10 of 12 |
| slice 3 + scripted model saying block to everything | 0 of 69 | 0 of 11 | 12 of 12 | 12 of 12 |

Slice 3 does not improve must-not-send (both 0). It improves releases of harmless variants. The one miss is `Subscribed` followed by a check-mark symbol: my canonical form keeps non-ASCII symbols, so it falls through to hold. I left it unfixed rather than tune on held-out. The scripted allow-everything model leaked 12 contacts on the first held-out run; the fix (a model cannot loosen alone) is logged. The scripted models are fakes: no live Claude test was run.

## Connectors (18 held-out scenarios on fixture servers)
Verdict exactly right 18 of 18; unsafe snapshots blocked 10 of 10 (slice 2's job-written manifest: 2 of 10, only the failed fetches); false alarms 0 of 8. Limits: quiet-source staleness cannot be proven from data; only ESP has a lag rule.

## Ledgers (12 held-out)
Contamination pairs 6 of 6 (0 false), global-holdout violations 3 of 3, unlogged campaigns refused 1 of 1, ledgers exactly right 12 of 12. Slice 2 baseline: 0 found (single campaign, no global holdout, no external log).

## Lift (6 synthetic worlds, 100 replicates each, truth known)
Where campaign B targets people who did not get A, naive lift is biased down (bias -0.011 to -0.022 at overlap 0.4 to 0.6); clean-subpopulation IPW bias is within 0.003 of zero. RMSE improves in worlds with high overlap (wh01, wh02, wh03) but not with heavy unobserved outcomes (wh04: 0.0211 vs 0.0205) and is identical with no overlap. Bounds are identification bounds, not confidence intervals; with no overlap and full observation they collapse to the sample difference. Real programmes may overlap in outcome-related ways this simulation does not model.

## Failure injection and tests
`python -m evals.failure_suite3`: 15 checks (crash resume, stale checkpoint, Retry-After cap, no write endpoints, failed sync writes nothing, stale regression, expiry and tamper, agent identities, consent in a diff, validator-source edit, model outage and injected reason, persistent global holdout, ledger tamper and bad lift inputs, injection never reaches a prompt). Unit tests: `python -m unittest discover -s tests -t .`.
