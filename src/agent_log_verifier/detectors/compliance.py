"""Compliance detector: illusory-save (artifact confirmation) detection.

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 4-1 (detect_illusory_save pseudocode) and section 4-1-1
(normalize_path). This is the only judgement logic ComplianceDetector
carries in v0.1 (design doc 3-2).
"""

from __future__ import annotations

import re
from typing import Any, Optional

from agent_log_verifier.detectors.base import Detector, Finding, Severity
from agent_log_verifier.models.events import NormalizedEvent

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

# Path-like string extraction: an absolute path (Windows drive-letter form
# or POSIX form) ending in a file extension. Design doc 4-1 step 2 example:
# F:\dev\skova-digital\.company\engineering\projects\....md
#
# UNC paths (\\server\share\...) are explicitly out of scope for v0.1
# (python-reviewer MEDIUM finding): this pattern only recognizes a
# drive-letter prefix (X:\) or a POSIX-style leading slash, not a
# leading `\\`. An order prompt referencing a UNC path would simply not
# match here and would fall into the "no paths extracted" branch of
# detect_illusory_save (judgement="判定不能"), which is an acceptable v0.1
# outcome rather than a silent false match. Adding UNC support (matching
# `\\\\[^\s、。]+\.[A-Za-z0-9]+` and threading it through normalize_path)
# is deferred until real order prompts are found to reference UNC paths.
_PATH_LIKE_PATTERN = re.compile(
    r"(?:[A-Za-z]:\\[^\s、。]+\.[A-Za-z0-9]+|/[^\s、。]+\.[A-Za-z0-9]+)"
)

_CONFIRMING_TOOL_NAMES = ("Glob", "Read")
_WRITE_TOOL_NAMES = ("Write", "Edit")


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
    handled by this normalizer or by _PATH_LIKE_PATTERN's extraction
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


def extract_path_like_strings(order_prompt: str) -> list[str]:
    """Design doc 4-1 step 2: extract path-like strings (absolute paths
    with a file extension) from the order prompt."""
    return _PATH_LIKE_PATTERN.findall(order_prompt)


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
    list[Finding]. Implements the 5-step pseudocode verbatim.
    """
    confirmation_required = any(keyword in order_prompt for keyword in _CONFIRMATION_KEYWORDS)
    if not confirmation_required:
        return []

    expected_paths = extract_path_like_strings(order_prompt)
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


class ComplianceDetector(Detector):
    """Design doc 3-2: registered in v0.1 with only detect_illusory_save
    as its judgement logic (禁止ツール使用検出・成果物パス照合はv0.2で追加)."""

    @property
    def name(self) -> str:
        return "compliance"

    def run(self, events: list[NormalizedEvent], *, order_prompt: Optional[str] = None) -> list[Finding]:
        if not order_prompt:
            return []
        return detect_illusory_save(events, order_prompt=order_prompt)
