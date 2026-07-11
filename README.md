# agent-log-verifier

Post-hoc, read-only compliance and liveness verification for AI agent transcript logs.

Targets Claude Code JSONL transcripts. It parses transcripts into a
normalized event model, then runs detectors:

- **compliance** — illusory-save detection (COMPLIANCE-001: did the agent
  verify a file it claimed to have written, via a follow-up `Glob`/`Read`
  call, when the order prompt asked for it?), prohibited-tool-usage
  detection (COMPLIANCE-002: was a tool the order prompt explicitly
  forbade actually invoked?), and artifact-path-match checking
  (COMPLIANCE-003: was the order prompt's stated save target actually
  written at all?).
- **liveness** — minimal running/stopped-suspected/completed inference for
  subagents, based on transcript recency and parent-session tool results.

This tool never writes to the systems it inspects. It only reads JSONL files
from the filesystem.

Status: v0.2 in development (TDD). See `pyproject.toml` for dependencies.

## Known Limitations (v0.2)

v0.1's compliance detector (illusory-save/COMPLIANCE-001 only) produced a
high false-positive rate against real-world Claude Code sessions: 599 of
603 findings were flagged as "逸脱疑い" (deviation suspected). v0.2
implemented the improvements v0.1's README had deferred (a
confirmation-keyword-proximity window for path extraction, excluding
reference-list-style mentions, and an early-return for Write/Edit-zero
sessions) plus two new rules (COMPLIANCE-002/003) and main-session
turn segmentation. A subsequent real-log re-scan and code review found
and fixed several further false-positive/false-negative patterns
(prompt-wide prohibition suppression hiding unrelated required saves,
`.tsx`/`.jsx` extension truncation, an inline reference-marker fallback
erasing the whole prompt, `CLAUDE.md`-style reference-mention
false positives). Compliance Findings remain candidates for human
review, not a final verdict (design doc 2-5's explicit policy) — full
automatic judgement is not a v0.2 goal either.

## Known tech debt (deferred to v0.3)

`src/agent_log_verifier/detectors/compliance.py` has grown past 800
lines as COMPLIANCE-002/003 and their false-positive-reduction fixes
were added on top of v0.1's COMPLIANCE-001 logic. Splitting it into a
`detectors/compliance/` package (e.g. separate modules for path
extraction/normalization, the illusory-save check, and the
prohibited-tool/artifact-path checks) is deferred to v0.3 rather than
done as part of a review-fix pass, to avoid mixing a structural refactor
with behavior-fixing commits.
