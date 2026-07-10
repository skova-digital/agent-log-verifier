"""Tests for agent_log_verifier.detectors.liveness.

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 4-2 (algorithm) and section 6-2, item 3 (test_liveness.py, 5 cases).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent_log_verifier.detectors.base import Severity
from agent_log_verifier.detectors.liveness import (
    STALE_THRESHOLD_MINUTES_DEFAULT,
    STOPPED_THRESHOLD_MINUTES_DEFAULT,
    build_liveness_finding,
    infer_completion_status,
    is_running,
)
from agent_log_verifier.models.events import SubagentMeta
from agent_log_verifier.parser.claude_code import parse_jsonl

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "synthetic_logs"


def _now_utc(offset_minutes: float = 0.0) -> datetime:
    base = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    return base + timedelta(minutes=offset_minutes)


def test_is_running_true_within_stale_threshold():
    """If the last event's timestamp is within STALE_THRESHOLD of `now`,
    is_running must return True."""
    events, warnings = parse_jsonl(FIXTURES_DIR / "normal_compliant.jsonl")
    assert warnings == []

    # fixture 1's last event timestamp is 2026-01-01T00:00:08Z; "now" 2
    # minutes later is well within the 5-minute default stale threshold.
    now = datetime(2026, 1, 1, 0, 2, 8, tzinfo=timezone.utc)

    assert is_running(events, now=now) is True


def test_is_running_false_beyond_stale_threshold():
    """Using fixture 3 (stopped_agent.jsonl), with `now` 20 minutes past
    the last event, is_running must return False (exceeds both the stale
    and stopped thresholds)."""
    events, warnings = parse_jsonl(FIXTURES_DIR / "subagents" / "stopped_agent.jsonl")
    assert warnings == []

    last_timestamp = events[-1].timestamp
    now = last_timestamp + timedelta(minutes=20)

    assert is_running(events, now=now) is False


def test_infer_completion_stopped_suspected_when_no_parent_result():
    """Fixture 3's subagent stalls, and the corresponding parent-session
    JSONL contains no tool_result matching toolu_dummy_001. This must
    infer 'stopped_suspected'."""
    subagent_events, sub_warnings = parse_jsonl(FIXTURES_DIR / "subagents" / "stopped_agent.jsonl")
    parent_events, parent_warnings = parse_jsonl(FIXTURES_DIR / "parent" / "stopped_agent_parent.jsonl")
    assert sub_warnings == []
    assert parent_warnings == []

    meta = SubagentMeta(agentType="research", toolUseId="toolu_dummy_001")
    now = subagent_events[-1].timestamp + timedelta(minutes=20)

    # The parent fixture only has the Task tool_use (toolu_dummy_001) with
    # no matching tool_result -- i.e. the subagent's result never made it
    # back to the parent, which is the stopped_suspected scenario.
    parent_events_without_result = [e for e in parent_events if not e.tool_results]

    status = infer_completion_status(
        subagent_events=subagent_events,
        parent_events=parent_events_without_result,
        subagent_meta=meta,
        now=now,
    )

    assert status == "stopped_suspected"


def test_infer_completion_completed_when_parent_tool_result_found():
    """If the parent session DOES contain a tool_result matching the
    subagent's toolUseId, completion must be inferred as 'completed', even
    though the subagent's own transcript has gone stale."""
    subagent_events, sub_warnings = parse_jsonl(FIXTURES_DIR / "subagents" / "stopped_agent.jsonl")
    assert sub_warnings == []

    meta = SubagentMeta(agentType="research", toolUseId="toolu_dummy_001")
    now = subagent_events[-1].timestamp + timedelta(minutes=20)

    # Synthetic parent event carrying the matching tool_result inline
    # (constructed here rather than from a fixture file, since this is a
    # minimal unit-level variant of the parent transcript).
    parent_raw = {
        "type": "user",
        "uuid": "p3",
        "timestamp": (subagent_events[-1].timestamp + timedelta(minutes=1)).isoformat(),
        "sessionId": "s3-parent",
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_dummy_001",
                    "content": "subagent finished",
                    "is_error": False,
                }
            ],
        },
    }
    from agent_log_verifier.parser.claude_code import parse_line

    parent_event, warning = parse_line(parent_raw, line_number=1)
    assert warning is None

    status = infer_completion_status(
        subagent_events=subagent_events,
        parent_events=[parent_event],
        subagent_meta=meta,
        now=now,
    )

    assert status == "completed"


def test_infer_completion_unknown_when_tool_use_id_missing():
    """The workflow-subagent meta.json pattern (design doc 1-4) has no
    toolUseId, so completion cannot be inferred from the parent session.
    This must return 'unknown'."""
    subagent_events, sub_warnings = parse_jsonl(FIXTURES_DIR / "subagents" / "stopped_agent.jsonl")
    assert sub_warnings == []

    meta = SubagentMeta(agentType="workflow-subagent")  # no toolUseId
    now = subagent_events[-1].timestamp + timedelta(minutes=20)

    status = infer_completion_status(
        subagent_events=subagent_events,
        parent_events=[],
        subagent_meta=meta,
        now=now,
    )

    assert status == "unknown"


def test_stale_and_stopped_threshold_defaults_match_design_doc():
    """Design doc 4-2 table: STALE_THRESHOLD default 5 minutes,
    STOPPED_THRESHOLD default 15 minutes."""
    assert STALE_THRESHOLD_MINUTES_DEFAULT == 5
    assert STOPPED_THRESHOLD_MINUTES_DEFAULT == 15


def test_build_liveness_finding_stopped_suspected_has_expected_shape(monkeypatch):
    """[HIGH] build_liveness_finding() must wrap infer_completion_status's
    3/4-value result into a Finding with `judgement` set to the exact
    CompletionStatus string (design doc 5-3 CLI sample shows a STOPPED?
    marker for this case), so cli.py can render the design doc's 3-value
    liveness output instead of the previous fixed judgement="判定不能"."""
    events, warnings = parse_jsonl(FIXTURES_DIR / "subagents" / "stopped_agent.jsonl")
    assert warnings == []

    meta = SubagentMeta(agentType="research", toolUseId="toolu_dummy_001")
    now = events[-1].timestamp + timedelta(minutes=20)

    finding = build_liveness_finding(
        agent_label="agent-stopped",
        subagent_events=events,
        parent_events=[],  # no matching tool_result -> stopped_suspected
        subagent_meta=meta,
        now=now,
    )

    assert finding.judgement == "stopped_suspected"
    assert finding.severity == Severity.WARNING
    assert "agent-stopped" in finding.message


def test_build_liveness_finding_completed_has_info_severity():
    """A 'completed' status is not actionable (it's the good outcome), so
    its severity should be INFO, not WARNING -- distinguishing it from
    the stopped_suspected/unknown cases which warrant attention."""
    events, warnings = parse_jsonl(FIXTURES_DIR / "subagents" / "stopped_agent.jsonl")
    assert warnings == []

    meta = SubagentMeta(agentType="research", toolUseId="toolu_dummy_001")
    now = events[-1].timestamp + timedelta(minutes=20)

    from agent_log_verifier.parser.claude_code import parse_line

    parent_raw = {
        "type": "user",
        "uuid": "cp1",
        "timestamp": (events[-1].timestamp + timedelta(minutes=1)).isoformat(),
        "sessionId": "sX-parent",
        "message": {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "toolu_dummy_001", "content": "done", "is_error": False}
            ],
        },
    }
    parent_event, warning = parse_line(parent_raw, line_number=1)
    assert warning is None

    finding = build_liveness_finding(
        agent_label="agent-completed",
        subagent_events=events,
        parent_events=[parent_event],
        subagent_meta=meta,
        now=now,
    )

    assert finding.judgement == "completed"
    assert finding.severity == Severity.INFO


def test_build_liveness_finding_unknown_has_warning_severity():
    """An 'unknown' status (workflow-subagent pattern, no toolUseId) is
    a judgement failure the operator should be aware of, so it should
    also carry WARNING severity like stopped_suspected."""
    events, warnings = parse_jsonl(FIXTURES_DIR / "subagents" / "stopped_agent.jsonl")
    assert warnings == []

    meta = SubagentMeta(agentType="workflow-subagent")  # no toolUseId
    now = events[-1].timestamp + timedelta(minutes=20)

    finding = build_liveness_finding(
        agent_label="agent-workflow",
        subagent_events=events,
        parent_events=[],
        subagent_meta=meta,
        now=now,
    )

    assert finding.judgement == "unknown"
    assert finding.severity == Severity.WARNING


def test_build_liveness_finding_running_has_info_severity():
    """A 'running' status is the normal/expected state for an in-flight
    subagent, so it should carry INFO severity, not WARNING."""
    events, warnings = parse_jsonl(FIXTURES_DIR / "normal_compliant.jsonl")
    assert warnings == []

    meta = SubagentMeta(agentType="research", toolUseId="toolu_x")
    now = datetime(2026, 1, 1, 0, 2, 8, tzinfo=timezone.utc)  # within stale threshold

    finding = build_liveness_finding(
        agent_label="agent-running",
        subagent_events=events,
        parent_events=[],
        subagent_meta=meta,
        now=now,
    )

    assert finding.judgement == "running"
    assert finding.severity == Severity.INFO
