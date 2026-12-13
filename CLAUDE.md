# CLAUDE.md

Read AGENTS.md first. The same rules apply to Claude Code.

Short version:
- Never touch `vendor/`, `evals/cases_v2/` or `evals/cases_v2.lock.json`.
- No auto-approve, no sends without a verified approval, and execution only removes recipients.
- Failed reads hold. They are never treated as clean.
- The optional Anthropic client is created only through `cpo.llm.get_client()`, which returns None without `ANTHROPIC_API_KEY`. Keep the import lazy, and keep the offline path labelled as offline.
- Before you finish: run the demo, the dev evals, the failure suite and the unit tests (commands in AGENTS.md).
