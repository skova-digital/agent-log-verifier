"""Tests for agent_log_verifier.parser.claude_code.

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 6-2, item 1 (test_parser.py, 5 cases).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_log_verifier.models.events import LogEventType, ParseWarning
from agent_log_verifier.parser.claude_code import (
    extract_order_prompt,
    parse_jsonl,
    parse_line,
)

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


@pytest.mark.parametrize(
    "non_dict_json_line",
    ["null", "true", "42", '"a plain string"', "[1, 2, 3]"],
)
def test_parse_jsonl_handles_non_dict_top_level_json_without_crashing(tmp_path, non_dict_json_line):
    """A JSONL line that decodes successfully but is not a JSON object
    (e.g. `null`, `true`, a bare number, a bare string, or a bare array)
    must not raise AttributeError/TypeError when parse_line/parse_jsonl
    tries to call .get() on it. It must produce a ParseWarning for that
    line and let the rest of the file parse normally (python-reviewer
    CRITICAL finding)."""
    path = tmp_path / "non_dict_lines.jsonl"
    good_line = (
        '{"type":"user","uuid":"g1","timestamp":"2026-01-01T00:00:00Z",'
        '"sessionId":"sX","message":{"role":"user","content":"hello"}}'
    )
    path.write_text(f"{non_dict_json_line}\n{good_line}\n", encoding="utf-8")

    events, warnings = parse_jsonl(path)

    assert len(events) == 1
    assert events[0].uuid == "g1"
    assert len(warnings) == 1
    assert warnings[0].line_number == 1


def test_parse_line_handles_non_dict_raw_without_crashing():
    """parse_line itself (not just parse_jsonl) must not crash when given
    a non-dict RawEvent, since RawEvent's type alias (dict[str, Any]) is
    only a static-typing convention -- json.loads() can hand back any
    JSON-decodable value at runtime."""
    event, warning = parse_line(None, line_number=3)  # type: ignore[arg-type]

    assert event is None
    assert warning is not None
    assert warning.line_number == 3


def test_parse_warning_reason_does_not_leak_raw_exception_string():
    """ParseWarning.reason must not contain the raw pydantic exception
    string (which can embed confidential-looking input values via
    str(exc)); it must be a summary built from exc.errors(include_url=False,
    include_input=False) -- field name and error type only (python-reviewer
    HIGH finding)."""
    raw = {
        "type": "user",
        # uuid omitted (required) -- and a fake "secret-looking" field
        # value elsewhere in the payload, to prove it doesn't leak through.
        "timestamp": "2026-01-01T00:00:00Z",
        "sessionId": "s99",
        "cwd": "C:\\Users\\SomeUser\\super-secret-project-name\\confidential.md",
    }

    event, warning = parse_line(raw, line_number=1)

    assert event is None
    assert warning is not None
    assert "super-secret-project-name" not in warning.reason
    assert "confidential.md" not in warning.reason
    # The summary should still name the missing field so it's useful for
    # debugging, without embedding raw values.
    assert "uuid" in warning.reason


def test_extract_order_prompt_only_considers_user_type_events():
    """extract_order_prompt must only look at events whose `type` is
    LogEventType.USER -- code-reviewer MEDIUM finding that the previous
    implementation only checked `raw_user_content` truthiness, which
    could in principle match a non-user event carrying a stray
    raw_user_content-shaped value. This test constructs an assistant
    event with a suspicious raw_user_content-like attribute set directly
    to prove the type check is what gates the match, not truthiness
    alone."""
    events = []

    # A non-user event that (abnormally) has raw_user_content set --
    # constructed directly via model_construct to bypass normal parsing
    # and force the exact adversarial condition under test.
    from agent_log_verifier.models.events import NormalizedEvent

    fake_assistant_event = NormalizedEvent.model_construct(
        type=LogEventType.ASSISTANT,
        uuid="a1",
        timestamp=__import__("datetime").datetime(2026, 1, 1, tzinfo=__import__("datetime").timezone.utc),
        session_id="s1",
        raw_user_content="this should NOT be picked up as the order prompt",
    )
    events.append(fake_assistant_event)

    real_user_event, warning = parse_line(
        {
            "type": "user",
            "uuid": "u1",
            "timestamp": "2026-01-01T00:00:01Z",
            "sessionId": "s1",
            "message": {"role": "user", "content": "this IS the real order prompt"},
        },
        line_number=1,
    )
    assert warning is None
    events.append(real_user_event)

    prompt = extract_order_prompt(events)

    assert prompt == "this IS the real order prompt"


# ---------------------------------------------------------------------------
# [MEDIUM, python-reviewer 2026-07-11] user events with list-shaped
# message.content containing a "text" block. Real-data investigation
# against the Skova Digital project directory (read-only, aggregate
# counts only) confirmed 235 such user-type events exist (out of 13,225
# total user-type events, ~1.8%): a `type: "user"` event whose
# message.content is a list containing a {"type": "text", "text": "..."}
# block with NO tool_result block at all -- i.e. genuine free-text user
# input represented in the array form rather than the plain-string form
# (design doc 1-1 documents only the plain-string form; this array form
# with a text block was not previously handled). Since this population is
# real and non-trivial (not a hypothetical edge case), _extract_message_
# content is fixed below to also surface such text blocks into
# raw_user_content, so segment_main_session_into_turns' turn-boundary
# detection (which gates on `event.type == LogEventType.USER and
# bool(event.raw_user_content)`, in detectors/compliance.py) does not
# silently miss these events as turn boundaries.
# ---------------------------------------------------------------------------


def test_parse_user_event_with_list_content_text_block_populates_raw_user_content():
    """A user-type event whose message.content is a list containing a
    single {"type": "text", "text": "..."} block (and no tool_result
    block) must have that text surfaced into raw_user_content, not left
    as None. This is the real-data-confirmed shape (see module comment
    above): Claude Code represents some free-text user turns as a
    single-element content array rather than a plain string."""
    raw = {
        "type": "user",
        "uuid": "tx1",
        "timestamp": "2026-01-01T00:00:00Z",
        "sessionId": "s-textblock",
        "message": {
            "role": "user",
            "content": [{"type": "text", "text": "架空タスク: 続けて進めてください。"}],
        },
    }

    event, warning = parse_line(raw, line_number=1)

    assert warning is None
    assert event is not None
    assert event.raw_user_content == "架空タスク: 続けて進めてください。"
    assert event.tool_results == []


def test_parse_user_event_with_list_content_text_and_tool_result_prefers_tool_result_semantics():
    """A user-type event whose content list contains BOTH a text block
    and a tool_result block (a shape not observed in the 235 real
    occurrences investigated -- all 235 had a text block with NO
    tool_result block at all -- but defensively covered here since the
    two are not mutually exclusive in the JSON schema) must still surface
    both: the text into raw_user_content, and the tool_result into
    tool_results, rather than one silently suppressing the other."""
    raw = {
        "type": "user",
        "uuid": "tx2",
        "timestamp": "2026-01-01T00:00:00Z",
        "sessionId": "s-textblock2",
        "message": {
            "role": "user",
            "content": [
                {"type": "text", "text": "補足コメント"},
                {"type": "tool_result", "tool_use_id": "tu1", "content": "done", "is_error": False},
            ],
        },
    }

    event, warning = parse_line(raw, line_number=1)

    assert warning is None
    assert event is not None
    assert event.raw_user_content == "補足コメント"
    assert len(event.tool_results) == 1
    assert event.tool_results[0].tool_use_id == "tu1"


def test_parse_user_event_with_list_content_only_tool_result_leaves_raw_user_content_none():
    """A pure tool_result-only user event (the dominant real-data shape,
    11374/13225 occurrences investigated) must still leave
    raw_user_content as None, exactly as before this fix -- this is the
    regression guard proving the text-block fix does not turn every
    tool_result-only event into a spurious turn boundary."""
    raw = {
        "type": "user",
        "uuid": "tx3",
        "timestamp": "2026-01-01T00:00:00Z",
        "sessionId": "s-textblock3",
        "message": {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "tu2", "content": "ok", "is_error": False}],
        },
    }

    event, warning = parse_line(raw, line_number=1)

    assert warning is None
    assert event is not None
    assert event.raw_user_content is None
