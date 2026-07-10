"""Tests for agent_log_verifier.detectors.compliance.

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 4-1 (detect_illusory_save algorithm), section 4-1-1
(normalize_path), and section 6-2, item 4 (test_compliance.py, 5 cases).
"""

from __future__ import annotations

from pathlib import Path

from agent_log_verifier.detectors.compliance import (
    detect_illusory_save,
    normalize_path,
)
from agent_log_verifier.parser.claude_code import parse_jsonl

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
