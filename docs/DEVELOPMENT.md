# Development Process

How this project is developed. Right-sized for a solo, AI-assisted
maintainer shipping a versioned tool -- adopted 2026-07-12 after the
first development sprint ran purely reactively ("指示→即実装") and
the lack of a backlog/roadmap became visible.

## The loop

Work flows through one cycle, always in this order:

1. **Backlog first.** Every piece of work starts as an entry in
   [BACKLOG.md](BACKLOG.md) (or, after GitHub publication, a GitHub
   Issue) with a motivation, an acceptance criterion, and a priority.
   No coding from chat context alone: if it is worth building, it is
   worth writing down first.
2. **Evidence before lookups.** A new lookup rule requires BOTH:
   - an external grounding (user complaints, prior incidents,
     papers -- via a research report), AND
   - a real-log mining pass showing the pattern actually occurs in
     this machine's own transcripts (or an explicit decision note
     when shipping ahead of local evidence).
   Rules that external lore supports but local evidence contradicts
   are rejected and the rejection is recorded (see the failure-mode
   matrix: spawn-surge lookup would flag our healthiest sessions).
3. **TDD.** Red tests first, then the implementation, then the gate.
4. **Gate** (Definition of Done below) -- one command:
   `scripts/gate.ps1`.
5. **Real-log validation.** Run `alv scan` against the live project
   directory and record before/after numbers in the commit message.
   A lookup change without measured impact is not done.
6. **Dashboard check** when the change is visible: restart `alv
   serve`, cross-check via headless Playwright (Browser-pane
   screenshots time out on this page), read the screenshot yourself.
7. **CHANGELOG.** Update the `[Unreleased]` section of
   [CHANGELOG.md](../CHANGELOG.md) in the same commit.
8. **Commit** in Conventional Commits form (`feat:`/`fix:`/`chore:`/
   `docs:`/`test:`), body explaining evidence and measured impact.

## Step exit checks & loop-backs (added 2026-07-12)

One question closes each step; failing it means the step is not
done:

- Backlog: does the entry carry motivation AND acceptance criteria?
- Evidence: can every design decision in the change be traced to
  external grounding, a mining result, or an explicit ship-ahead
  note?
- TDD: failing tests exist before the implementation?
- Real-log validation: are before/after numbers recorded?
- Commit: does the body state the evidence and measured impact?

Loop-backs are normal operation, not failure: when a later step
surfaces an unknown (a new over-matching family, a domain gap),
pause and return to the step that owns it, recording the cause
here. (Process origin: the sibling autotrade project's 2026-07-12
loop-back — its Step 0 covered tooling+institutions but missed the
domain itself; the generalized fix lives in the global
development-workflow rules and is mirrored into each project's
process doc.)

## Definition of Done

A change is done when ALL of:

- [ ] `pytest -q` fully green
- [ ] `mypy --strict src` reports zero errors
- [ ] `ruff check src tests` clean
- [ ] real-log scan run and impact recorded (for lookup/renderer
      changes)
- [ ] dashboard visually cross-checked (for UI changes)
- [ ] CHANGELOG `[Unreleased]` updated
- [ ] BACKLOG entry closed/updated

`scripts/gate.ps1` runs the first three; the pre-commit hook calls
it.

## Branching & commits

- Local trunk (`master`), small focused commits, Conventional
  Commits. Publication (pushing the remote, tagging, releasing) is
  owner-gated.
- After GitHub publication: feature branches + PRs (self-reviewed,
  <400 changed lines per PR as the working target), squash-merge,
  GitHub Issues replace BACKLOG.md, GitHub Actions runs the same
  gate (`.github/workflows/ci.yml`).

## Versioning & releases

- [SemVer](https://semver.org/): MINOR for new lookups/major UI
  capabilities, PATCH for fixes and over-matching reductions
  (pre-1.0: MINOR may break CLI flags; noted in CHANGELOG).
- Release = move `[Unreleased]` under a version heading with a
  date, bump `pyproject.toml`, tag `vX.Y.Z`.

## Design principles (standing)

These were established empirically during the first sprint and bind
all future lookup work:

- **Read-only, zero-token.** The tool never writes to the observed
  system and never calls an LLM. Findings come from log records
  only.
- **Error/result-anchored lookup.** Repetition, volume, and
  activity are all normal; only failure and non-progress are worth
  noting. A rule that could flag a healthy session's busiest
  pattern is wrong.
- **Structural matching, not semantic similarity.**
  Exact/normalized matching over tool names, arguments, and result
  hashes. Natural-language similarity is a documented over-matching
  source (Cursor incident) and stays out of lookup logic.
- **Honest limits.** Patterns the tool cannot spot are documented
  as such (README Known Limitations, failure-mode matrix). Post-hoc
  log reading is a re-check engine, not a prediction engine.

## References

Design provenance lives in the maintainer's internal research notes
(a 20-mode failure-mode capability matrix and three research reports
covering agent loop causes, failure modes beyond loops, and
observability user pain). They are cited here for provenance only and
are not part of this repository; the binding, distilled versions of
their conclusions are the design principles above plus each rule's
docstring and tests.
