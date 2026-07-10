"""Tests for agent_log_verifier.models.events.

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 6-2, item 2 (test_models.py, 2 cases).
"""

from __future__ import annotations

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
