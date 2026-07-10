"""Tests for agent_log_verifier.models.events.

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 6-2, item 2 (test_models.py, 2 cases).
"""

from __future__ import annotations

from datetime import datetime, timezone

from agent_log_verifier.models.events import NormalizedEvent, SubagentMeta


def test_normalized_event_allows_unknown_extra_fields():
    """NormalizedEvent must accept dicts containing fields not present in
    the model definition, without raising a validation error. This is the
    schema-version-tolerance mechanism described in design doc 2-1."""
    raw = {
        "type": "user",
        "uuid": "u1",
        "timestamp": "2026-01-01T00:00:00Z",
        "sessionId": "s1",
        "someBrandNewFieldFromAFutureClaudeCodeVersion": "unexpected value",
    }

    event = NormalizedEvent.model_validate(raw)

    assert event.uuid == "u1"
    assert event.session_id == "s1"


def test_subagent_meta_optional_fields_default_none():
    """The workflow-subagent meta.json pattern (design doc 1-4) has only
    `agentType`, with no `description` or `toolUseId`. SubagentMeta must
    construct successfully from this shape, with the missing fields as
    None."""
    raw = {"agentType": "workflow-subagent"}

    meta = SubagentMeta.model_validate(raw)

    assert meta.agent_type == "workflow-subagent"
    assert meta.description is None
    assert meta.tool_use_id is None


def test_normalized_event_timestamp_from_z_suffix_string_is_utc_aware():
    """The common case: Claude Code JSONL timestamps use a trailing 'Z'
    (e.g. "2026-01-01T00:00:00Z"). pydantic already parses this as
    tz-aware UTC; this test pins that behavior so a future change cannot
    silently regress it into naive datetimes (which would then raise
    TypeError the moment `now - event.timestamp` is computed against an
    aware `now` in liveness.py)."""
    raw = {
        "type": "user",
        "uuid": "z1",
        "timestamp": "2026-01-01T00:00:00Z",
        "sessionId": "s1",
    }

    event = NormalizedEvent.model_validate(raw)

    assert event.timestamp.tzinfo is not None
    assert event.timestamp.utcoffset() == timezone.utc.utcoffset(None)


def test_normalized_event_timestamp_naive_input_gets_utc_attached():
    """python-reviewer LOW: if a timestamp string with no timezone
    component at all is ever encountered (defensive case; real Claude
    Code logs use 'Z'-suffixed timestamps, but the parser must not crash
    if a naive one slips through), NormalizedEvent must attach UTC to it
    rather than leaving it naive -- naive/aware datetime subtraction
    raises TypeError, which would crash is_running()/
    infer_completion_status() in detectors/liveness.py the moment a
    naive-timestamped event is compared against an aware `now`."""
    raw = {
        "type": "user",
        "uuid": "n1",
        "timestamp": "2026-01-01T00:00:00",  # no 'Z', no offset -- naive
        "sessionId": "s1",
    }

    event = NormalizedEvent.model_validate(raw)

    assert event.timestamp.tzinfo is not None
    assert event.timestamp.utcoffset() == timezone.utc.utcoffset(None)
    assert event.timestamp == datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
