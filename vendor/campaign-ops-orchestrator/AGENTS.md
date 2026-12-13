# AGENTS.md

Guidance for Cursor, Codex CLI, Claude Code, Grok and other coding agents.

Layout: `ops3/` (slice 3 code), `vendor/` (slice 2 + slice 1, pinned, do not edit), `config/` (policies, lexicon, approvers), `evals/` (locked cases, harness, failure suite), `docs/`.

Safe to change: `ops3/`, `config/` (policy values, lexicon words), docs, samples (keep the SYNTHETIC label and edge-case rows).
Not safe: `vendor/`, locked eval files, anything that adds a write path, a send path or a bypass of approval.
After any change to `ops3/registry_growth.py` or `config/lexicon.json`, existing approvals are void by design (they bind to those files). Re-run `python agent.py propose`.
Before you finish: run the four commands in CLAUDE.md in a fresh venv with no API key, and quote only measured numbers.
