"""Tests for agent_log_verifier.parser.claude_code.

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 6-2, item 1 (test_parser.py, 5 cases).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_log_verifier.models.events import LogEventType, ParseWarning
from agent_log_verifier.parser.claude_code import parse_jsonl, parse_line

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "synthetic_logs"


def _read_first_line(fixture_name: str) -> dict:
    path = FIXTURES_DIR / fixture_name
    with path.open("r", encoding="utf-8") as f:
        first_line = f.readline()
    return json.loads(first_line)


def test_parse_normal_line_returns_normalized_event():
    """A well-formed 'user' line from fixture 1 parses into a NormalizedEvent
    with the expected common fields populated."""
    raw = _read_first_line("normal_compliant.jsonl")

    event, warning = parse_line(raw, line_number=1)

    assert warning is None
    assert event is not None
    assert event.type == LogEventType.USER
    assert event.uuid == "u1"
    assert event.session_id == "s1"
    assert event.agent_id == "agent1"
    assert event.raw_user_content == (
        "架空プロジェクトの設計書を /tmp/demo/plan.md に保存し、"
        "保存後に Glob と Read で実在確認してから報告してください。"
    )


def test_parse_unknown_type_does_not_raise():
    """An event with an unrecognized `type` value must not raise. It should
    be accepted as LogEventType.UNKNOWN so a single unfamiliar event does not
    halt processing of the rest of the transcript."""
    raw = {
        "type": "future-event-type-not-yet-known",
        "uuid": "x1",
        "timestamp": "2026-01-01T00:00:00Z",
        "sessionId": "s99",
    }

    event, warning = parse_line(raw, line_number=1)

    assert warning is None
    assert event is not None
    assert event.type == LogEventType.UNKNOWN


def test_parse_malformed_line_produces_parse_warning():
    """A line missing a required field (e.g. no `uuid`) must not raise. It
    should produce exactly one ParseWarning and let the caller continue
    processing subsequent lines."""
    raw = {
        "type": "user",
        # uuid intentionally omitted (required field)
        "timestamp": "2026-01-01T00:00:00Z",
        "sessionId": "s99",
    }

    event, warning = parse_line(raw, line_number=7)

    assert event is None
    assert warning is not None
    assert isinstance(warning, ParseWarning)
    assert warning.line_number == 7


def test_write_tool_use_extracts_file_path():
    """The Write tool_use block's `input.file_path` must be reachable via
    the parsed event's tool_uses list (fixture 1, line 2)."""
    path = FIXTURES_DIR / "normal_compliant.jsonl"
    with path.open("r", encoding="utf-8") as f:
        lines = f.readlines()
    raw = json.loads(lines[1])  # assistant event with Write tool_use

    event, warning = parse_line(raw, line_number=2)

    assert warning is None
    assert event is not None
    assert len(event.tool_uses) == 1
    tool_use = event.tool_uses[0]
    assert tool_use.name == "Write"
    assert tool_use.input["file_path"] == "/tmp/demo/plan.md"


def test_tool_result_is_error_field_parsed():
    """A tool_result block with is_error: true must be parsed with
    ToolResult.is_error == True (not silently defaulted to False)."""
    raw = {
        "type": "user",
        "uuid": "e1",
        "timestamp": "2026-01-01T00:00:00Z",
        "sessionId": "s99",
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_err",
                    "content": "pdftoppm failed: not found",
                    "is_error": True,
                }
            ],
        },
    }

    event, warning = parse_line(raw, line_number=1)

    assert warning is None
    assert event is not None
    assert len(event.tool_results) == 1
    assert event.tool_results[0].is_error is True
    assert event.tool_results[0].tool_use_id == "toolu_err"


def test_parse_jsonl_reads_all_lines_and_skips_malformed():
    """parse_jsonl reads a full fixture file and returns both the list of
    successfully parsed events and any ParseWarnings, without raising."""
    path = FIXTURES_DIR / "normal_compliant.jsonl"

    events, warnings = parse_jsonl(path)

    assert len(events) == 5
    assert warnings == []
