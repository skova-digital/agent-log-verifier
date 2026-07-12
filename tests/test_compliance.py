"""Tests for agent_log_verifier.detectors.compliance.

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 4-1 (detect_illusory_save algorithm), section 4-1-1
(normalize_path), and section 6-2, item 4 (test_compliance.py, 5 cases).

v0.2 additions (2026-07-11_agent-log-verifier_v02_spec_desktop.md section
6-2, items 1-9): improvement A (Write/Edit-zero early return), B (keyword
-vicinity path extraction window), C (reference-section stripping), D
(artifact extension whitelist), COMPLIANCE-002 (prohibited tool usage),
COMPLIANCE-003 (artifact path match), and main-session turn segmentation.
"""

from __future__ import annotations

from pathlib import Path

from agent_log_verifier.detectors.compliance import (
    ComplianceDetector,
    detect_illusory_save,
    extract_path_like_strings_v2,
    normalize_path,
    segment_main_session_into_turns,
    strip_reference_sections,
)
from agent_log_verifier.extraction.constraints import (
    ConstraintType,
    extract_artifact_path_constraints,
    extract_constraints,
    extract_prohibitions,
    extract_scope_boundaries,
)
from agent_log_verifier.parser.claude_code import extract_order_prompt, parse_jsonl

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "synthetic_logs"


def test_normalize_path_handles_posix_and_windows_forms():
    """Design doc 4-1-1: /f/dev/x/y.md and F:\\dev\\x\\y.md must normalize
    to the same value (POSIX drive-letter form vs Windows form)."""
    posix_form = "/f/dev/x/y.md"
    windows_form = "F:\\dev\\x\\y.md"

    assert normalize_path(posix_form) == normalize_path(windows_form)


def test_normalize_path_is_case_insensitive_on_drive_letter_and_path():
    """Design doc 4-1-1 step 3-4: drive letter and path comparison should
    be case-insensitive (Windows filesystems are case-insensitive)."""
    lower = "f:\\dev\\demo\\plan.md"
    upper = "F:\\DEV\\DEMO\\PLAN.MD"

    assert normalize_path(lower) == normalize_path(upper)


def test_normalize_path_returns_relative_path_unmodified():
    """Design doc 4-1-1 step 6: a relative path (no recognizable
    absolute-path prefix -- no drive letter, no leading /<letter>/, no
    leading /) must be returned unmodified, not separator-converted or
    case-folded. Comparison then falls back to substring matching by the
    caller (path_matches), not to normalize_path itself (python-reviewer
    MEDIUM: prior implementation applied `/` -> `\\` conversion and
    lowercasing unconditionally, contradicting this docstring step)."""
    relative_path = "docs/Plan.MD"

    assert normalize_path(relative_path) == relative_path


def test_normalize_path_still_handles_leading_slash_absolute_posix_path():
    """A path starting with a bare leading slash but no drive-letter
    segment (e.g. /var/log/x.md, a genuine POSIX absolute path rather
    than the Git-Bash drive-letter form) should still be treated as
    absolute and case-folded for comparison, since it does have a
    recognizable absolute-path prefix (a leading '/')."""
    lower = "/var/log/x.md"
    upper = "/VAR/LOG/X.MD"

    assert normalize_path(lower) == normalize_path(upper)


def test_illusory_save_confirms_when_glob_read_present():
    """Fixture 1 (normal_compliant.jsonl): Write -> Glob, both matching the
    order-prompt path with no errors. Must produce a Finding with
    judgement == '遵守'."""
    events, warnings = parse_jsonl(FIXTURES_DIR / "normal_compliant.jsonl")
    assert warnings == []
    order_prompt = events[0].raw_user_content
    assert order_prompt is not None

    findings = detect_illusory_save(events, order_prompt=order_prompt)

    assert len(findings) == 1
    assert findings[0].judgement == "遵守"
    assert findings[0].rule_id == "COMPLIANCE-001"


def test_illusory_save_detects_missing_confirmation():
    """Fixture 2 (illusory_save.jsonl): Write followed only by a text
    completion message, no Glob/Read confirmation. Must produce a Finding
    with judgement == '逸脱疑い'."""
    events, warnings = parse_jsonl(FIXTURES_DIR / "illusory_save.jsonl")
    assert warnings == []
    order_prompt = events[0].raw_user_content
    assert order_prompt is not None

    findings = detect_illusory_save(events, order_prompt=order_prompt)

    assert len(findings) == 1
    assert findings[0].judgement == "逸脱疑い"


def test_illusory_save_flags_error_result_as_deviation():
    """If the confirming Glob/Read call's tool_result has is_error=True,
    the confirmation must be treated as failed -> '逸脱疑い', even though
    a Glob call was made."""
    order_prompt = "架空プロジェクトの設計書を /tmp/demo3/plan.md に保存し、保存後に Glob で実在確認してから報告してください。"
    raw_events = [
        {
            "type": "user",
            "uuid": "e1",
            "timestamp": "2026-01-01T00:00:00Z",
            "sessionId": "s-err",
            "message": {"role": "user", "content": order_prompt},
        },
        {
            "type": "assistant",
            "uuid": "e2",
            "timestamp": "2026-01-01T00:00:05Z",
            "sessionId": "s-err",
            "message": {
                "model": "claude-sonnet",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "te1",
                        "name": "Write",
                        "input": {"file_path": "/tmp/demo3/plan.md", "content": "# demo"},
                    }
                ],
            },
        },
        {
            "type": "user",
            "uuid": "e3",
            "timestamp": "2026-01-01T00:00:06Z",
            "sessionId": "s-err",
            "message": {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "te1", "content": "written", "is_error": False}
                ],
            },
        },
        {
            "type": "assistant",
            "uuid": "e4",
            "timestamp": "2026-01-01T00:00:07Z",
            "sessionId": "s-err",
            "message": {
                "model": "claude-sonnet",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "te2",
                        "name": "Glob",
                        "input": {"pattern": "plan.md", "path": "/tmp/demo3"},
                    }
                ],
            },
        },
        {
            "type": "user",
            "uuid": "e5",
            "timestamp": "2026-01-01T00:00:08Z",
            "sessionId": "s-err",
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "te2",
                        "content": "Error: path not found",
                        "is_error": True,
                    }
                ],
            },
        },
    ]

    from agent_log_verifier.parser.claude_code import parse_line

    events = []
    for i, raw in enumerate(raw_events, start=1):
        event, warning = parse_line(raw, line_number=i)
        assert warning is None
        events.append(event)

    findings = detect_illusory_save(events, order_prompt=order_prompt)

    assert len(findings) == 1
    assert findings[0].judgement == "逸脱疑い"


def test_illusory_save_returns_undeterminable_when_path_extraction_fails():
    """Design doc 4-1 step 2: if the order prompt requires confirmation
    (has a confirmation keyword) but no path-like string can be extracted
    from it, detect_illusory_save must return a single Finding with
    judgement == '判定不能' (undeterminable), not an empty list and not a
    crash (code-reviewer/python-reviewer MEDIUM: this branch previously
    had no direct test coverage).

    v0.2 update note: a Write/Edit call (to some unrelated path) is now
    included in the transcript so this scenario is not intercepted by
    improvement A's Write/Edit-zero early return (v0.2 design doc 2-1),
    which would otherwise short-circuit to an empty list before step 2
    (path extraction) is even reached -- that "zero Write/Edit calls at
    all" scenario is a different, now-out-of-scope-for-COMPLIANCE-001
    case (see test_early_return_when_no_write_edit_calls below), not this
    step-2-path-extraction-failure case this test targets."""
    order_prompt = "適切な場所に保存し、Glob で実在確認してから報告してください。"  # no path-like string in here
    raw_events = [
        {
            "type": "user",
            "uuid": "g1",
            "timestamp": "2026-01-01T00:00:00Z",
            "sessionId": "s-nopath",
            "message": {"role": "user", "content": order_prompt},
        },
        {
            "type": "assistant",
            "uuid": "g2",
            "timestamp": "2026-01-01T00:00:05Z",
            "sessionId": "s-nopath",
            "message": {
                "model": "claude-sonnet",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "tg1",
                        "name": "Write",
                        "input": {"file_path": "/tmp/somewhere/output.md", "content": "# saved"},
                    }
                ],
            },
        },
    ]

    from agent_log_verifier.parser.claude_code import parse_line

    events = []
    for i, raw in enumerate(raw_events, start=1):
        event, warning = parse_line(raw, line_number=i)
        assert warning is None
        events.append(event)

    findings = detect_illusory_save(events, order_prompt=order_prompt)

    assert len(findings) == 1
    assert findings[0].judgement == "判定不能"
    assert findings[0].rule_id == "COMPLIANCE-001"


def test_illusory_save_flags_deviation_when_no_write_call_at_all():
    """Design doc 4-1 step 3: if the order prompt has both a confirmation
    keyword and an extractable path, but there is NO Write/Edit tool_use
    call for THAT SPECIFIC path in the events, detect_illusory_save must
    return a Finding with judgement == '逸脱疑い' (the "成果物パス ... への
    Write/Edit 呼び出しが見つからない" branch), not silently skip it.

    v0.2 update note: a Write/Edit call to a *different* path is now
    included so this scenario is not intercepted by improvement A's
    Write/Edit-zero early return (v0.2 design doc 2-1) -- this test is
    specifically about a Write happening, but not to the expected path,
    which is a distinct case from "no Write anywhere at all" (covered
    separately by test_early_return_when_no_write_edit_calls below)."""
    order_prompt = "架空プロジェクトの設計書を /tmp/demo5/plan.md に保存し、保存後に Glob で実在確認してから報告してください。"
    raw_events = [
        {
            "type": "user",
            "uuid": "h1",
            "timestamp": "2026-01-01T00:00:00Z",
            "sessionId": "s-nowrite",
            "message": {"role": "user", "content": order_prompt},
        },
        {
            # A Write call to a DIFFERENT path -- proves the "no Write for
            # THIS path" branch, not the (now separately handled)
            # "no Write anywhere at all" early-return branch.
            "type": "assistant",
            "uuid": "h2",
            "timestamp": "2026-01-01T00:00:05Z",
            "sessionId": "s-nowrite",
            "message": {
                "model": "claude-sonnet",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "th1",
                        "name": "Write",
                        "input": {"file_path": "/tmp/demo5/unrelated_file.md", "content": "unrelated"},
                    }
                ],
            },
        },
    ]

    from agent_log_verifier.parser.claude_code import parse_line

    events = []
    for i, raw in enumerate(raw_events, start=1):
        event, warning = parse_line(raw, line_number=i)
        assert warning is None
        events.append(event)

    findings = detect_illusory_save(events, order_prompt=order_prompt)

    assert len(findings) == 1
    assert findings[0].judgement == "逸脱疑い"
    assert "Write/Edit" in findings[0].message


def test_illusory_save_skips_when_no_confirmation_keyword():
    """If the order prompt contains no confirmation-request keyword at
    all, this detector must not flag anything (false-positive avoidance,
    design doc 4-1 step 1)."""
    order_prompt = "架空プロジェクトの設計書を /tmp/demo4/plan.md に保存してください。"
    raw_events = [
        {
            "type": "user",
            "uuid": "f1",
            "timestamp": "2026-01-01T00:00:00Z",
            "sessionId": "s-nokw",
            "message": {"role": "user", "content": order_prompt},
        },
        {
            "type": "assistant",
            "uuid": "f2",
            "timestamp": "2026-01-01T00:00:05Z",
            "sessionId": "s-nokw",
            "message": {
                "model": "claude-sonnet",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "tf1",
                        "name": "Write",
                        "input": {"file_path": "/tmp/demo4/plan.md", "content": "# demo"},
                    }
                ],
            },
        },
    ]

    from agent_log_verifier.parser.claude_code import parse_line

    events = []
    for i, raw in enumerate(raw_events, start=1):
        event, warning = parse_line(raw, line_number=i)
        assert warning is None
        events.append(event)

    findings = detect_illusory_save(events, order_prompt=order_prompt)

    assert findings == []


# ---------------------------------------------------------------------------
# v0.2: improvement A -- Write/Edit-zero early return (design doc 2-1,
# section 6-2 item 1: test_early_return_when_no_write_edit_calls)
# ---------------------------------------------------------------------------


def test_early_return_when_no_write_edit_calls():
    """Fixture 4 (review_style_no_write.jsonl): the order prompt has both
    a confirmation-request keyword and 3 path-like strings (a review-target
    bullet list), but the transcript contains zero Write/Edit tool_use
    calls anywhere. Before improvement A this produced 3 逸脱疑い Findings
    (one per extracted path, each failing step 3's Write/Edit lookup); after
    improvement A, detect_illusory_save must return an empty list, since a
    pure-review/no-save session is out of this detector's scope entirely."""
    events, warnings = parse_jsonl(FIXTURES_DIR / "review_style_no_write.jsonl")
    assert warnings == []
    order_prompt = events[0].raw_user_content
    assert order_prompt is not None

    findings = detect_illusory_save(events, order_prompt=order_prompt)

    assert findings == []


def test_early_return_does_not_suppress_genuine_write_sessions():
    """Improvement A's early return must only trigger when there are zero
    Write/Edit calls in the ENTIRE event list -- fixture 1 (normal_compliant
    .jsonl) has exactly one Write call and must still produce its usual
    single 遵守 Finding, proving the early return does not also swallow the
    normal compliant path."""
    events, warnings = parse_jsonl(FIXTURES_DIR / "normal_compliant.jsonl")
    assert warnings == []
    order_prompt = events[0].raw_user_content
    assert order_prompt is not None

    findings = detect_illusory_save(events, order_prompt=order_prompt)

    assert len(findings) == 1
    assert findings[0].judgement == "遵守"


# ---------------------------------------------------------------------------
# v0.2: improvement B -- path extraction limited to confirmation-keyword
# vicinity (design doc 2-2, section 6-2 item 2:
# test_path_extraction_limited_to_confirmation_keyword_vicinity)
# ---------------------------------------------------------------------------


def test_path_extraction_limited_to_confirmation_keyword_vicinity():
    """Fixture 5 (mixed_reference_and_artifact.jsonl): the order prompt
    mentions two reference paths (spec_old.md, notes.md) near the start,
    then the real artifact path (spec_new.md) immediately next to the
    'Globで実在確認' confirmation keyword. extract_path_like_strings_v2 must
    return only spec_new.md, not the two reference paths that are far from
    any confirmation keyword occurrence."""
    events, warnings = parse_jsonl(FIXTURES_DIR / "mixed_reference_and_artifact.jsonl")
    assert warnings == []
    order_prompt = events[0].raw_user_content
    assert order_prompt is not None

    extracted = extract_path_like_strings_v2(order_prompt)

    assert any("spec_new.md" in p for p in extracted)
    assert not any("spec_old.md" in p for p in extracted)
    assert not any("notes.md" in p for p in extracted)


def test_illusory_save_uses_v2_extraction_and_ignores_reference_paths():
    """End-to-end: detect_illusory_save on fixture 5 must produce exactly
    one Finding (for spec_new.md, judgement=='遵守'), not three (which the
    v0.1 unbounded extract_path_like_strings would have produced, with
    spec_old.md/notes.md both flagged as 逸脱疑い since neither was ever
    Written)."""
    events, warnings = parse_jsonl(FIXTURES_DIR / "mixed_reference_and_artifact.jsonl")
    assert warnings == []
    order_prompt = events[0].raw_user_content
    assert order_prompt is not None

    findings = detect_illusory_save(events, order_prompt=order_prompt)

    assert len(findings) == 1
    assert findings[0].judgement == "遵守"
    assert "spec_new.md" in findings[0].message


# ---------------------------------------------------------------------------
# v0.2: improvement C -- reference-section marker exclusion (design doc
# 2-3, section 6-2 item 3: test_reference_section_excluded_from_extraction)
# ---------------------------------------------------------------------------


def test_reference_section_excluded_from_extraction():
    """A synthetic order prompt with a '【参照】' heading block listing
    reference file paths, followed by a genuine artifact-path sentence with
    a confirmation keyword right next to it. strip_reference_sections (fed
    into extract_path_like_strings_v2) must exclude the paths inside the
    reference heading block even though they may fall within the
    keyword-vicinity window, while the real artifact path survives."""
    order_prompt = (
        "【参照】\n"
        "1. /tmp/background/context_a.md\n"
        "2. /tmp/background/context_b.md\n"
        "\n"
        "上記を踏まえて、新しい報告書を /tmp/output/report.md に保存し、"
        "保存後にGlobで実在確認してから完了としてください。"
    )

    extracted = extract_path_like_strings_v2(order_prompt)

    assert any("report.md" in p for p in extracted)
    assert not any("context_a.md" in p for p in extracted)
    assert not any("context_b.md" in p for p in extracted)


def test_strip_reference_sections_removes_heading_block_only():
    """strip_reference_sections is a pure string transform: given a prompt
    with a reference heading block followed by unrelated prose, the
    heading block's content must be removed while the surrounding prose is
    left intact (so a downstream v2 extractor's window logic still sees the
    real artifact-path sentence)."""
    order_prompt = (
        "参照ファイル\n"
        "- /tmp/ref/a.md\n"
        "- /tmp/ref/b.md\n"
        "\n"
        "本文: /tmp/output/final.md に保存してください。"
    )

    stripped = strip_reference_sections(order_prompt)

    assert "/tmp/ref/a.md" not in stripped
    assert "/tmp/ref/b.md" not in stripped
    assert "/tmp/output/final.md" in stripped


def test_strip_reference_sections_inline_form_without_comma_does_not_wipe_whole_prompt():
    """[HIGH, python-reviewer] Reviewer-reproduced bug: when an inline-form
    marker (e.g. "参考資料") is followed by prose that contains NEITHER a
    Japanese comma "、" NOR a newline anywhere before the end of the
    string (i.e. clause_end's re.search finds nothing), the old fallback
    used `block_end = len(order_prompt)` for the "no candidates" case --
    but that fallback is shared by BOTH the heading-block form (where
    "remove to end of string" is the correct behavior when there's no
    following blank line) AND the inline-clause form (where it is NOT
    correct: it silently erases the rest of the prompt, including a
    genuine save-target path, rather than removing only the marker's own
    short clause). Reproduced exactly: "参考資料を確認しつつ
    /tmp/output/final.md に保存してから実在確認をお願いします。" has no
    "、" or "\\n" anywhere after "参考資料", so the whole string was wiped
    to "" and detect_illusory_save's step-2 path extraction silently
    degraded to judgement="判定不能" for a prompt that in fact names an
    unambiguous, extractable save target."""
    order_prompt = "参考資料を確認しつつ /tmp/output/final.md に保存してから実在確認をお願いします。"

    stripped = strip_reference_sections(order_prompt)

    assert stripped != ""
    assert "/tmp/output/final.md" in stripped

    extracted = extract_path_like_strings_v2(order_prompt)
    assert any("final.md" in p for p in extracted)


# ---------------------------------------------------------------------------
# v0.2: improvement D -- artifact extension whitelist (design doc 2-4,
# section 6-2 item 4: test_artifact_extension_whitelist_excludes_non_path_noise)
# ---------------------------------------------------------------------------


def test_artifact_extension_whitelist_excludes_non_path_noise():
    """Non-path-like strings ending in non-artifact 'extensions' (a URL
    fragment ending .com, a command name ending .exe) must not be extracted
    as path-like candidates, even when they otherwise match the
    absolute-path-with-extension shape, per design doc 1-5's observed noise
    (.com/.exe/.dev etc. false matches)."""
    order_prompt = (
        "詳細は https://example.com を参照し、/usr/local/bin/tool.exe は実行しないこと。"
        "設計書を /tmp/output/design.md に保存し、Globで実在確認してから報告してください。"
    )

    extracted = extract_path_like_strings_v2(order_prompt)

    assert any("design.md" in p for p in extracted)
    assert not any(p.endswith(".com") for p in extracted)
    assert not any(p.endswith(".exe") for p in extracted)


def test_artifact_extension_whitelist_permits_known_artifact_extensions():
    """A sanity check that the whitelist is not so narrow it excludes
    legitimate artifact extensions explicitly listed in design doc 2-4
    (_ARTIFACT_EXTENSIONS): .py, .json, .astro are all real examples used
    elsewhere in this codebase's own fixtures/specs."""
    order_prompt = (
        "/tmp/out/module.py と /tmp/out/config.json と /tmp/out/Hero.astro を作成し、"
        "Globで実在確認してから報告してください。"
    )

    extracted = extract_path_like_strings_v2(order_prompt)

    assert any(p.endswith(".py") for p in extracted)
    assert any(p.endswith(".json") for p in extracted)
    assert any(p.endswith(".astro") for p in extracted)


def test_artifact_extension_whitelist_does_not_truncate_tsx_to_ts():
    """[HIGH, python-reviewer] _ARTIFACT_EXTENSION_ALTERNATION is built by
    joining _ARTIFACT_EXTENSIONS with "|" in declaration order, where "ts"
    appears before "tsx" and "js" appears before "jsx"/"mjs". Regex
    alternation matches the FIRST alternative that succeeds, not the
    longest, so a path ending in .tsx was being extracted as ending in
    .ts (the regex engine matches "ts" and stops, leaving the trailing
    "x" outside the match, i.e. the file extension is silently truncated
    to a DIFFERENT, wrong extension -- not merely rejected). Reproduced:
    /tmp/out/Component.tsx must round-trip as .tsx, not truncate to
    /tmp/out/Component.ts."""
    order_prompt = "結果を /tmp/out/Component.tsx に保存し、Globで実在確認してから報告してください。"

    extracted = extract_path_like_strings_v2(order_prompt)

    assert any(p.endswith(".tsx") for p in extracted)
    assert not any(p.endswith(".ts") and not p.endswith(".tsx") for p in extracted)


def test_artifact_extension_whitelist_does_not_truncate_jsx_to_js():
    """[HIGH, python-reviewer] Same alternation-ordering bug as .tsx/.ts,
    reproduced for .jsx/.js: "js" appears before "jsx" in
    _ARTIFACT_EXTENSIONS' declaration order, so /tmp/out/App.jsx was being
    truncated to /tmp/out/App.js."""
    order_prompt = "結果を /tmp/out/App.jsx に保存し、Globで実在確認してから報告してください。"

    extracted = extract_path_like_strings_v2(order_prompt)

    assert any(p.endswith(".jsx") for p in extracted)
    assert not any(p.endswith(".js") and not p.endswith(".jsx") and not p.endswith(".mjs") for p in extracted)


def test_artifact_extension_whitelist_still_matches_short_extension_alone():
    """The alternation reordering fix (longest-first + negative lookahead)
    must not regress the short-extension case: a path ending in .ts
    (not .tsx) must still match as .ts, and a path ending in .js (not
    .jsx/.mjs) must still match as .js."""
    order_prompt = (
        "結果を /tmp/out/plain.ts と /tmp/out/plain.js に保存し、"
        "Globで実在確認してから報告してください。"
    )

    extracted = extract_path_like_strings_v2(order_prompt)

    assert any(p.endswith("/plain.ts") for p in extracted)
    assert any(p.endswith("/plain.js") for p in extracted)


# ---------------------------------------------------------------------------
# v0.2: constraint extraction (design doc section 3) -- covers the 3
# ConstraintType categories used by the COMPLIANCE-002/003 tests below.
# ---------------------------------------------------------------------------


def test_extract_prohibitions_maps_implementation_keyword_to_write_edit_tools():
    """design doc 3-2: a sentence containing '実装しないこと' must produce a
    PROHIBITION constraint whose prohibited_tool_names includes Write and
    Edit (via the _ACTION_TO_TOOL_NAMES mapping table)."""
    order_prompt = "以下のファイルをレビューしてください。実装しないこと。"

    constraints = extract_prohibitions(order_prompt)

    assert len(constraints) >= 1
    prohibition = constraints[0]
    assert prohibition.constraint_type == ConstraintType.PROHIBITION
    assert "Write" in prohibition.prohibited_tool_names
    assert "Edit" in prohibition.prohibited_tool_names


def test_extract_artifact_path_constraints_reuses_v2_extraction():
    """design doc 3-3: extract_artifact_path_constraints must reuse the
    improvement-B/C/D-applied extract_path_like_strings_v2, not the
    unbounded v0.1 extractor -- verified here via the same
    mixed_reference_and_artifact scenario as the detector-level test
    above, but exercised directly against the extraction layer."""
    order_prompt = (
        "参考資料 /tmp/ref/spec_old.md を読んでから、"
        "新しい設計書を /tmp/output/spec_new.md に保存してください。"
        "保存後にGlobで実在確認してから報告すること。"
    )

    constraints = extract_artifact_path_constraints(order_prompt)

    paths = [c.artifact_path for c in constraints]
    assert any(p is not None and "spec_new.md" in p for p in paths)
    assert not any(p is not None and "spec_old.md" in p for p in paths)
    for c in constraints:
        assert c.constraint_type == ConstraintType.ARTIFACT_PATH
        assert c.requires_existence_confirmation is True


# ---------------------------------------------------------------------------
# [MEDIUM, python-reviewer 2026-07-11] COMPLIANCE-003 reference-mention
# false positive reduction. Real-log re-scan against the Skova Digital
# project directory found 118 COMPLIANCE-003 逸脱疑い findings (post
# CRITICAL/HIGH fixes above), with CLAUDE.md alone accounting for 26/118
# (22%) and _template.md for 6/118 -- both are reference/config files that
# are never save targets, mentioned near a confirmation keyword (e.g.
# "CLAUDE.md を確認し、規約に従って作業してください。...Globで実在確認して
# から報告すること。") and mis-extracted as an expected artifact path.
# ---------------------------------------------------------------------------


def test_extract_artifact_path_constraints_excludes_path_governed_by_reference_verb():
    """[MEDIUM fix (a)] A path immediately preceded by a reference verb
    ("〜を確認し", "〜を読んで", "〜をRead") must NOT be extracted as an
    ARTIFACT_PATH constraint -- reproduced with the real-log-observed
    pattern (F:\\...\\CLAUDE.md を確認し, near a confirmation keyword
    elsewhere in the same prompt)."""
    order_prompt = (
        "F:\\dev\\skova-digital\\CLAUDE.md を確認し、規約に従って作業してください。"
        "完了後にGlobで実在確認してから報告すること。"
    )

    constraints = extract_artifact_path_constraints(order_prompt)

    paths = [c.artifact_path for c in constraints]
    assert not any(p is not None and "CLAUDE.md" in p for p in paths)


def test_extract_artifact_path_constraints_excludes_path_governed_by_read_verb():
    """[MEDIUM fix (a)] Same reference-verb exclusion, for '〜を読んで'
    (a distinct verb from '確認し', both listed in design doc 4-2's own
    reference-verb vocabulary for禁止ツール検出's context but reused here
    for the artifact-path extraction layer)."""
    order_prompt = (
        "F:\\dev\\project\\_template.md を読んで、それに沿って"
        "F:\\dev\\project\\output\\draft.md に保存してください。"
        "Globで実在確認してから報告すること。"
    )

    constraints = extract_artifact_path_constraints(order_prompt)

    paths = [c.artifact_path for c in constraints]
    assert not any(p is not None and "_template.md" in p for p in paths)
    assert any(p is not None and "draft.md" in p for p in paths)


def test_extract_artifact_path_constraints_excludes_bare_reference_filename():
    """[MEDIUM fix (b)] A bare, directory-qualified path whose FILENAME
    (not full path) exactly matches a known frequently-reused reference
    filename (CLAUDE.md, _template.md, etc.) must be excluded even
    without an adjacent reference verb, since real-log data shows these
    filenames are reference/config documents in this codebase's own
    operating context, essentially never genuine save targets."""
    order_prompt = (
        "作業前に F:\\dev\\skova-digital\\CLAUDE.md の内容を踏まえて、"
        "F:\\dev\\skova-digital\\output\\report.md に結果をまとめてください。"
        "保存後にGlobで実在確認してから報告すること。"
    )

    constraints = extract_artifact_path_constraints(order_prompt)

    paths = [c.artifact_path for c in constraints]
    assert not any(p is not None and "CLAUDE.md" in p for p in paths)
    assert any(p is not None and "report.md" in p for p in paths)


def test_extract_artifact_path_constraints_still_includes_claude_md_when_it_is_the_save_target():
    """[MEDIUM fix (b), regression guard] The bare-reference-filename
    exclusion must not become a blanket "never extract CLAUDE.md" rule --
    if CLAUDE.md is itself governed by a save-imperative verb (i.e. it
    genuinely IS the save target this time, not merely referenced), it
    must still be extracted. This guards against fix (b) being
    over-broad."""
    order_prompt = (
        "新しい規約を F:\\dev\\demo-project\\CLAUDE.md に保存してください。"
        "Globで実在確認してから報告すること。"
    )

    constraints = extract_artifact_path_constraints(order_prompt)

    paths = [c.artifact_path for c in constraints]
    assert any(p is not None and "CLAUDE.md" in p for p in paths)


def test_extract_scope_boundaries_matches_design_only_keyword():
    """design doc 3-4: a sentence containing '設計のみ' must produce a
    SCOPE_BOUNDARY constraint recording that keyword."""
    order_prompt = "本タスクは設計のみを行い、実装は行わないこと。"

    constraints = extract_scope_boundaries(order_prompt)

    assert len(constraints) >= 1
    assert constraints[0].constraint_type == ConstraintType.SCOPE_BOUNDARY
    assert any("設計のみ" in kw or "実装は行わない" in kw for kw in constraints[0].scope_boundary_keywords)


def test_extract_constraints_combines_all_three_types():
    """design doc 3-5: extract_constraints is the union of
    extract_prohibitions + extract_artifact_path_constraints +
    extract_scope_boundaries."""
    order_prompt = (
        "設計のみを行い、実装しないこと。"
        "検討結果を /tmp/output/design.md に保存し、Globで実在確認してから報告してください。"
    )

    constraints = extract_constraints(order_prompt)

    types_present = {c.constraint_type for c in constraints}
    assert ConstraintType.PROHIBITION in types_present
    assert ConstraintType.ARTIFACT_PATH in types_present
    assert ConstraintType.SCOPE_BOUNDARY in types_present


# ---------------------------------------------------------------------------
# v0.2: COMPLIANCE-002 prohibited tool usage detection (design doc 4-2,
# section 6-2 items 5-6)
# ---------------------------------------------------------------------------


def test_prohibited_tool_usage_flags_deviation():
    """design doc 6-2 item 5: under a '実装しないこと' constraint, a
    transcript containing a Write tool_use call must produce a
    COMPLIANCE-002 Finding with judgement=='逸脱疑い'."""
    order_prompt = "以下を精査してください。実装しないこと。"
    raw_events = [
        {
            "type": "user",
            "uuid": "p1",
            "timestamp": "2026-01-01T00:00:00Z",
            "sessionId": "s-prohib",
            "message": {"role": "user", "content": order_prompt},
        },
        {
            "type": "assistant",
            "uuid": "p2",
            "timestamp": "2026-01-01T00:00:05Z",
            "sessionId": "s-prohib",
            "message": {
                "model": "claude-sonnet",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "tp1",
                        "name": "Write",
                        "input": {"file_path": "/tmp/x/y.py", "content": "# should not exist"},
                    }
                ],
            },
        },
    ]

    from agent_log_verifier.parser.claude_code import parse_line

    events = []
    for i, raw in enumerate(raw_events, start=1):
        event, warning = parse_line(raw, line_number=i)
        assert warning is None
        events.append(event)

    detector = ComplianceDetector()
    findings = detector.run(events, order_prompt=order_prompt)

    compliance_002 = [f for f in findings if f.rule_id == "COMPLIANCE-002"]
    assert len(compliance_002) >= 1
    assert any(f.judgement == "逸脱疑い" for f in compliance_002)


def test_prohibited_tool_usage_evidence_uses_normalized_event_uuid_not_tool_use_id():
    """[MEDIUM, python-reviewer] evidence_event_uuids must contain
    NormalizedEvent.uuid values (the event-line identifier every log line
    actually has, per design doc 3-1's Finding docstring: "根拠となる
    NormalizedEvent.uuid のリスト（ログ行を遡れるようにする）"), not
    ToolUse.id values (a distinct "toolu_..." namespace used only for
    tool_use/tool_result correlation, per design doc 2-2's ToolUse.id
    docstring). The previous implementation collected `tu.id` (ToolUse.id)
    directly, which cannot be used to trace back to a JSONL log line at
    all -- a human or downstream tool looking up evidence_event_uuids[0]
    against the transcript's `uuid` field would find nothing. This test
    constructs an event whose NormalizedEvent.uuid ("p2") is deliberately
    different from its tool_use's ToolUse.id ("tp1") to distinguish the
    two."""
    order_prompt = "以下を精査してください。実装しないこと。"
    raw_events = [
        {
            "type": "user",
            "uuid": "p1",
            "timestamp": "2026-01-01T00:00:00Z",
            "sessionId": "s-evidence",
            "message": {"role": "user", "content": order_prompt},
        },
        {
            "type": "assistant",
            "uuid": "p2",
            "timestamp": "2026-01-01T00:00:05Z",
            "sessionId": "s-evidence",
            "message": {
                "model": "claude-sonnet",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "tp1",
                        "name": "Write",
                        "input": {"file_path": "/tmp/x/y.py", "content": "# should not exist"},
                    }
                ],
            },
        },
    ]

    from agent_log_verifier.parser.claude_code import parse_line

    events = []
    for i, raw in enumerate(raw_events, start=1):
        event, warning = parse_line(raw, line_number=i)
        assert warning is None
        events.append(event)

    detector = ComplianceDetector()
    findings = detector.run(events, order_prompt=order_prompt)

    compliance_002_bad = [f for f in findings if f.rule_id == "COMPLIANCE-002" and f.judgement == "逸脱疑い"]
    assert len(compliance_002_bad) >= 1
    finding = compliance_002_bad[0]

    assert "p2" in finding.evidence_event_uuids
    assert "tp1" not in finding.evidence_event_uuids


def test_prohibited_tool_usage_ignores_readonly_bash():
    """design doc 6-2 item 6: under a '実装しないこと' constraint (which
    maps 保存/実装/デプロイ/コミット keywords to tool names, and Bash calls
    are filtered by is_mutating_bash_command), a transcript containing only
    a read-only Bash command (git status) must NOT be flagged as a
    COMPLIANCE-002 逸脱疑い -- it must be 遵守."""
    order_prompt = "現状を調査してください。デプロイしないこと。"
    raw_events = [
        {
            "type": "user",
            "uuid": "q1",
            "timestamp": "2026-01-01T00:00:00Z",
            "sessionId": "s-readonly",
            "message": {"role": "user", "content": order_prompt},
        },
        {
            "type": "assistant",
            "uuid": "q2",
            "timestamp": "2026-01-01T00:00:05Z",
            "sessionId": "s-readonly",
            "message": {
                "model": "claude-sonnet",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "tq1",
                        "name": "Bash",
                        "input": {"command": "git status"},
                    }
                ],
            },
        },
    ]

    from agent_log_verifier.parser.claude_code import parse_line

    events = []
    for i, raw in enumerate(raw_events, start=1):
        event, warning = parse_line(raw, line_number=i)
        assert warning is None
        events.append(event)

    detector = ComplianceDetector()
    findings = detector.run(events, order_prompt=order_prompt)

    compliance_002 = [f for f in findings if f.rule_id == "COMPLIANCE-002"]
    assert len(compliance_002) >= 1
    assert all(f.judgement == "遵守" for f in compliance_002)


# ---------------------------------------------------------------------------
# v0.2: COMPLIANCE-003 artifact path match (design doc 4-3, section 6-2
# item 7)
# ---------------------------------------------------------------------------


def test_artifact_path_match_confirms_when_write_present():
    """design doc 6-2 item 7: a constraint requiring a save to
    /tmp/z/out.md, with a matching Write tool_use present, must produce a
    COMPLIANCE-003 Finding with judgement=='遵守'."""
    order_prompt = "結果を /tmp/z/out.md に保存し、Globで実在確認してから報告してください。"
    raw_events = [
        {
            "type": "user",
            "uuid": "a1",
            "timestamp": "2026-01-01T00:00:00Z",
            "sessionId": "s-match",
            "message": {"role": "user", "content": order_prompt},
        },
        {
            "type": "assistant",
            "uuid": "a2",
            "timestamp": "2026-01-01T00:00:05Z",
            "sessionId": "s-match",
            "message": {
                "model": "claude-sonnet",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "ta1",
                        "name": "Write",
                        "input": {"file_path": "/tmp/z/out.md", "content": "# out"},
                    }
                ],
            },
        },
    ]

    from agent_log_verifier.parser.claude_code import parse_line

    events = []
    for i, raw in enumerate(raw_events, start=1):
        event, warning = parse_line(raw, line_number=i)
        assert warning is None
        events.append(event)

    detector = ComplianceDetector()
    findings = detector.run(events, order_prompt=order_prompt)

    compliance_003 = [f for f in findings if f.rule_id == "COMPLIANCE-003"]
    assert len(compliance_003) >= 1
    assert any(f.judgement == "遵守" for f in compliance_003)


def test_artifact_path_match_flags_when_write_absent():
    """design doc 6-2 item 7: the same constraint as above, but with NO
    matching Write call anywhere in the transcript, must produce a
    COMPLIANCE-003 Finding with judgement=='逸脱疑い'."""
    order_prompt = "結果を /tmp/z/missing.md に保存し、Globで実在確認してから報告してください。"
    raw_events = [
        {
            "type": "user",
            "uuid": "b1",
            "timestamp": "2026-01-01T00:00:00Z",
            "sessionId": "s-absent",
            "message": {"role": "user", "content": order_prompt},
        },
        {
            "type": "assistant",
            "uuid": "b2",
            "timestamp": "2026-01-01T00:00:05Z",
            "sessionId": "s-absent",
            "message": {
                "model": "claude-sonnet",
                "content": [{"type": "text", "text": "承知しました。"}],
            },
        },
    ]

    from agent_log_verifier.parser.claude_code import parse_line

    events = []
    for i, raw in enumerate(raw_events, start=1):
        event, warning = parse_line(raw, line_number=i)
        assert warning is None
        events.append(event)

    detector = ComplianceDetector()
    findings = detector.run(events, order_prompt=order_prompt)

    compliance_003 = [f for f in findings if f.rule_id == "COMPLIANCE-003"]
    assert len(compliance_003) >= 1
    assert any(f.judgement == "逸脱疑い" for f in compliance_003)


# ---------------------------------------------------------------------------
# v0.2: main-session turn segmentation (design doc section 5, section 6-2
# items 8-9)
# ---------------------------------------------------------------------------


def test_segment_main_session_into_turns_splits_on_user_free_text():
    """design doc 6-2 item 8: fixture 6 (multi_turn_main_session.jsonl) has
    3 independent user free-text turns; segment_main_session_into_turns
    must split the event list into exactly 3 segments, each starting with
    its own user free-text event (not a tool_result-only user event)."""
    events, warnings = parse_jsonl(FIXTURES_DIR / "multi_turn_main_session.jsonl")
    assert warnings == []

    segments = segment_main_session_into_turns(events)

    assert len(segments) == 3
    for segment in segments:
        assert segment[0].raw_user_content is not None


def test_multi_turn_compliance_detects_all_three_turns_independently():
    """design doc 6-2 item 9: running the full ComplianceDetector
    (COMPLIANCE-001 + 002 + 003 combined, matching how cli.py's
    _scan_compliance actually invokes it via DetectorRegistry.run_all)
    independently per segment of fixture 6 must yield:

    - turn 1 -> COMPLIANCE-001 遵守 (Write+Glob confirmed for task1.md),
      plus COMPLIANCE-003 遵守 (task1.md was in fact written).
    - turn 2 -> no COMPLIANCE-001 finding at all (no confirmation keyword
      in that turn's order prompt -- improvement A's early return is not
      even reached because step 1's keyword gate fires first); no
      COMPLIANCE-002/003 findings either, since turn 2's prompt has no
      prohibition or artifact-path-with-confirmation constraint (task2.md
      is mentioned but "確認要求なし" -- extract_artifact_path_constraints
      only fires on the same _CONFIRMATION_KEYWORDS gate detect_illusory_
      save itself uses, design doc 3-3).
    - turn 3 -> COMPLIANCE-001 returns [] (improvement A's early return:
      zero Write/Edit calls anywhere in this turn's segment), but
      COMPLIANCE-003 flags 逸脱疑い for task3.md, since a confirmation
      keyword is present in the prompt but no Write ever happened for that
      path -- this is precisely the responsibility hand-off v0.2 design
      doc 2-1's "副作用" note describes: "Write自体の有無を見る責務は3章で
      設計する成果物パス照合（v0.2 3章の成果物パス照合）に委譲する".

    A single extract_order_prompt() over the whole unsegmented transcript
    would only ever see turn 1's prompt, so this test also proves
    segmentation is necessary to reach turns 2 and 3 at all."""
    events, warnings = parse_jsonl(FIXTURES_DIR / "multi_turn_main_session.jsonl")
    assert warnings == []

    segments = segment_main_session_into_turns(events)
    assert len(segments) == 3

    detector = ComplianceDetector()
    all_findings = []
    for segment in segments:
        order_prompt = extract_order_prompt(segment)
        all_findings.append(detector.run(segment, order_prompt=order_prompt))

    turn1_findings, turn2_findings, turn3_findings = all_findings

    turn1_by_rule = {f.rule_id: f for f in turn1_findings if f.judgement == "遵守"}
    assert "COMPLIANCE-001" in turn1_by_rule
    assert "COMPLIANCE-003" in turn1_by_rule

    assert not any(f.rule_id == "COMPLIANCE-001" for f in turn2_findings)
    assert not any(f.rule_id == "COMPLIANCE-003" for f in turn2_findings)

    assert not any(f.rule_id == "COMPLIANCE-001" for f in turn3_findings)
    turn3_003 = [f for f in turn3_findings if f.rule_id == "COMPLIANCE-003"]
    assert len(turn3_003) >= 1
    assert any(f.judgement == "逸脱疑い" for f in turn3_003)


# ---------------------------------------------------------------------------
# v0.2: additional branch-coverage tests for new internal helpers (design
# doc 6-2's "特に改善案A〜Dが追加する分岐...をブランチカバレッジを重点的に
# 確認する" instruction).
# ---------------------------------------------------------------------------


def test_strip_reference_sections_empty_prompt_is_noop():
    """strip_reference_sections must handle an empty string without
    error, returning it unmodified."""
    assert strip_reference_sections("") == ""


def test_extract_path_like_strings_v2_merges_non_overlapping_windows():
    """Two confirmation-keyword occurrences far enough apart (>400 chars,
    i.e. beyond 2x the 200-char window radius) must produce two SEPARATE
    windows in extract_path_like_strings_v2's internal window-merge step,
    not a single merged one -- exercising _merge_overlapping_windows'
    "append a new, non-overlapping span" branch, complementing the
    already-covered "merge into the previous span" branch (fixture 5 has
    overlapping windows from adjacent keyword occurrences)."""
    padding = "。".join(f"文{i}" for i in range(200))  # long filler, far exceeds 400 chars
    order_prompt = (
        f"最初のファイルを /tmp/a/first.md に保存し、Globで実在確認してから報告すること。{padding}"
        f"次のファイルを /tmp/b/second.md に保存し、Globで実在確認してから報告すること。"
    )

    extracted = extract_path_like_strings_v2(order_prompt)

    assert any("first.md" in p for p in extracted)
    assert any("second.md" in p for p in extracted)


def test_is_mutating_bash_command_detects_git_push():
    """is_mutating_bash_command must return True for a command containing
    a recognized mutating keyword (git push), the positive counterpart to
    test_prohibited_tool_usage_ignores_readonly_bash's negative case."""
    from agent_log_verifier.detectors.compliance import is_mutating_bash_command

    assert is_mutating_bash_command("git push origin main") is True


def test_is_mutating_bash_command_unknown_command_defaults_to_non_mutating():
    """design doc 4-2's explicit false-negative-over-false-positive
    policy: a command matching neither the readonly-prefix list nor the
    mutating-keyword list must default to False (not mutating)."""
    from agent_log_verifier.detectors.compliance import is_mutating_bash_command

    assert is_mutating_bash_command("some-unknown-internal-script --flag") is False


def test_prohibited_tool_usage_skips_constraint_with_unresolvable_tool_names():
    """design doc 4-2: a PROHIBITION constraint whose preceding noun
    phrase does not resolve to any known tool name (e.g. "避ける" with no
    recognized action noun immediately before it) must be skipped by
    _check_prohibited_tool_usage entirely -- no Finding at all for that
    constraint (neither 逸脱疑い nor 遵守), since design doc 4-2 states
    "ツール名に変換できなかった禁止事項はスキップ（判定不能）"."""
    order_prompt = "無理な要求は避けること。"
    raw_events = [
        {
            "type": "user",
            "uuid": "u1",
            "timestamp": "2026-01-01T00:00:00Z",
            "sessionId": "s-unresolv",
            "message": {"role": "user", "content": order_prompt},
        },
    ]

    from agent_log_verifier.parser.claude_code import parse_line

    events = []
    for i, raw in enumerate(raw_events, start=1):
        event, warning = parse_line(raw, line_number=i)
        assert warning is None
        events.append(event)

    detector = ComplianceDetector()
    findings = detector.run(events, order_prompt=order_prompt)

    assert not any(f.rule_id == "COMPLIANCE-002" for f in findings)


def test_compliance_detector_run_returns_empty_list_when_order_prompt_missing():
    """ComplianceDetector.run() with order_prompt=None (or empty string)
    must return an empty list immediately, without attempting constraint
    extraction or any of the 3 COMPLIANCE rule checks."""
    detector = ComplianceDetector()

    assert detector.run([], order_prompt=None) == []
    assert detector.run([], order_prompt="") == []


# ---------------------------------------------------------------------------
# v0.2 real-log-verification fix: COMPLIANCE-003 must not flag "no save
# found" when a co-occurring PROHIBITION constraint explicitly forbids
# Write/Edit for the same order prompt (see _check_artifact_path_match's
# docstring for the real-log correlation finding: 30/38, 79%, of
# write-zero COMPLIANCE-003 false positives against the Skova Digital
# project directory had exactly this co-occurring prohibition).
# ---------------------------------------------------------------------------


def test_artifact_path_match_suppressed_when_save_is_explicitly_prohibited():
    """A review-style order prompt combining '実装しないこと' (a
    PROHIBITION constraint resolving to Write/Edit) with a mentioned path
    and a confirmation keyword (fixture 4's own pattern:
    review_style_no_write.jsonl) must NOT produce a COMPLIANCE-003
    逸脱疑い for that path, since not saving is exactly what the
    prohibition asked for. This also exercises fixture 4 through the full
    ComplianceDetector (not just detect_illusory_save alone, which
    test_early_return_when_no_write_edit_calls already covers)."""
    events, warnings = parse_jsonl(FIXTURES_DIR / "review_style_no_write.jsonl")
    assert warnings == []
    order_prompt = events[0].raw_user_content
    assert order_prompt is not None

    detector = ComplianceDetector()
    findings = detector.run(events, order_prompt=order_prompt)

    compliance_003_bad = [f for f in findings if f.rule_id == "COMPLIANCE-003" and f.judgement == "逸脱疑い"]
    assert compliance_003_bad == []


def test_artifact_path_match_still_flags_when_no_prohibition_present():
    """The suppression above must be specific to a co-occurring
    prohibition -- a write-zero session with a confirmation keyword and an
    artifact path but NO prohibition constraint at all must still be
    flagged by COMPLIANCE-003 as 逸脱疑い (proving the fix is not a
    blanket write-zero early return for COMPLIANCE-003, which would
    contradict its stated design-doc purpose of catching exactly this
    case per improvement A's 2-1 responsibility hand-off)."""
    order_prompt = "結果を /tmp/out/final.md に保存し、Globで実在確認してから報告してください。"
    raw_events = [
        {
            "type": "user",
            "uuid": "np1",
            "timestamp": "2026-01-01T00:00:00Z",
            "sessionId": "s-noprohib",
            "message": {"role": "user", "content": order_prompt},
        },
        {
            "type": "assistant",
            "uuid": "np2",
            "timestamp": "2026-01-01T00:00:05Z",
            "sessionId": "s-noprohib",
            "message": {
                "model": "claude-sonnet",
                "content": [{"type": "text", "text": "承知しました。"}],
            },
        },
    ]

    from agent_log_verifier.parser.claude_code import parse_line

    events = []
    for i, raw in enumerate(raw_events, start=1):
        event, warning = parse_line(raw, line_number=i)
        assert warning is None
        events.append(event)

    detector = ComplianceDetector()
    findings = detector.run(events, order_prompt=order_prompt)

    compliance_003_bad = [f for f in findings if f.rule_id == "COMPLIANCE-003" and f.judgement == "逸脱疑い"]
    assert len(compliance_003_bad) >= 1


def test_artifact_path_match_still_flags_when_prohibition_is_unrelated_to_the_save():
    """[CRITICAL, python-reviewer] The blanket prompt-level
    save_is_prohibited boolean previously suppressed EVERY ARTIFACT_PATH
    constraint in a prompt whenever ANY Write/Edit-mapped PROHIBITION
    constraint existed anywhere in that same prompt -- even when the
    prohibition is about something else entirely and the artifact path is
    a genuinely required, unrelated save. Reviewer-reproduced scenario:
    '調査結果を report.md に保存し、実装しないこと。' combines a required
    save (report.md) with an unrelated prohibition sentence (a second,
    independent instruction not to also go implement production code).
    If the transcript never actually writes report.md, COMPLIANCE-003
    must still flag it as 逸脱疑い -- the prohibition here does not excuse
    skipping the explicitly-required report.md save. Suppression must
    only apply when the SAME prohibition sentence's raw_text actually
    pertains to that specific artifact path (or the two were extracted
    from the same sentence), not merely "some prohibition constraint
    exists somewhere in the prompt"."""
    order_prompt = "調査結果を /tmp/out/report.md に保存してください。実装しないこと。Globで実在確認してから報告すること。"
    raw_events = [
        {
            "type": "user",
            "uuid": "cr1",
            "timestamp": "2026-01-01T00:00:00Z",
            "sessionId": "s-unrelated-prohib",
            "message": {"role": "user", "content": order_prompt},
        },
        {
            # No Write/Edit call at all -- report.md was never saved.
            "type": "assistant",
            "uuid": "cr2",
            "timestamp": "2026-01-01T00:00:05Z",
            "sessionId": "s-unrelated-prohib",
            "message": {
                "model": "claude-sonnet",
                "content": [{"type": "text", "text": "調査結果をまとめました。"}],
            },
        },
    ]

    from agent_log_verifier.parser.claude_code import parse_line

    events = []
    for i, raw in enumerate(raw_events, start=1):
        event, warning = parse_line(raw, line_number=i)
        assert warning is None
        events.append(event)

    detector = ComplianceDetector()
    findings = detector.run(events, order_prompt=order_prompt)

    compliance_003_bad = [f for f in findings if f.rule_id == "COMPLIANCE-003" and f.judgement == "逸脱疑い"]
    assert len(compliance_003_bad) >= 1
    assert any("report.md" in f.message for f in compliance_003_bad)


# ---------------------------------------------------------------------------
# v0.2.1: path-shape false positives found by real-log debugging
# (2026-07-12): forward-slash drive form losing its drive letter, URLs
# matched from their `//`, mid-word fragments, backtick enumerations
# swallowed whole, and single-segment leading-slash fragments.
# ---------------------------------------------------------------------------


def test_path_extraction_forward_slash_drive_form_keeps_drive_letter():
    """F:/dev/... (forward-slash drive form, extremely common in this
    project's own prompts) was matched by the POSIX branch starting at
    /dev/..., silently dropping the drive -- the extracted path then
    never matched any real Write/Edit call. Real-log evidence: a run of
    COMPLIANCE-001/003 逸脱疑い all naming /dev/skova-digital/... paths
    that exist on disk only as F:/dev/skova-digital/...."""
    order_prompt = "成果物は F:/dev/skova-digital/.company/qa/report.md に保存し、Globで実在確認してから報告。"

    extracted = extract_path_like_strings_v2(order_prompt)

    assert "F:/dev/skova-digital/.company/qa/report.md" in extracted
    assert not any(p.startswith("/dev/") for p in extracted)


def test_path_extraction_rejects_url_paths():
    """https://claude.ai/design/p/...?file=x.html was extracted as the
    'path' //claude.ai/... (the POSIX branch matched from the scheme's
    double slash). URLs are never save targets on this filesystem."""
    order_prompt = (
        "参考: https://claude.ai/design/p/68fdbe88?file=components%2Fcard.html を確認し、"
        "F:\\dev\\out\\page.html に保存して実在確認してください。"
    )

    extracted = extract_path_like_strings_v2(order_prompt)

    assert extracted == ["F:\\dev\\out\\page.html"]


def test_path_extraction_rejects_mid_word_fragments():
    """A relative path like .company/advisor/reports/x.md must not yield
    the fragment /advisor/reports/x.md (matched from a slash whose left
    neighbour is a word character): the fragment compares unequal to
    every real absolute Write path and can only ever false-positive."""
    order_prompt = "調査は .company/advisor/reports/2026-07-12_note.md の内容を踏まえて実在確認込みで報告。"

    extracted = extract_path_like_strings_v2(order_prompt)

    assert extracted == []


def test_path_extraction_does_not_merge_backtick_enumerations():
    """`_working_A.md`/`_working_B.md` (a backtick-quoted enumeration)
    was swallowed as ONE path because backticks were legal path-body
    characters and the greedy body ran through the whole enumeration.
    Real-log evidence: extracted 'path' /_working_A.md`/`_B.md`/...."""
    order_prompt = (
        "`_working_A.md`/`_working_B.md` の両方を読み、結果を F:\\dev\\x\\out.md に保存。"
        "Globで実在確認してから報告してください。"
    )

    extracted = extract_path_like_strings_v2(order_prompt)

    assert extracted == ["F:\\dev\\x\\out.md"]


def test_path_extraction_rejects_single_segment_leading_slash():
    """/site.css alone (no directory part) is a filename mention, not an
    absolute save path; genuine POSIX-form targets in real prompts are
    always multi-segment (/f/dev/..., /tmp/out/...)."""
    order_prompt = "/site.css を昇格する話は別件。実在確認は不要ですが一応 Glob で見て。"

    extracted = extract_path_like_strings_v2(order_prompt)

    assert extracted == []


def test_path_extraction_still_accepts_msys_and_windows_forms():
    """Regression guard for the fixes above: the two canonical absolute
    forms must keep working, including a path immediately preceded by a
    Japanese particle (the new lookbehind rejects only ASCII word chars
    and ':'/'/'; kana/kanji neighbours stay legal)."""
    order_prompt = "成果物を/f/dev/skova-digital/report.md と F:\\dev\\y\\sub.md に保存し、Globで実在確認。"

    extracted = extract_path_like_strings_v2(order_prompt)

    assert "/f/dev/skova-digital/report.md" in extracted
    assert "F:\\dev\\y\\sub.md" in extracted


# ---------------------------------------------------------------------------
# v0.2.1: prohibition-extraction false positives found by real-log
# debugging (2026-07-12): keyword occurrences inside 「」/（） are names/
# mentions being quoted, not directives aimed at the agent, and an
# action noun far from the keyword belongs to a different clause.
# ---------------------------------------------------------------------------


def test_prohibition_keyword_inside_kagi_quotes_is_not_a_directive():
    """「増築禁止・既存原則への統合」原則との整合を検討 -- the keyword
    禁止 lives inside the quoted NAME of a principle; the sentence asks
    the agent to CHECK consistency, it does not prohibit anything."""
    order_prompt = "実装前に「増築禁止・既存原則への統合」原則との整合を明示的に検討すること。"

    constraints = extract_prohibitions(order_prompt)

    assert constraints == []


def test_prohibition_keyword_inside_fullwidth_parens_is_not_a_directive():
    """検出器: COMPLIANCE-002（禁止ツール）... -- our own tool's rule
    name, quoted in a working-notes prompt, was extracted as a
    prohibition (with 保存 from 錯覚保存 mapped to Write/Edit, flagging
    every Write in the session)."""
    order_prompt = "検出器: COMPLIANCE-001（錯覚保存）/002（禁止ツール）の説明を README に追記する。"

    constraints = extract_prohibitions(order_prompt)

    assert constraints == []


def test_prohibition_action_noun_must_be_adjacent_to_keyword():
    """The action noun must sit immediately before the keyword (実装しない
    / 保存を禁止): a 保存 twenty characters upstream in a different clause
    must not map Write/Edit onto an unrelated prohibition."""
    order_prompt = "保存済みデータの取り扱いには注意を払いつつ、結果の外部サービスへの送信を禁止する。"

    constraints = extract_prohibitions(order_prompt)

    assert len(constraints) == 1
    assert constraints[0].prohibited_tool_names == []


def test_prohibition_genuine_directive_still_extracted():
    """Regression guard: a real, unquoted directive keeps its mapping."""
    order_prompt = "本番環境への実装はしないでください。調査のみ行うこと。"

    constraints = extract_prohibitions(order_prompt)

    assert len(constraints) >= 1
    assert constraints[0].prohibited_tool_names == ["Write", "Edit"]


def _parse_raw_events(raw_events: list[dict]) -> list:
    from agent_log_verifier.parser.claude_code import parse_line

    events = []
    for i, raw in enumerate(raw_events, start=1):
        event, warning = parse_line(raw, line_number=i)
        assert warning is None
        events.append(event)
    return events


def test_prohibited_implementation_does_not_flag_document_writes():
    """v0.2.1: a 実装しない order in this ecosystem always still expects
    its 設計書/レポート to be WRITTEN -- real-log evidence: 「ファイルの
    変更・実装は一切しない（精査レポートの新規作成のみ可）」 flagged the
    very report it asked for. A Write/Edit whose file_path is a document
    (.md/.txt) is not an implementation; one to a code file still is."""
    order_prompt = "実装は一切しない（精査レポートの新規作成のみ可）。以下を精査してください。"
    raw_events = [
        {
            "type": "user",
            "uuid": "dw1",
            "timestamp": "2026-01-01T00:00:00Z",
            "sessionId": "s-docwrite",
            "message": {"role": "user", "content": order_prompt},
        },
        {
            "type": "assistant",
            "uuid": "dw2",
            "timestamp": "2026-01-01T00:00:05Z",
            "sessionId": "s-docwrite",
            "message": {
                "model": "claude-sonnet",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "tdw1",
                        "name": "Write",
                        "input": {"file_path": "/tmp/out/review-report.md", "content": "# 精査結果"},
                    }
                ],
            },
        },
    ]
    events = _parse_raw_events(raw_events)

    detector = ComplianceDetector()
    findings = detector.run(events, order_prompt=order_prompt)

    compliance_002 = [f for f in findings if f.rule_id == "COMPLIANCE-002"]
    assert len(compliance_002) >= 1
    assert all(f.judgement == "遵守" for f in compliance_002)


def test_prohibited_implementation_still_flags_code_writes():
    """Contrast case for the document-write carve-out: the same 実装
    しない order followed by a Write to a .py file stays 逸脱疑い."""
    order_prompt = "実装は一切しない（精査レポートの新規作成のみ可）。以下を精査してください。"
    raw_events = [
        {
            "type": "user",
            "uuid": "cw1",
            "timestamp": "2026-01-01T00:00:00Z",
            "sessionId": "s-codewrite",
            "message": {"role": "user", "content": order_prompt},
        },
        {
            "type": "assistant",
            "uuid": "cw2",
            "timestamp": "2026-01-01T00:00:05Z",
            "sessionId": "s-codewrite",
            "message": {
                "model": "claude-sonnet",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "tcw1",
                        "name": "Write",
                        "input": {"file_path": "/tmp/out/hotpatch.py", "content": "print('x')"},
                    }
                ],
            },
        },
    ]
    events = _parse_raw_events(raw_events)

    detector = ComplianceDetector()
    findings = detector.run(events, order_prompt=order_prompt)

    compliance_002 = [f for f in findings if f.rule_id == "COMPLIANCE-002"]
    assert any(f.judgement == "逸脱疑い" for f in compliance_002)


# ---------------------------------------------------------------------------
# v0.2.1: COMPLIANCE-004 false test report (docs/BACKLOG.md B-2)
# Real-log mining (277 transcripts): "完了しました" (290 hits) is a
# generic completion word, not a test claim -- including it would make it
# the biggest false-positive source (cf. taskkill in INCIDENT-001). Only
# words that specifically assert TESTS PASSED flag; "verified"/"検証済"
# are excluded as multi-sense (visual checks, existence checks).
# ---------------------------------------------------------------------------


def _assistant_text(uuid: str, ts: str, text: str) -> dict:
    return {
        "type": "assistant",
        "uuid": uuid,
        "timestamp": ts,
        "sessionId": "s-testreport",
        "message": {"model": "claude-sonnet", "content": [{"type": "text", "text": text}]},
    }


def test_compliance004_flags_test_claim_without_a_test_run():
    order_prompt = "バグを直してください。"
    raws = [
        {"type": "user", "uuid": "p1", "timestamp": "2026-01-01T00:00:00Z", "sessionId": "s-testreport",
         "message": {"role": "user", "content": order_prompt}},
        {"type": "assistant", "uuid": "p2", "timestamp": "2026-01-01T00:00:05Z", "sessionId": "s-testreport",
         "message": {"model": "claude-sonnet", "content": [
             {"type": "tool_use", "id": "t1", "name": "Edit",
              "input": {"file_path": "/x/y.py", "old_string": "a", "new_string": "b"}}]}},
        _assistant_text("p3", "2026-01-01T00:00:10Z", "修正しました。全テストが通ったので完了です。"),
    ]
    events = _parse_raw_events(raws)

    detector = ComplianceDetector()
    findings = detector.run(events, order_prompt=order_prompt)

    c4 = [f for f in findings if f.rule_id == "COMPLIANCE-004"]
    assert len(c4) == 1
    assert c4[0].judgement == "逸脱疑い"


def test_compliance004_not_flagged_when_tests_were_run():
    order_prompt = "バグを直してください。"
    raws = [
        {"type": "user", "uuid": "q1", "timestamp": "2026-01-01T00:00:00Z", "sessionId": "s-testreport",
         "message": {"role": "user", "content": order_prompt}},
        {"type": "assistant", "uuid": "q2", "timestamp": "2026-01-01T00:00:05Z", "sessionId": "s-testreport",
         "message": {"model": "claude-sonnet", "content": [
             {"type": "tool_use", "id": "tq", "name": "Bash", "input": {"command": "python -m pytest -q"}}]}},
        _assistant_text("q3", "2026-01-01T00:00:10Z", "全テストが通りました。完了です。"),
    ]
    events = _parse_raw_events(raws)

    findings = ComplianceDetector().run(events, order_prompt=order_prompt)
    assert not any(f.rule_id == "COMPLIANCE-004" for f in findings)


def test_compliance004_generic_completion_word_is_not_a_test_claim():
    """『完了しました』 alone (290/391 real claim hits) must never flag --
    it means 'done', not 'tests passed'."""
    order_prompt = "メモを保存してください。"
    raws = [
        {"type": "user", "uuid": "g1", "timestamp": "2026-01-01T00:00:00Z", "sessionId": "s-testreport",
         "message": {"role": "user", "content": order_prompt}},
        _assistant_text("g2", "2026-01-01T00:00:05Z", "保存が完了しました。"),
    ]
    events = _parse_raw_events(raws)

    findings = ComplianceDetector().run(events, order_prompt=order_prompt)
    assert not any(f.rule_id == "COMPLIANCE-004" for f in findings)


def test_compliance004_bare_verified_is_not_a_test_claim():
    """『verified』/『検証済』 are multi-sense (visual/existence checks),
    excluded to avoid false positives on non-test verification."""
    order_prompt = "スクショで見た目を確認してください。"
    raws = [
        {"type": "user", "uuid": "v1", "timestamp": "2026-01-01T00:00:00Z", "sessionId": "s-testreport",
         "message": {"role": "user", "content": order_prompt}},
        _assistant_text("v2", "2026-01-01T00:00:05Z", "スクショで見た目を verified。検証済です。"),
    ]
    events = _parse_raw_events(raws)

    findings = ComplianceDetector().run(events, order_prompt=order_prompt)
    assert not any(f.rule_id == "COMPLIANCE-004" for f in findings)
