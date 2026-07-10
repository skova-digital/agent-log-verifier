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
