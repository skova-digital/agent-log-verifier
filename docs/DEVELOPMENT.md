# Development Process

How this project is developed. Right-sized for a solo, AI-assisted
maintainer shipping a versioned tool -- adopted 2026-07-12 after the
first development sprint ran purely reactively ("指示→即実装") and the
lack of a backlog/roadmap became visible.

## The loop

Work flows through one cycle, always in this order:

1. **Backlog first.** Every piece of work starts as an entry in
   [BACKLOG.md](BACKLOG.md) (or, after GitHub publication, a GitHub
   Issue) with a motivation, an acceptance criterion, and a priority.
   No coding from chat context alone: if it is worth building, it is
   worth writing down first.
2. **Evidence before detectors.** A new detection rule requires BOTH:
   - an external grounding (user complaints, incidents, papers -- via
     a research report), AND
   - a real-log mining pass showing the signature actually occurs in
     this machine's own transcripts (or an explicit decision note when
     shipping ahead of local evidence).
   Rules that external lore supports but local evidence contradicts are
   rejected and the rejection is recorded (see the failure-mode matrix:
   spawn-surge detection would flag our healthiest sessions).
3. **TDD.** Red tests first, then the implementation, then the gate.
4. **Gate** (Definition of Done below) -- one command: `scripts/gate.ps1`.
5. **Real-log validation.** Run `alv scan` against the live project
   directory and record before/after numbers in the commit message.
   A detector change without measured impact is not done.
6. **Dashboard check** when the change is visible: restart `alv serve`,
   verify via headless Playwright (Browser-pane screenshots time out on
   this page), read the screenshot yourself.
7. **CHANGELOG.** Update the `[Unreleased]` section of
   [CHANGELOG.md](../CHANGELOG.md) in the same commit.
8. **Commit** in Conventional Commits form (`feat:`/`fix:`/`chore:`/
   `docs:`/`test:`), body explaining evidence and measured impact.

## Step exit checks & loop-backs (added 2026-07-12)

One question closes each step; failing it means the step is not done:

- Backlog: does the entry carry motivation AND acceptance criteria?
- Evidence: can every design decision in the change be traced to
  external grounding, a mining result, or an explicit ship-ahead note?
- TDD: failing tests exist before the implementation?
- Real-log validation: are before/after numbers recorded?
- Commit: does the body state the evidence and measured impact?

Loop-backs are normal operation, not failure: when a later step
surfaces an unknown (a new false-positive family, a domain gap), pause
and return to the step that owns it, recording the cause here.
(Process origin: the sibling autotrade project's 2026-07-12 loop-back —
its Step 0 covered tooling+institutions but missed the domain itself;
the generalized fix lives in the global development-workflow rules and
is mirrored into each project's process doc.)

## Definition of Done

A change is done when ALL of:

- [ ] `pytest -q` fully green
- [ ] `mypy --strict src` reports zero errors
- [ ] `ruff check src tests` clean
- [ ] real-log scan run and impact recorded (for detector/renderer changes)
- [ ] dashboard visually verified (for UI changes)
- [ ] CHANGELOG `[Unreleased]` updated
- [ ] BACKLOG entry closed/updated

`scripts/gate.ps1` runs the first three; the pre-commit hook calls it.

## Branching & commits

- Local trunk (`master`), small focused commits, Conventional Commits.
  This repo currently has no remote by policy (publication is a separate
  owner decision).
- After GitHub publication: feature branches + PRs (self-reviewed,
  <400 changed lines per PR as the working target), squash-merge,
  GitHub Issues replace BACKLOG.md, GitHub Actions runs the same gate.

## Versioning & releases

- [SemVer](https://semver.org/): MINOR for new detectors/major UI
  capabilities, PATCH for fixes and false-positive reductions
  (pre-1.0: MINOR may break CLI flags; noted in CHANGELOG).
- Release = move `[Unreleased]` under a version heading with a date,
  bump `pyproject.toml`, tag `vX.Y.Z`.

## Design principles (standing)

These were established empirically during the first sprint and bind all
future detector work:

- **Read-only, zero-token.** The tool never writes to the observed
  system and never calls an LLM. Verdicts come from log records only.
- **Error/result-anchored detection.** Repetition, volume, and activity
  are all normal; only failure and non-progress are suspicious. A rule
  that could flag a healthy session's busiest pattern is wrong.
- **Structural matching, not semantic similarity.** Exact/normalized
  matching over tool names, arguments, and result hashes. Natural-
  language similarity is a documented false-positive source (Cursor
  incident) and stays out of detection logic.
- **Honest limits.** Modes the tool cannot detect are documented as
  such (README Known Limitations, failure-mode matrix). Post-hoc log
  audit is a regression engine, not a prediction engine.

## References

- Failure-mode capability matrix (internal, Skova):
  `.company/engineering/projects/2026-07-12_alv-failure-mode-matrix.md`
- Research reports (internal, Skova):
  `2026-07-11_agent-observability-user-pain-research.md`,
  `2026-07-12_agent-loop-causes.md`,
  `2026-07-12_agent-failure-modes-beyond-loops.md`
