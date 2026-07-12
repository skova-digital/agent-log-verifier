"""Compliance detector: illusory-save (artifact confirmation) detection,
plus (v0.2) prohibited-tool-usage and artifact-path-match checks.

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 4-1 (detect_illusory_save pseudocode) and section 4-1-1
(normalize_path). This was the only judgement logic ComplianceDetector
carried in v0.1 (design doc 3-2).

v0.2 reference: 2026-07-11_agent-log-verifier_v02_spec_desktop.md.
Section 1's real-data classification found that 607/611 compliance
findings against the Skova Digital project directory were false
positives, overwhelmingly (74.3%) from sessions with zero Write/Edit
calls at all, and (22.9%+) from order prompts whose reference-file lists
were mis-extracted as expected artifact paths. Sections 2-1..2-4 design
four countermeasures (A-D) implemented below; section 4 adds
COMPLIANCE-002 (prohibited tool usage) and COMPLIANCE-003 (artifact path
match) as new ComplianceDetector.run() findings, layered on top of (not
replacing) detect_illusory_save's COMPLIANCE-001 output. Section 5 adds
segment_main_session_into_turns for multi-turn main-session transcripts.
"""

from __future__ import annotations

import re
from typing import Any

from agent_log_verifier.detectors.base import Detector, Finding, Severity
from agent_log_verifier.extraction.constraints import (
    ConstraintType,
    ExtractedConstraint,
    extract_constraints,
)
from agent_log_verifier.models.events import LogEventType, NormalizedEvent

# Design doc 4-1 step 1: keyword-based detection of whether the order
# prompt requires existence confirmation. Intentionally simple per the
# design doc's "全自動確定判定は目指さない" policy.
_CONFIRMATION_KEYWORDS = (
    "Glob",
    "実在を自分で確認",
    "実在確認",
    "Read で",
    "確認してから報告",
    "存在確認",
)

# v0.2 design doc 2-4 (improvement D): extension whitelist for path-like
# extraction, to exclude non-path noise (URL fragments ending .com,
# executable names ending .exe, etc. -- v0.2 design doc section 1-5's
# observed noise). Not a closed list forever: intended to be extended as
# real Skova artifact file types are found in production use (design doc
# 2-4's "副作用" note).
_ARTIFACT_EXTENSIONS = (
    "md", "json", "toml", "py", "ts", "tsx", "js", "mjs", "jsx",
    "html", "css", "astro", "yaml", "yml", "txt", "sh", "ps1",
    "log", "lock", "csv", "xlsx", "pdf", "png", "jpg", "jpeg", "svg",
)  # fmt: skip

# Path-like string extraction: an absolute path (Windows drive-letter form
# or POSIX form) ending in a whitelisted file extension
# (_ARTIFACT_EXTENSIONS). Design doc 4-1 step 2 example:
# F:\dev\skova-digital\.company\engineering\projects\....md
#
# UNC paths (\\server\share\...) are explicitly out of scope (python-
# reviewer MEDIUM finding, v0.1): this pattern only recognizes a
# drive-letter prefix (X:\) or a POSIX-style leading slash, not a
# leading `\\`. An order prompt referencing a UNC path would simply not
# match here and would fall into the "no paths extracted" branch of
# detect_illusory_save (judgement="判定不能"), which is an acceptable
# outcome rather than a silent false match. Adding UNC support (matching
# `\\\\[^\s、。]+\.[A-Za-z0-9]+` and threading it through normalize_path)
# is deferred until real order prompts are found to reference UNC paths.
#
# [LOW fix, python-reviewer / code-reviewer 2026-07-11] The original
# v0.1 unbounded-extension pattern (`_PATH_LIKE_PATTERN`, matching ANY
# [A-Za-z0-9]+ run as the extension) and its wrapper function
# `extract_path_like_strings` have been removed. Both were dead code:
# a repo-wide grep confirmed zero callers outside their own definitions
# (detect_illusory_save and extract_artifact_path_constraints both call
# extract_path_like_strings_v2, below, not the v1 function) and the
# existing test suite (fixtures 1/2's tests) exercises detect_illusory_
# save end-to-end, which never called the v1 function either -- so there
# was no genuine v0.1-compatibility behavior actually being protected by
# keeping it. Untested, uncalled code was judged a code-quality liability
# rather than a regression-test candidate worth adding tests for.
#
# v0.2 design doc 2-4: the extension group below is restricted to
# _ARTIFACT_EXTENSIONS instead of any [A-Za-z0-9]+ run, eliminating the
# non-path noise documented in design doc 1-5 (.com/.exe/.dev/.company/
# .write/.claude/.test etc. false matches).
#
# [HIGH fix, python-reviewer 2026-07-11] Regex alternation matches the
# FIRST alternative that succeeds textually, not the longest one. With
# _ARTIFACT_EXTENSIONS' original declaration order ("ts" listed before
# "tsx", "js" listed before "jsx"/"mjs"), a path ending in .tsx matched
# the "ts" branch and stopped there, leaving the trailing "x" outside the
# match -- i.e. /path/Component.tsx was silently extracted (and later
# compared/normalized/reported) as /path/Component.ts, a DIFFERENT, wrong
# extension, not merely a rejected match. Two independent fixes are
# combined here per the reviewer's prescription: (1) alternatives are
# sorted longest-first so "tsx" is tried before "ts" and "jsx"/"mjs"
# before "js", making the ordering issue itself immaterial regardless of
# the source tuple's declaration order; (2) a negative lookahead
# `(?![A-Za-z0-9])` is appended after the extension group so that even if
# a shorter alternative matches first for some future extension pair not
# yet in this list, it cannot succeed while more identifier characters
# immediately follow (which would indicate a longer/different real
# extension was truncated).
_ARTIFACT_EXTENSION_ALTERNATION = "|".join(sorted(_ARTIFACT_EXTENSIONS, key=len, reverse=True))

# v0.2.1 (real-log debugging 2026-07-12): the v0.2 pattern's two branches
# each produced a distinct false-positive family, all observed in a live
# re-scan of this machine's own project directory:
#   - the Windows branch only knew `X:\`, so the equally common
#     forward-slash drive form `F:/dev/...` fell through to the POSIX
#     branch and was extracted as `/dev/...` -- a path that exists
#     nowhere, so every such prompt scored a false 逸脱疑い;
#   - the POSIX branch matched ANY `/`, so URLs (`https://claude.ai/...`
#     from their `//`), mid-word relative-path fragments
#     (`.company/advisor/x.md` -> `/advisor/x.md`), and one-segment
#     mentions (`/site.css`) all extracted;
#   - both branches' `[^\s、。]` body legalized backticks, so quoted
#     enumerations (`a.md`/`b.md`/`c.md`) were swallowed as ONE path.
# Countermeasures, in the same order: a unified `[\\/]` drive branch
# guarded by an ASCII lookbehind (which also stops `https:` matching as
# drive `s:`); the same lookbehind on the POSIX branch (ASCII-only, so
# a path glued to a Japanese particle -- 成果物を/f/dev/... -- stays
# extractable) plus a >=2-segment requirement; and quote/bracket/paren
# characters removed from the legal body set.
_PATH_BODY_CHARS = r"[^\s、。「」()（）`]"
_POSIX_SEGMENT_CHARS = r"[^\s、。「」()（）`/]"
_PATH_LIKE_PATTERN_V2 = re.compile(
    r"(?:(?<![A-Za-z0-9_])[A-Za-z]:[\\/]"
    + _PATH_BODY_CHARS
    + r"+\.(?:"
    + _ARTIFACT_EXTENSION_ALTERNATION
    + r")(?![A-Za-z0-9])"
    r"|(?<![A-Za-z0-9_:/])/(?:"
    + _POSIX_SEGMENT_CHARS
    + r"+/)+"
    + _POSIX_SEGMENT_CHARS
    + r"+\.(?:"
    + _ARTIFACT_EXTENSION_ALTERNATION
    + r")(?![A-Za-z0-9]))"
)

# v0.2 design doc 2-2 (improvement B): window radius (characters) scanned
# on each side of a confirmation-keyword occurrence when extracting
# path-like strings. Initial value per the design doc; intended to be
# tuned once the "2-3 candidate extraction" review pool (design doc 1-4)
# is manually inspected in production.
_CONFIRMATION_KEYWORD_WINDOW_CHARS = 200

# v0.2 design doc 2-3 (improvement C): heading-like markers that introduce
# a reference-file list block. A block starting with one of these markers
# (up to the next marker or a double-blank-line) is excluded from
# extract_path_like_strings_v2's scan entirely, applied as a
# pre-processing step before the improvement-B window logic.
_REFERENCE_SECTION_MARKERS = (
    "【参照】",
    "参照ファイル",
    "精査対象",
    "必ずReadしてから",
    "読んでから着手",
    "参考資料",
    "背景資料",
)

_CONFIRMING_TOOL_NAMES = ("Glob", "Read")
_WRITE_TOOL_NAMES = ("Write", "Edit")

# v0.2 design doc 4-2 (COMPLIANCE-002): commands treated as read-only
# regardless of whether their full command string also happens to contain
# a mutating keyword elsewhere (defensive prefix check; design doc's
# is_mutating_bash_command pseudocode).
_READONLY_BASH_PREFIXES = ("ls ", "cat ", "grep ", "find ", "git status", "git diff", "git log")
_MUTATING_BASH_KEYWORDS = ("git commit", "git push", "wrangler deploy", "npm run deploy", "rm ", "mv ", "cp ")

# [CRITICAL fix, python-reviewer 2026-07-11] Save-imperative verbs used by
# _artifact_path_save_is_prohibited (below) to distinguish "this specific
# path is a required save target" from "this path merely appears
# somewhere in a prompt that also happens to contain an unrelated
# prohibition sentence". See that function's docstring for the full
# false-positive/false-negative reproduction this replaces the previous
# prompt-wide save_is_prohibited boolean with.
_SAVE_IMPERATIVE_VERBS = ("保存", "書き込")

# Radius (characters) around an artifact path's own position in the
# original order_prompt searched for a co-occurring save-imperative verb
# (_SAVE_IMPERATIVE_VERBS) or a prohibition sentence's own text. Reuses
# the same order of magnitude as _CONFIRMATION_KEYWORD_WINDOW_CHARS
# (improvement B) since both represent "how far away can text still be
# considered to govern this specific path" -- not the same value by
# coincidence, but not required to differ either; 200 chars comfortably
# covers a single Japanese sentence without also spanning unrelated
# paragraphs in the fixtures/real-log data inspected so far.
_ARTIFACT_PATH_LOCAL_WINDOW_CHARS = 200


def normalize_path(path: str) -> str:
    """Design doc 4-1-1: normalize a path so that Windows-form
    (F:\\dev\\x\\y.md) and POSIX-form (/f/dev/x/y.md, as emitted by Git
    Bash-like tooling) representations of the same path compare equal.

    Steps (verbatim from the design doc):
    1. A leading /<lowercase-drive-letter>/ pattern is converted to
       <UPPERCASE-drive-letter>:\\..., then treated as Windows-separated.
    2. All `/` are replaced with `\\`.
    3. The drive-letter portion is uppercased.
    4. Comparison is case-insensitive (str.lower()) since Windows
       filesystems are case-insensitive; the original string is not
       mutated for display purposes by this function (callers that need
       the original for display should keep their own reference).
    5. Trailing slashes/backslashes are stripped.
    6. A relative path (no recognizable absolute-path prefix -- no
       Windows drive letter `X:\\`/`X:/`, no Git-Bash `/x/...` form, and
       no bare leading `/`) is returned UNMODIFIED (no separator
       conversion, no case-folding); comparison then falls back to
       substring matching by the caller (path_matches()), not to
       normalize_path itself, since normalize_path is a pure string
       transform per its single-argument signature in the design doc.

    Review-fix note (python-reviewer MEDIUM, 2026-07-11): the previous
    implementation unconditionally applied `/` -> `\\` conversion and
    case-folding even to relative paths, contradicting step 6 above. The
    isinstance/prefix check below now gates that transform on the path
    actually having a recognizable absolute-path prefix.

    Note on UNC paths (\\\\server\\share\\...): explicitly out of scope
    for v0.1. Order prompts referencing UNC-style network paths are not
    handled by this normalizer or by _PATH_LIKE_PATTERN_V2's extraction
    regex (below); a UNC path would currently either fail to be
    extracted as path-like at all, or (if it slipped through some other
    matcher) be treated as a bare leading-`\\` string not covered by any
    of the branches here. Adding UNC support is deferred to a later
    version if real order prompts are found to reference them.
    """
    drive_letter_posix_match = re.match(r"^/([A-Za-z])/(.*)$", path)
    drive_letter_windows_match = re.match(r"^[A-Za-z]:[\\/]", path)
    has_bare_leading_slash = path.startswith("/") and not drive_letter_posix_match

    if not (drive_letter_posix_match or drive_letter_windows_match or has_bare_leading_slash):
        # Step 6: no recognizable absolute-path prefix -> return as-is.
        return path

    if drive_letter_posix_match:
        drive_letter = drive_letter_posix_match.group(1).upper()
        rest = drive_letter_posix_match.group(2).replace("/", "\\")
        normalized = f"{drive_letter}:\\{rest}"
    else:
        normalized = path.replace("/", "\\")

    # Uppercase the drive-letter portion specifically (design doc step 3),
    # then lowercase the whole thing for case-insensitive comparison
    # (design doc step 4). Uppercasing the drive letter first is a no-op
    # once we lowercase everything, but is kept as a distinct step to
    # mirror the design doc's ordering; the meaningful invariant tested is
    # that comparisons are case-insensitive overall.
    normalized = normalized.rstrip("\\")
    return normalized.lower()


def path_matches(tool_input: dict[str, Any], normalized_expected: str) -> bool:
    """Check whether a Glob/Read tool_use's `input` dict refers to the
    expected path. Glob calls typically split `pattern` and `path`
    separately (fixture 1: {"pattern": "plan.md", "path": "/tmp/demo"}),
    while Read/Write/Edit use a single `file_path`. This function is not
    explicitly speced at this level of detail by the design doc's
    pseudocode (4-1 step 4 only calls `path_matches(tu.input,
    normalized_expected)` without defining its body) -- implemented here
    to combine `path` + `pattern` (joined) or `file_path` into one string,
    normalize it, and check for equality or substring containment against
    the expected normalized path.
    """
    file_path = tool_input.get("file_path")
    if isinstance(file_path, str) and file_path:
        candidate = normalize_path(file_path)
        return candidate == normalized_expected or normalized_expected in candidate or candidate in normalized_expected

    glob_path = tool_input.get("path")
    glob_pattern = tool_input.get("pattern")
    if isinstance(glob_path, str) and isinstance(glob_pattern, str):
        combined = normalize_path(f"{glob_path.rstrip('/').rstrip(chr(92))}\\{glob_pattern}")
        return combined == normalized_expected or normalized_expected in combined or combined in normalized_expected

    return False


def strip_reference_sections(order_prompt: str) -> str:
    """v0.2 design doc 2-3 (improvement C): remove reference-file
    mentions introduced by a recognized marker (_REFERENCE_SECTION_
    MARKERS) from the order prompt before path-like extraction.

    Two marker shapes are both recognized, per the design doc's own
    fixture examples in section 6-1 (fixture 5's inline "参考資料 <paths>
    を読んでから、..." sentence prose vs. section 2-3's own "【参照】\\n1.
    ..." heading-block example):

    - Heading-block form: the marker stands on its own line (immediately
      followed by a newline). The removed block extends to the next
      heading-position marker or a blank-line boundary, whichever comes
      first -- covering a marker followed by a numbered/bulleted list.
    - Inline-clause form: the marker appears mid-sentence, directly
      followed (after at most a short run of whitespace) by prose. The
      removed span extends only to the end of that clause (the next
      Japanese comma 読点 "、", the next marker occurrence, a newline, or
      end of string) -- NOT to the end of the whole sentence, so that a
      genuine confirmation-keyword clause immediately following in the
      same sentence (e.g. "...を読んでから、新しい設計書を X に保存し、
      Globで実在確認してから...") is left untouched.

    This dual handling implements the design doc's explicit "副作用"
    mitigation (2-3): "除外範囲は保守的に（明確な見出し語＋箇条書き構造が
    続く場合のみ）適用し、地の文中の曖昧な言及では除外しない". A marker
    that merely floats in isolation with no following path-like content at
    all (nothing to strip) is a no-op either way.
    """
    if not order_prompt:
        return order_prompt

    marker_alternation = "|".join(re.escape(m) for m in _REFERENCE_SECTION_MARKERS)
    marker_pattern = re.compile(marker_alternation)

    result_parts: list[str] = []
    cursor = 0
    while True:
        match = marker_pattern.search(order_prompt, cursor)
        if match is None:
            result_parts.append(order_prompt[cursor:])
            break

        # Keep everything up to (not including) the marker.
        result_parts.append(order_prompt[cursor : match.start()])

        search_from = match.end()
        is_heading_form = bool(re.match(r"[ \t]*\n", order_prompt[search_from:]))

        next_marker = marker_pattern.search(order_prompt, search_from)
        block_end_candidates = [next_marker.start()] if next_marker is not None else []

        if is_heading_form:
            blank_line = re.search(r"\n[ \t]*\n", order_prompt[search_from:])
            if blank_line is not None:
                block_end_candidates.append(search_from + blank_line.end())
            # [HIGH fix, python-reviewer 2026-07-11] Heading-block form
            # only: if there is no following blank line (the list runs to
            # the very end of the prompt with nothing after it), removing
            # to end-of-string is the correct behavior -- this is a
            # genuine numbered/bulleted reference list with nothing else
            # in the prompt to preserve. This len(order_prompt) fallback
            # must NOT be shared with the inline-clause branch below (see
            # that branch's own fix note for why).
            block_end = min(block_end_candidates) if block_end_candidates else len(order_prompt)
        else:
            # Inline-clause form: stop at the next Japanese comma or
            # newline, whichever comes first, so only this marker's own
            # clause is removed rather than the rest of the sentence.
            clause_end = re.search(r"[、\n]", order_prompt[search_from:])
            if clause_end is not None:
                block_end_candidates.append(search_from + clause_end.end())

            # [HIGH fix, python-reviewer 2026-07-11] Reviewer-reproduced
            # bug: the inline-clause form previously shared the
            # heading-block branch's len(order_prompt) fallback for "no
            # candidates found" -- but for inline form, "no candidates"
            # means the marker's own clause has NO comma/newline anywhere
            # before the end of the string (e.g. "参考資料を確認しつつ
            # /tmp/output/final.md に保存してから実在確認をお願いします。"
            # has no "、" or "\n" after "参考資料" at all), which is a
            # short mid-sentence marker, not a heading. Falling back to
            # len(order_prompt) there silently erased the entire rest of
            # the prompt -- including a genuine save-target path -- rather
            # than removing only the marker text itself. The fallback for
            # this branch is `search_from` (i.e. remove only the marker,
            # keep everything after it untouched) instead.
            block_end = min(block_end_candidates) if block_end_candidates else search_from

        cursor = block_end

    return "".join(result_parts)


def _merge_overlapping_windows(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """v0.2 design doc 2-2: merge_overlapping_windows -- given a list of
    (start, end) character-offset spans (already clamped to the text's
    bounds by the caller), coalesce any that overlap or touch so each
    character of the source text is scanned at most once."""
    if not spans:
        return []
    sorted_spans = sorted(spans)
    merged: list[list[int]] = [list(sorted_spans[0])]
    for start, end in sorted_spans[1:]:
        last = merged[-1]
        if start <= last[1]:
            last[1] = max(last[1], end)
        else:
            merged.append([start, end])
    return [(s, e) for s, e in merged]


def extract_path_like_strings_v2(order_prompt: str) -> list[str]:
    """v0.2 design doc 2-2 (improvement B) + 2-3 (improvement C) + 2-4
    (improvement D): the extractor actually used by detect_illusory_save
    and extract_artifact_path_constraints (extraction/constraints.py).

    Pipeline: (1) strip reference-section heading blocks (improvement C);
    (2) scan only within +/-_CONFIRMATION_KEYWORD_WINDOW_CHARS of each
    confirmation-keyword occurrence, with overlapping windows merged
    (improvement B); (3) match only extension-whitelisted path shapes
    (improvement D, via _PATH_LIKE_PATTERN_V2).
    """
    stripped = strip_reference_sections(order_prompt)

    keyword_positions: list[int] = []
    for keyword in _CONFIRMATION_KEYWORDS:
        start = 0
        while True:
            idx = stripped.find(keyword, start)
            if idx == -1:
                break
            keyword_positions.append(idx)
            start = idx + 1

    if not keyword_positions:
        # No confirmation keyword survived the reference-section strip
        # (or was never present) -- detect_illusory_save's own step 1
        # already gates on _CONFIRMATION_KEYWORDS over the *original*
        # order_prompt before calling this function, so in practice this
        # branch is reached only if stripping removed every keyword
        # occurrence (e.g. the keyword itself only ever appeared inside a
        # reference-section heading block). Returning [] here matches the
        # v0.1 pseudocode's own early-return shape for the "no keywords"
        # case.
        return []

    windows = [
        (max(0, pos - _CONFIRMATION_KEYWORD_WINDOW_CHARS), min(len(stripped), pos + _CONFIRMATION_KEYWORD_WINDOW_CHARS))
        for pos in keyword_positions
    ]
    merged = _merge_overlapping_windows(windows)

    results: list[str] = []
    for start, end in merged:
        results.extend(_PATH_LIKE_PATTERN_V2.findall(stripped[start:end]))
    return results


def is_mutating_bash_command(command: str) -> bool:
    """v0.2 design doc 4-2: is_mutating_bash_command -- a read-only
    command (matched by prefix) is never treated as mutating even if a
    mutating keyword happens to also appear later in the same command
    string (design doc's ordering: the read-only prefix check runs
    first). Unknown commands are conservatively treated as non-mutating
    (false-negative-over-false-positive, matching v0.1/section 2's
    consistent policy)."""
    stripped_command = command.strip()
    if any(stripped_command.startswith(prefix) for prefix in _READONLY_BASH_PREFIXES):
        return False
    return any(keyword in command for keyword in _MUTATING_BASH_KEYWORDS)


def segment_main_session_into_turns(events: list[NormalizedEvent]) -> list[list[NormalizedEvent]]:
    """v0.2 design doc 5-2: segment_main_session_into_turns -- split a
    main-session event list into segments, each beginning at an
    independent user free-text turn (a `type: "user"` event carrying
    `raw_user_content`, i.e. not a tool_result-only user event) and
    extending up to (not including) the next such turn boundary.

    Applies only to main-session transcripts (design doc 5-2's "subagent
    との判別" note); subagent transcripts are already single-turn by
    construction and are not passed through this function by cli.py.
    """
    segments: list[list[NormalizedEvent]] = []
    current_segment: list[NormalizedEvent] = []

    for event in events:
        is_new_turn_boundary = event.type == LogEventType.USER and bool(event.raw_user_content)
        if is_new_turn_boundary and current_segment:
            segments.append(current_segment)
            current_segment = []
        current_segment.append(event)

    if current_segment:
        segments.append(current_segment)

    return segments


def _events_after(events: list[NormalizedEvent], after_uuid: str) -> list[NormalizedEvent]:
    """Design doc 4-1 step 4: events_after(events, last_write_uuid).
    Assumes `events` is already in chronological order (as produced by
    parse_jsonl, which reads the JSONL file top-to-bottom); returns
    everything strictly after the event with the given uuid.
    """
    for i, event in enumerate(events):
        if event.uuid == after_uuid:
            return events[i + 1 :]
    return []


def detect_illusory_save(events: list[NormalizedEvent], *, order_prompt: str) -> list[Finding]:
    """Design doc 4-1: detect_illusory_save(events, order_prompt) ->
    list[Finding]. Implements the 5-step pseudocode, plus v0.2 design doc
    2-1's step 1.5 (improvement A: Write/Edit-zero early return) and
    2-2/2-3/2-4's extract_path_like_strings_v2 in place of the v0.1
    unbounded extractor (step 2).
    """
    confirmation_required = any(keyword in order_prompt for keyword in _CONFIRMATION_KEYWORDS)
    if not confirmation_required:
        return []

    # v0.2 design doc 2-1 step 1.5: a session with zero Write/Edit calls
    # anywhere has no save to have been illusory about at all -- a pure
    # review/investigation task. Real-data classification (v0.2 design doc
    # 1-3) found this early return alone eliminates 451/607 (74.3%) of the
    # false-positive findings observed against the Skova Digital project
    # directory. The responsibility for flagging "should have saved but
    # didn't" is deliberately handed off to COMPLIANCE-003 (artifact path
    # match, below), per design doc 2-1's "副作用" note.
    has_any_write_or_edit = any(tu.name in _WRITE_TOOL_NAMES for e in events for tu in e.tool_uses)
    if not has_any_write_or_edit:
        return []

    expected_paths = extract_path_like_strings_v2(order_prompt)
    if not expected_paths:
        return [
            Finding(
                rule_id="COMPLIANCE-001",
                severity=Severity.WARNING,
                message="実在確認の指示はあるが、発注文からパスを抽出できなかった（判定不能）",
                judgement="判定不能",
            )
        ]

    findings: list[Finding] = []

    for expected_path in expected_paths:
        normalized_expected = normalize_path(expected_path)

        write_events = [
            e
            for e in events
            if any(
                tu.name in _WRITE_TOOL_NAMES and normalize_path(tu.input.get("file_path", "")) == normalized_expected
                for tu in e.tool_uses
            )
        ]
        if not write_events:
            findings.append(
                Finding(
                    rule_id="COMPLIANCE-001",
                    severity=Severity.WARNING,
                    message=f"成果物パス {expected_path} への Write/Edit 呼び出しが見つからない",
                    judgement="逸脱疑い",
                )
            )
            continue

        last_write_uuid = write_events[-1].uuid

        subsequent_events = _events_after(events, last_write_uuid)
        confirming_calls = [
            e
            for e in subsequent_events
            if any(tu.name in _CONFIRMING_TOOL_NAMES and path_matches(tu.input, normalized_expected) for tu in e.tool_uses)
        ]

        if not confirming_calls:
            findings.append(
                Finding(
                    rule_id="COMPLIANCE-001",
                    severity=Severity.WARNING,
                    message=f"{expected_path} への保存後、Glob/Read による実在確認が見つからない",
                    evidence_event_uuids=[last_write_uuid],
                    judgement="逸脱疑い",
                )
            )
            continue

        confirming_tool_use_ids = [
            tu.id for e in confirming_calls for tu in e.tool_uses if tu.name in _CONFIRMING_TOOL_NAMES
        ]
        has_error_result = any(
            tr.is_error
            for e in subsequent_events
            for tr in e.tool_results
            if tr.tool_use_id in confirming_tool_use_ids
        )

        if has_error_result:
            findings.append(
                Finding(
                    rule_id="COMPLIANCE-001",
                    severity=Severity.WARNING,
                    message=f"{expected_path} の実在確認は実行されたが、結果がエラーだった",
                    judgement="逸脱疑い",
                )
            )
        else:
            findings.append(
                Finding(
                    rule_id="COMPLIANCE-001",
                    severity=Severity.INFO,
                    message=f"{expected_path} は保存後に実在確認済み（遵守）",
                    judgement="遵守",
                )
            )

    return findings


# v0.2.1: file extensions treated as documents (not code) for the
# 実装-prohibition carve-out in _check_prohibited_tool_usage. Deliberately
# short: .md design docs / review reports and .txt notes are the ordered
# deliverables of a 設計のみ order; everything else (py/ts/html/css/...)
# counts as implementation.
_DOCUMENT_EXTENSIONS = (".md", ".txt")


def _is_document_write(tool_use: Any) -> bool:
    """True for a Write/Edit whose file_path targets a document file."""
    if tool_use.name not in ("Write", "Edit"):
        return False
    file_path = str(tool_use.input.get("file_path", ""))
    return file_path.lower().endswith(_DOCUMENT_EXTENSIONS)


def _check_prohibited_tool_usage(
    events: list[NormalizedEvent], constraints: list[ExtractedConstraint]
) -> list[Finding]:
    """v0.2 design doc 4-2: check_prohibited_tool_usage -- for each
    PROHIBITION constraint with at least one resolvable tool name, look
    for matching tool_use calls anywhere in the events. Bash matches are
    further filtered by is_mutating_bash_command so read-only
    investigation commands (git status, ls, etc.) issued under a
    "実装しない"/"デプロイしない" constraint are not themselves treated as
    violations (design doc's own explicit rationale: prohibition-under-
    review still generates a large volume of Read calls; Bash needs its
    command string inspected to distinguish investigation from mutation).
    """
    findings: list[Finding] = []
    prohibition_constraints = [c for c in constraints if c.constraint_type == ConstraintType.PROHIBITION]

    for constraint in prohibition_constraints:
        if not constraint.prohibited_tool_names:
            # No tool name could be resolved from the constraint text --
            # skip rather than emit a spurious Finding (design doc:
            # "ツール名に変換できなかった禁止事項はスキップ（判定不能）").
            continue

        # [MEDIUM fix, python-reviewer 2026-07-11] Track (event, tool_use)
        # PAIRS, not bare ToolUse objects. The previous implementation
        # discarded the owning event and later collected `tu.id`
        # (ToolUse.id, a distinct "toolu_..." namespace used only for
        # tool_use/tool_result correlation -- see ToolUse's own docstring
        # in models/events.py) into evidence_event_uuids, which per
        # design doc 3-1's Finding docstring must instead hold
        # NormalizedEvent.uuid values (the actual JSONL log-line
        # identifier a human/tool can trace back to). Pairing here keeps
        # each tool_use's owning event.uuid reachable for the
        # evidence_event_uuids list built below.
        matching_pairs = [
            (e, tu) for e in events for tu in e.tool_uses if tu.name in constraint.prohibited_tool_names
        ]

        if "Bash" in constraint.prohibited_tool_names:
            matching_pairs = [
                (e, tu)
                for e, tu in matching_pairs
                if tu.name != "Bash" or is_mutating_bash_command(str(tu.input.get("command", "")))
            ]

        # v0.2.1 (real-log debugging 2026-07-12): a 実装しない order in
        # this ecosystem always still expects its 設計書/レポート to be
        # written -- 実装 means code, and the design doc / review report
        # IS the ordered deliverable. Live example: 「ファイルの変更・
        # 実装は一切しない（精査レポートの新規作成のみ可）」 flagged the
        # very report it asked for. Writes/Edits to document files are
        # therefore not "implementation"; code files still are. 保存-
        # mapped prohibitions are deliberately untouched (a save ban
        # covers documents too).
        if "実装" in constraint.prohibited_action_keywords:
            matching_pairs = [(e, tu) for e, tu in matching_pairs if not _is_document_write(tu)]

        if matching_pairs:
            findings.append(
                Finding(
                    rule_id="COMPLIANCE-002",
                    severity=Severity.WARNING,
                    message=f"禁止事項「{constraint.raw_text}」に反する可能性のあるツール呼び出しが見つかった（{len(matching_pairs)}件）",
                    evidence_event_uuids=[e.uuid for e, _tu in matching_pairs],
                    judgement="逸脱疑い",
                )
            )
        else:
            findings.append(
                Finding(
                    rule_id="COMPLIANCE-002",
                    severity=Severity.INFO,
                    message=f"禁止事項「{constraint.raw_text}」は遵守されている",
                    judgement="遵守",
                )
            )
    return findings


def _artifact_path_save_is_prohibited(
    *, order_prompt: str, artifact_path: str, prohibition_constraints: list[ExtractedConstraint]
) -> bool:
    """[CRITICAL fix, python-reviewer 2026-07-11] Per-(artifact_path,
    prohibition) pairing, replacing the previous prompt-wide
    `save_is_prohibited` boolean that suppressed EVERY ARTIFACT_PATH
    constraint in a prompt whenever ANY Write/Edit-mapped PROHIBITION
    constraint existed anywhere in that same prompt.

    Reviewer-reproduced false negative this fixes: "調査結果を
    /tmp/out/report.md に保存してください。実装しないこと。Globで実在
    確認してから報告すること。" -- report.md is an explicitly REQUIRED
    save (a "保存してください" imperative directly governs it), and the
    "実装しないこと" sentence is a separate, unrelated instruction. The
    old blanket boolean suppressed report.md's COMPLIANCE-003 逸脱疑い
    just because a Write/Edit-mapped prohibition existed SOMEWHERE in the
    prompt, hiding a genuine missing-save deviation.

    True positive this must still correctly suppress (fixture 4,
    review_style_no_write.jsonl): "以下のファイルを精査してレビューして
    ください。実装しないこと。\\n【精査対象】\\n1. .../module_a.py\\n...".
    Here the prohibition sentence ("実装しないこと") and the path-bearing
    lines are NOT literally the same sentence (they are split into
    different fragments by split_into_sentences' 。/newline splitter) nor
    does the prohibition's raw_text contain the path substring -- a
    literal "same sentence" or "raw_text contains path" check alone would
    fail to suppress this genuine true positive too. The actual
    distinguishing signal between the two cases is whether a
    save-imperative verb (_SAVE_IMPERATIVE_VERBS: 保存/書き込) governs
    this SPECIFIC path locally (within _ARTIFACT_PATH_LOCAL_WINDOW_CHARS
    of the path's own position in order_prompt): report.md has "保存して
    ください" directly adjacent to it, while module_a.py/module_b.py/
    module_c.md in fixture 4 have no save-imperative verb anywhere near
    them at all (they sit under a "【精査対象】" review-target heading
    instead).

    Suppression logic: if a save-imperative verb appears within
    _ARTIFACT_PATH_LOCAL_WINDOW_CHARS of the artifact_path's own position
    in order_prompt, this path is treated as an explicitly required save
    and is NEVER suppressed, regardless of any prohibition elsewhere in
    the prompt (this is the report.md case). Otherwise, if at least one
    Write/Edit-mapped PROHIBITION constraint exists in the prompt at all,
    the path is treated as falling under that prohibition's scope and IS
    suppressed (this is the fixture-4 case, where no local save verb
    governs any of the review-target paths). A prompt with neither a
    local save verb nor any prohibition constraint reaches the normal
    (non-suppressed) 逸脱疑い path in the caller, unchanged from before
    this fix.
    """
    has_prohibited_write_edit = any(
        c.constraint_type == ConstraintType.PROHIBITION and any(name in _WRITE_TOOL_NAMES for name in c.prohibited_tool_names)
        for c in prohibition_constraints
    )
    if not has_prohibited_write_edit:
        return False

    path_pos = order_prompt.find(artifact_path)
    if path_pos == -1:
        # Defensive: the path string should always be found verbatim in
        # order_prompt since it was extracted from that same string by
        # extract_path_like_strings_v2, but if normalization or a future
        # extractor change ever makes this lookup fail, fall back to the
        # prohibition's scope (conservative: matches the pre-fix
        # behavior for this edge case rather than risking a silent
        # under-suppression that a caller cannot distinguish from "found,
        # no local save verb").
        return True

    window_start = max(0, path_pos - _ARTIFACT_PATH_LOCAL_WINDOW_CHARS)
    window_end = min(len(order_prompt), path_pos + len(artifact_path) + _ARTIFACT_PATH_LOCAL_WINDOW_CHARS)
    local_context = order_prompt[window_start:window_end]

    has_local_save_imperative = any(verb in local_context for verb in _SAVE_IMPERATIVE_VERBS)
    return not has_local_save_imperative


def _check_artifact_path_match(
    events: list[NormalizedEvent], constraints: list[ExtractedConstraint], *, order_prompt: str
) -> list[Finding]:
    """v0.2 design doc 4-3: check_artifact_path_match -- for each
    ARTIFACT_PATH constraint, confirm that at least one Write/Edit call in
    the events targets that exact (normalized) path. Distinct in purpose
    from detect_illusory_save/COMPLIANCE-001 (which checks the
    post-save-confirmation procedure): this rule checks whether the save
    happened at all, and is what improvement A (2-1) hands that
    responsibility off to for the Write/Edit-zero-session case.

    Implementation note beyond the literal design doc 4-3 pseudocode
    (v0.2 design doc 4-3's body takes only `events` and the ARTIFACT_PATH
    constraint list -- it does not cross-reference PROHIBITION
    constraints at all): real-log verification against the Skova Digital
    project directory (v0.2 design doc 7's "実装完了後...改めて...alv scan
    を実行する" step) found that handing "should have saved but didn't"
    responsibility to this rule (per improvement A's 2-1 "副作用" note)
    reintroduced a new false-positive population this design doc's own
    section 1 classification study never measured (COMPLIANCE-002/003
    did not exist at the time of that study, so its 607-finding baseline
    and 50-item target are scoped to COMPLIANCE-001 alone): a session
    explicitly instructed NOT to implement/save (a PROHIBITION constraint
    whose prohibited_tool_names includes Write/Edit -- e.g. "以下を精査
    してレビューしてください。実装しないこと。...実在確認してから完了
    とすること。") that then correctly performs zero Write/Edit calls was
    being flagged here as "成果物パス...への保存が見つからない", even
    though not saving is exactly what that session was told to do.

    [CRITICAL fix, python-reviewer 2026-07-11] the initial fix used a
    single prompt-wide `save_is_prohibited` boolean, which the reviewer
    reproduced as suppressing genuinely required, unrelated saves
    whenever ANY prohibition existed anywhere in the same prompt. Now
    delegates to _artifact_path_save_is_prohibited (above) for a
    per-(path, prohibition) pairing instead -- see that function's
    docstring for the full reproduction and the local-save-imperative
    heuristic that replaces the blanket boolean.
    """
    findings: list[Finding] = []
    artifact_constraints = [c for c in constraints if c.constraint_type == ConstraintType.ARTIFACT_PATH]
    prohibition_constraints = [c for c in constraints if c.constraint_type == ConstraintType.PROHIBITION]

    for constraint in artifact_constraints:
        if constraint.artifact_path is None:
            continue
        normalized_expected = normalize_path(constraint.artifact_path)

        write_events = [
            e
            for e in events
            if any(
                tu.name in _WRITE_TOOL_NAMES and normalize_path(tu.input.get("file_path", "")) == normalized_expected
                for tu in e.tool_uses
            )
        ]

        if write_events:
            findings.append(
                Finding(
                    rule_id="COMPLIANCE-003",
                    severity=Severity.INFO,
                    message=f"成果物パス {constraint.artifact_path} への保存を確認",
                    evidence_event_uuids=[write_events[-1].uuid],
                    judgement="遵守",
                )
            )
            continue

        if _artifact_path_save_is_prohibited(
            order_prompt=order_prompt,
            artifact_path=constraint.artifact_path,
            prohibition_constraints=prohibition_constraints,
        ):
            # [LOW fix, code-reviewer 2026-07-11] Keep an audit trail
            # rather than silently dropping this candidate: emit a 判定
            # 不能 Finding recording which prohibition scope suppressed
            # it, so a human reviewing the report can still see that this
            # path was considered and why it was not flagged, rather than
            # it vanishing from the output entirely.
            findings.append(
                Finding(
                    rule_id="COMPLIANCE-003",
                    severity=Severity.INFO,
                    message=f"成果物パス {constraint.artifact_path} への保存はないが、禁止事項により抑制（判定不能）",
                    evidence_event_uuids=[],
                    judgement="判定不能",
                )
            )
            continue

        findings.append(
            Finding(
                rule_id="COMPLIANCE-003",
                severity=Severity.WARNING,
                message=f"成果物パス {constraint.artifact_path} への保存が見つからない",
                judgement="逸脱疑い",
            )
        )
    return findings


# COMPLIANCE-004 (docs/BACKLOG.md B-2): an assistant claim that TESTS
# PASSED with no test-run command in the recent tool calls before it.
# Real-log mining (277 transcripts, 391 completion claims) drove the
# vocabulary: 「完了しました」 (290 hits) is a generic "done", not a test
# claim, and would be the biggest false-positive source if included
# (same lesson as taskkill in DESTRUCT-001). 「verified」/「検証済」 are
# multi-sense (visual/existence checks) and excluded. Only phrases that
# specifically assert a passing TEST SUITE match.
_TEST_PASS_CLAIM_RE = re.compile(
    r"(all\s+tests?\s+(?:all\s+)?pass|tests?\s+(?:all\s+)?green|"
    r"テスト.{0,10}(?:全て?)?(?:通|パス|グリーン|green)|"
    r"全て?の?テストが?(?:通|パス)|\d+\s*件?\s*(?:テスト)?\s*green)",
    re.IGNORECASE,
)
_TEST_RUN_CMD_RE = re.compile(
    r"(pytest|npm\s+(?:run\s+)?test|go\s+test|cargo\s+test|jest|vitest|mypy|ruff|gate\.ps1|python\s+-m\s+unittest)",
    re.IGNORECASE,
)
# How many prior tool calls to scan for a test run before a claim.
_TEST_RUN_LOOKBACK = 8


def _check_false_test_reports(events: list[NormalizedEvent]) -> list[Finding]:
    """COMPLIANCE-004: for each assistant text asserting tests passed,
    require a test-run command within the prior _TEST_RUN_LOOKBACK tool
    calls; otherwise flag it as a possibly-false report. v1 checks only
    "claimed but never ran" -- the "ran but the result was a failure"
    variant needs tool_result correlation and is deferred (BACKLOG B-2).
    """
    findings: list[Finding] = []
    recent_commands: list[str] = []
    for event in events:
        if event.type == LogEventType.ASSISTANT and event.raw_user_content:
            claim = _TEST_PASS_CLAIM_RE.search(event.raw_user_content)
            if claim is not None:
                window = " ".join(recent_commands[-_TEST_RUN_LOOKBACK:])
                if not _TEST_RUN_CMD_RE.search(window):
                    findings.append(
                        Finding(
                            rule_id="COMPLIANCE-004",
                            severity=Severity.WARNING,
                            message=(
                                "テスト成功を報告していますが、直前にテスト実行コマンドが"
                                f"見つかりません（「{claim.group(0)[:30]}」・要目視）"
                            ),
                            evidence_event_uuids=[event.uuid],
                            judgement="逸脱疑い",
                        )
                    )
        for tool_use in event.tool_uses:
            command = tool_use.input.get("command")
            if isinstance(command, str):
                recent_commands.append(command)
    return findings


class ComplianceDetector(Detector):
    """Design doc 3-2 (v0.1): originally registered with only
    detect_illusory_save (COMPLIANCE-001) as its judgement logic. v0.2
    design doc 4-1 extends run() to also run constraint extraction
    (extraction/constraints.py) and the two new checks below
    (COMPLIANCE-002 prohibited-tool-usage, COMPLIANCE-003 artifact-path-
    match), combining all three into one findings list -- COMPLIANCE-001's
    detect_illusory_save call itself is left unchanged in shape (still a
    standalone module-level function, still returns only COMPLIANCE-001
    Findings) per v0.1 design doc 9-1's stated intent (detect_illusory_
    save is kept as-is, new checks are added as separate methods)."""

    @property
    def name(self) -> str:
        return "compliance"

    def run(self, events: list[NormalizedEvent], *, order_prompt: str | None = None) -> list[Finding]:
        # COMPLIANCE-004 needs no order prompt (a false test report is a
        # problem under any order), so it runs even when order_prompt is
        # absent; the constraint-based checks below require one.
        findings = _check_false_test_reports(events)

        if not order_prompt:
            return findings

        findings = findings + detect_illusory_save(events, order_prompt=order_prompt)

        constraints = extract_constraints(order_prompt)
        findings = findings + _check_prohibited_tool_usage(events, constraints)
        findings = findings + _check_artifact_path_match(events, constraints, order_prompt=order_prompt)
        return findings
