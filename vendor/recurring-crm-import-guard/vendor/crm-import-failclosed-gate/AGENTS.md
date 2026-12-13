# AGENTS.md

Instructions for Codex CLI, Cursor, Grok and other coding agents.

- Read `CLAUDE.md` first; the rules there apply to every agent.
- Layout: `cig/` slice 2 (registry, vocab, dropped, lifecycle, pii, proposals, growth, approval, pipeline), `ccp/` vendored slice 1, `evals/` case builder, harness, growth simulation and failure suite, `config/` registry, vocabulary, blank semantics, policy and approvers, `slice1/` slice 1 config for the baseline, `tests/`.
- Setup: `python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt`. `requirements-optional.txt` is only for the Claude path.
- Verify with the four commands in `CLAUDE.md` before you report a change as done.
- You may add registry or vocabulary entries from dev data or a cited vendor document, then re-run the evals. You may not widen them from a held-out miss.
- You may not approve bundles or registry diffs. Approvers are named humans in `config/approvers.json`; agent-like ids are refused in code.
- Tests and evals must stay offline. Use `ccp.llm.ScriptedClient` for model behaviour.
