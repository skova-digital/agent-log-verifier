# Changelog

All notable changes to agent-log-verifier are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- New `provenance` lookup (`URL-PROV-001` / `URL-PROV-002`): for each
  WebFetch / browser-navigate call, checks whether the URL string
  appeared in environment-derived text (user messages, tool results)
  before the fetch. 001 = no origin + failed response (a confirmed
  guessed URL); 002 = no origin, outcome fine or unknown (the guess
  that "worked", surfaced for human review as aggregate + samples).
  Own-text laundering guard: the agent's own prose and tool inputs
  never count as origin. Failure judgement is pairing-scoped only, so
  quoted failure wording inside log-analysis output is ignored.
  Trusted hosts extend via `ALV_PROVENANCE_TRUSTED_HOSTS` (defaults:
  localhost only -- site-specific hosts stay out of the codebase).

### Fixed
- Structured (dict-form) `toolUseResult` no longer sinks the whole log
  line: the field was typed `str | None`, so every WebFetch-style
  result line failed validation and was dropped as a ParseWarning
  (measured: 116/727 lines of one real main-session log). Now typed
  `Any` with a backward-compatible `tool_use_result_text` property;
  this restores those lines to every existing lookup as well.

## [0.3.1] - 2026-07-15

Resilience patch driven by a live incident on the tool's own dogfood
deployment, hours after the 0.3.0 release (issue #5).

### Fixed
- `alv serve`'s scan loop no longer dies on a single failed cycle: any
  exception is logged to stderr, recorded into the scan state, and the
  next interval retries. The incident form: one raise left the process
  with only the HTTP thread alive, serving 22-minute-stale results.
- `run_scan()` tolerates transcripts that vanish (or turn unreadable)
  between discovery and open -- normal churn on an active Claude Code
  project directory. The affected file is skipped with a stderr note
  and excluded from the session counts instead of aborting the scan.
- The hero banner now has a scan-health dimension: it turns amber when
  the last successful scan is older than max(3x poll interval, 60s)
  ("スキャン停滞") or when the latest cycle failed ("スキャン失敗",
  naming the error), instead of showing a green 問題なし computed from
  stale findings.

## [0.3.0] - 2026-07-14

First public release (GitHub + PyPI).

### Changed
- Demo generator timestamps are generation-relative (anchor: 90
  minutes before run time; the stopped-subagent scenario sits 45
  minutes back), so the quickstart dashboard opens onto a live-looking
  session -- an amber stop-suspicion banner and populated liveness
  rows -- instead of events aged out of the 24h scope. Judgements
  remain time-independent: every offset clears the 15-minute stopped
  threshold from the moment of generation.
- Version single-sourcing: the CLI banner now reads
  `agent_log_verifier.__version__` instead of a hardcoded "0.2", and
  `__version__` (which had drifted at 0.1.0) now matches
  `pyproject.toml`.
- Public-release housekeeping: `scripts/agent-monitor.bat` picks the
  most recently modified project directory under
  `%USERPROFILE%\.claude\projects` (or takes one as an argument)
  instead of hardcoding the author's machine path; GitHub Actions CI
  mirrors the local gate (pytest / mypy --strict / ruff) on
  Ubuntu+Windows x Python 3.12/3.13; a tag-triggered release workflow
  publishes to PyPI via Trusted Publishing (no stored token).

### Added
- False-test-report detection (COMPLIANCE-004): flags an assistant
  claim that tests passed when no test-run command appears in the
  prior 8 tool calls. Vocabulary picked from a 277-transcript real-log
  mining pass: 「完了しました」 (290 hits) is a generic done phrase,
  not a test claim, and is excluded to avoid becoming the biggest
  false-positive source; 「verified」/「検証済」 are excluded as
  multi-sense. v1 covers "claimed but never ran"; the "ran but the
  result was a failure" variant is deferred.
- Data-loss operation detection (INCIDENT-001): surfaces executed
  data-loss commands (rm -rf, git reset --hard, git clean -f, plain
  git push --force, git checkout --, DROP TABLE/DATABASE, terraform
  destroy, Remove-Item -Recurse -Force, rmdir /s). Real-log mining
  drove two carve-outs: taskkill //F (30 hits, dev-server restart, not
  data loss) and git push --force-with-lease (the safe leased form) do
  NOT flag. Reports an executed fact, not a proven violation --
  authorization is left to the operator. Real-log scan: 14 findings,
  zero taskkill false positives.
- Loop detection (LOOP-001..004): consecutive error streaks, fruitless
  identical retries, no-progress identical repeats, and
  correction-ignored retries. All rules are error/result-anchored so
  progress-making repetition (TDD re-runs, polling) never flags.
  Grounded in a 277-transcript real-log mining pass plus an external
  survey of loop causes.
- Live dashboard (`alv serve`): 10s auto-refresh with UI-state
  preservation, pause button, health banner, running spinners, task
  labels as row identity (agent id demoted to a sub-line), plain-language
  status tooltips, evidence-labelled completion verdicts.
- User-adjustable tables: drag-resizable columns (double-click to
  reset, persisted in localStorage across refreshes), rows-per-page
  select (20/50/100/all), one-line ellipsis clipping for stable row
  heights.
- Zero-token completion auto-correction: background-agent
  task-notification matching (task-id / tool-use-id keys) and
  final-response-shape inference. Real-log impact: stopped_suspected
  244 -> 6, unknown 76 -> 22.
- Failure-mode capability matrix (internal docs): 20 modes classified
  as implemented / implementable / conditional / impossible, with the
  evidence-first design principles.
- Scope-drift candidate presentation (COMPLIANCE-006): compares the
  order prompt's mentioned-path set against actually-changed files and
  reports, once per unit, changes falling outside every mentioned
  path's project -- with the structural-approximation limitation stated
  in the finding text itself (true adjacency is semantic). Mining over
  1,850 units decomposed a naive 150-file out-of-scope tail into four
  baked-in carve-outs: reference-only mentions (~70; Japanese puts the
  reference verb AFTER the path, so a bidirectional window with a tight
  save-verb override replaces the preceding-window check), temp/
  scratchpad (24), .claude harness bookkeeping (17), doc rides-along
  (45). No mentioned paths -> no scope basis -> silent. Real-log scan:
  10 findings (demo-build spillover, unrequested infra, plus the
  known prose-directed-bootstrap family recorded for observation).
- Undisclosed-TODO completion detection (COMPLIANCE-005): a fresh
  TODO/FIXME/NotImplemented marker added to a CODE file, followed in the
  same user-turn window by a completion claim that does not mention the
  leftover. Ships ahead of local evidence (mining: 2,171 Edit/Write
  calls held ZERO such co-occurrences) on external grounding
  (failure-mode matrix #12, fail-plausible study), with two
  locally-evidenced guards: docs carve-out (9/10 real fresh insertions
  were prose task lists) and a strict marker-count-increase requirement
  so moving existing code never flags. TODO alone never fires;
  disclosed leftovers (「TODO を残しています」) never fire. Real-log
  scan: exactly 1 finding -- this feature's own mining script, the
  documented fixture-vocabulary channel proving the wire-up end-to-end.
- Error-breakdown dashboard tab (内訳): classifies every failed
  tool_result into 10 categories (pre-read edit, missing path,
  infra-guard hook, stale edit context, user rejection, shell syntax,
  auto-mode denial, invalid arguments, old_string mismatch, other) and
  shows category x count x share plus a per-tool table. Analysis, not
  detection: the category keys were seeded from a 281-transcript mining
  pass (601 error results, 231 unique prefixes) and anything
  unrecognized lands in その他 honestly (35.9% at ship time -- the
  visible size of that bucket is the backlog signal for extending the
  dictionary). run_scan() now returns this tally as a third element,
  computed in the same walk with no re-parse.

### Fixed
- Table column rules: with drag-resizable widths there was no visual
  cue for where a column ends (operator request, 2026-07-12) -- cells
  now carry a right border, last column open.
- Liveness table row order: non-running rows kept discovery order
  (agent-id glob order, effectively random by date), so a 44-day-old
  completed agent could sit directly under the running rows and read
  like the dashboard itself was stale (operator report, 2026-07-12).
  Now running rows pin first, everything else sorts newest-first by
  elapsed minutes; rows with no recency signal go last.
- Path extraction: forward-slash drive form (`F:/...`) no longer loses
  its drive letter; URLs, mid-word fragments, backtick enumerations and
  single-segment fragments are no longer extracted as paths.
- Prohibition extraction: keywords inside 「」/（） quotes are treated
  as quoted names, not directives; action nouns must be adjacent to the
  keyword; document writes (.md/.txt) under a "no implementation" order
  are recognized as the ordered deliverable. Suspected-deviation count
  on real logs: 194 -> 75.
- Dashboard rule_id filter was never wired; rows now carry data-rule-id
  and the selection survives fragment refreshes.
- `/favicon.ico` returns 204 instead of a console-visible 404.
- UnicodeEncodeError on legacy-codepage consoles: Windows defaults
  stdout to a strict legacy codepage (cp932 on Japanese Windows), and a
  single unencodable character -- first real-world hit: the CLI
  banner's own em dash under a piped stdout -- aborted the whole scan.
  The CLI now reconfigures stdout/stderr to errors="replace" at entry
  (findings text is arbitrary transcript content), and the banner uses
  an ASCII "--". File output was already explicit UTF-8 and is
  unchanged.

## [0.2.0] - 2026-07-11

### Added
- COMPLIANCE-002 (prohibited tool usage) and COMPLIANCE-003 (artifact
  path match) detectors on top of v0.1's COMPLIANCE-001.
- Constraint auto-extraction from order prompts (prohibitions, artifact
  paths, scope boundaries).
- Main-session turn segmentation: compliance runs per user turn instead
  of first-prompt-only.
- Static dashboard (`alv dashboard`) and live server (`alv serve`).
- v1.0 publication kit: synthetic demo-log generator, English README,
  MIT license, pip build verification.

### Fixed
- COMPLIANCE-001 false positives reduced 607 -> 39 (93.6%) via
  confirmation-keyword windows, reference-section stripping, and an
  artifact-extension whitelist.

## [0.1.0] - 2026-07-11

### Added
- Crash-tolerant Claude Code JSONL parser with secret-guarding parse
  warnings.
- COMPLIANCE-001: illusory-save detection (a "saved it" claim with no
  matching Write/Edit call).
- LIVENESS-001: 4-value subagent liveness inference
  (running/completed/stopped_suspected/unknown) with parent-session
  correlation.
- CLI: `alv scan | watch | report` with text/JSON/markdown output.
