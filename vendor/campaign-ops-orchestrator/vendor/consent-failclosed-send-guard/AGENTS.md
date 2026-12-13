# AGENTS.md

Instructions for Codex CLI, Cursor, Grok and other coding agents.

- Read `CLAUDE.md` first; the rules there apply to every agent.
- Layout: `fcg/` slice 2 (values, guard, holdout, lift, proposals, approval, sender, pipeline), `cpo/` vendored slice 1, `evals/` case builder, harness, attribution worlds and failure suite, `config/` registry, sources, holdout, approvers and slice 1 policy, `tests/`.
- Setup: `python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt`. `requirements-optional.txt` is only for the Claude path.
- Verify with the four commands in `CLAUDE.md` before you report a change as done.
- You may add registry keys from dev data or a cited vendor document, then re-run the evals. You may not widen the registry from a held-out miss.
- You may not approve bundles. Approvers are named humans in `config/approvers.json`; agent-like ids are refused in code.
- Tests and evals must stay offline. Use `cpo.llm.ScriptedClient` for model behaviour.
