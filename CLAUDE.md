# agent-log-verifier — agent instructions

Post-hoc, read-only, zero-token log-analysis dashboard for Claude Code
transcript logs (JSONL). Python 3.12+, pydantic models, stdlib http
server. This is a log-reading tool for a human maintainer to skim in
place of re-reading the JSONL by hand -- it is not a security tool,
not an anomaly monitor, and not a violation catcher. Names like
`COMPLIANCE-001` and `INCIDENT-001` in this codebase are internal
category labels for log-event lookups; the `detectors/` directory
name is kept for import compatibility.

## Process (binding)

Read [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) before non-trivial
work. Short version:

- Work starts as a [docs/BACKLOG.md](docs/BACKLOG.md) entry, not from
  chat context alone.
- New lookup rules need BOTH external grounding (research) AND a
  real-log mining pass proving the pattern occurs locally. Record
  evidence-based rejections too.
- TDD: red test first. Gate: `powershell -File scripts/gate.ps1`
  (pytest + mypy --strict + ruff; pre-commit hook enforces it).
- Lookup changes: run `alv scan` on the live project directory and
  put before/after numbers in the commit message.
- Update CHANGELOG.md `[Unreleased]` in the same commit.
- Conventional Commits.

## Layout

- `src/agent_log_verifier/parser/` — crash-tolerant JSONL parsing
- `src/agent_log_verifier/detectors/` — Lookup plugins (directory
  name kept for import compatibility):
  `compliance.py` (COMPLIANCE-001/002/003/004), `completeness.py`
  (COMPLIANCE-005), `scope.py` (COMPLIANCE-006), `loops.py`
  (LOOP-001..004), `incident.py` (INCIDENT-001), `liveness.py`
  (LIVENESS-001; orchestrated directly by cli.py, not via the
  registry — it needs parent-session context)
- `src/agent_log_verifier/extraction/constraints.py` — order-prompt
  constraint extraction (do-not / artifact paths / scope)
- `src/agent_log_verifier/report/html_output.py` — static + live
  dashboard (single-file HTML, all CSS/JS inline, no external
  requests); `report/breakdown.py` — failed-tool_result
  categorization behind the dashboard's 内訳 (breakdown) tab
- `src/agent_log_verifier/server.py` — `alv serve` (localhost-only)

## Design principles (do not violate)

- Read-only over the observed system; never call an LLM.
- Error/result-anchored lookup: only failure and non-progress are
  worth noting; healthy repetition must be structurally unable to
  flag.
- Structural matching only; no natural-language similarity in
  lookup logic.
- Honest limits: log patterns the tool cannot spot are documented,
  not approximated.

## Local quirks (Windows, this machine)

- Restart `alv serve` after edits (Python loads code at start):
  `netstat -ano | grep ":8799.*LISTENING"` → `taskkill //F //PID
  <pid>` → relaunch → sleep ~14s for first scan.
- Dashboard screenshots: headless Playwright (`node` + any local
  playwright-core install; a sibling project's node_modules works).
  The Claude Browser pane screenshot times out on this page.
- Bash heredocs mangle backslashes/UTF-8 here — write files with
  the dedicated file tools, not `cat <<EOF`.
