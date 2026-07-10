# agent-log-verifier

Post-hoc, read-only compliance and liveness verification for AI agent transcript logs.

v0.1 targets Claude Code JSONL transcripts. It parses transcripts into a
normalized event model, then runs two detectors:

- **compliance** — illusory-save detection (did the agent verify a file it
  claimed to have written, via a follow-up `Glob`/`Read` call, when the order
  prompt asked for it?)
- **liveness** — minimal running/stopped-suspected/completed inference for
  subagents, based on transcript recency and parent-session tool results.

This tool never writes to the systems it inspects. It only reads JSONL files
from the filesystem.

Status: v0.1 in development (TDD). See `pyproject.toml` for dependencies.

## Known Limitations (v0.1)

The compliance detector's illusory-save check is deliberately a coarse,
keyword-based heuristic (design doc 4-1 explicitly does not target full
automatic judgement in v0.1). In a real-world scan against roughly 350
Claude Code sessions from active development/review work, it produced a
high false-positive rate: 599 of 603 total compliance Findings were
flagged as "逸脱疑い" (deviation suspected), with only 4 as "遵守"
(compliant). Review/analysis-heavy tasks (where an order prompt mentions
`Glob`/confirmation-related words in passing, without actually
requiring a save-then-verify workflow) account for most of this. v0.2's
planned improvements (deferred, not implemented in v0.1): a narrower
proximity window between a confirmation keyword and its associated path
in the order prompt, excluding reference-list-style mentions of
`Glob`/`Read` that aren't actually save-verification instructions, and
an early-return for sessions with zero `Write`/`Edit` calls at all
(which cannot plausibly be a "save" scenario in the first place). Until
then, treat v0.1's compliance Findings as candidates for human review,
not as a final verdict.
