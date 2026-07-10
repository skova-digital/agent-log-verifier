"""Liveness detector: minimal running/stopped-suspected/completed inference.

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 4-2 (is_running / infer_completion_status algorithms and
threshold defaults).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal, Optional

from agent_log_verifier.detectors.base import Detector, Finding, Severity
from agent_log_verifier.models.events import NormalizedEvent, SubagentMeta

# Design doc 4-2 table: default thresholds, overridable via CLI options
# (--stale-minutes / --stopped-minutes).
STALE_THRESHOLD_MINUTES_DEFAULT = 5
STOPPED_THRESHOLD_MINUTES_DEFAULT = 15

CompletionStatus = Literal["running", "completed", "stopped_suspected", "unknown"]


def is_running(
    subagent_events: list[NormalizedEvent],
    *,
    now: datetime,
    stale_threshold_minutes: float = STALE_THRESHOLD_MINUTES_DEFAULT,
) -> bool:
    """Design doc 4-2: last_event = max(timestamp); elapsed = now -
    last_event.timestamp; return elapsed < STALE_THRESHOLD.

    Returns False for an empty event list (nothing to be "running").
    """
    if not subagent_events:
        return False

    last_event = max(subagent_events, key=lambda e: e.timestamp)
    elapsed = now - last_event.timestamp
    return elapsed < timedelta(minutes=stale_threshold_minutes)


def infer_completion_status(
    *,
    subagent_events: list[NormalizedEvent],
    parent_events: list[NormalizedEvent],
    subagent_meta: SubagentMeta,
    now: datetime,
    stale_threshold_minutes: float = STALE_THRESHOLD_MINUTES_DEFAULT,
) -> CompletionStatus:
    """Design doc 4-2: if is_running, return "running". Otherwise, look
    for a tool_result in parent_events matching subagent_meta.tool_use_id.
    If found, "completed"; if not found, "stopped_suspected". If
    tool_use_id is None (workflow-subagent pattern, design doc 1-4),
    return "unknown" since completion cannot be inferred at all.
    """
    if is_running(subagent_events, now=now, stale_threshold_minutes=stale_threshold_minutes):
        return "running"

    corresponding_tool_use_id = subagent_meta.tool_use_id
    if corresponding_tool_use_id is None:
        return "unknown"

    parent_tool_result_found = any(
        tr.tool_use_id == corresponding_tool_use_id
        for event in parent_events
        for tr in event.tool_results
    )

    if parent_tool_result_found:
        return "completed"
    return "stopped_suspected"


class LivenessDetector(Detector):
    """Design doc section 3-2: registered alongside ComplianceDetector in
    v0.1. Wraps is_running/infer_completion_status per subagent group into
    Finding objects (rule_id "LIVENESS-001" for stopped_suspected cases;
    other statuses are informational and not necessarily worth a Finding
    on their own -- v0.1 flags stopped_suspected as the actionable signal,
    matching the CLI sample output in design doc 5-3 which shows STOPPED?
    with severity implied as a warning).

    This class-level integration point is not explicitly speced by the
    design doc's 4-2 pseudocode (which only defines the two standalone
    functions above); grouping events by agent_id and emitting Findings is
    an implementation decision needed to satisfy the Detector interface
    from section 3-1. Per-agent grouping, thresholds, and the meta lookup
    are left to the caller (cli.py) since NormalizedEvent alone does not
    carry SubagentMeta -- run() operates on a single subagent's already
    correlated inputs when subagent_meta/parent_events are supplied via
    the `context` mechanism below.
    """

    @property
    def name(self) -> str:
        return "liveness"

    def __init__(
        self,
        *,
        stale_threshold_minutes: float = STALE_THRESHOLD_MINUTES_DEFAULT,
        stopped_threshold_minutes: float = STOPPED_THRESHOLD_MINUTES_DEFAULT,
    ) -> None:
        self.stale_threshold_minutes = stale_threshold_minutes
        self.stopped_threshold_minutes = stopped_threshold_minutes

    def run(self, events: list[NormalizedEvent], *, order_prompt: Optional[str] = None) -> list[Finding]:
        """Minimal single-transcript liveness check: reports whether the
        given event list (typically one subagent's transcript) is stale
        beyond STOPPED_THRESHOLD, using `now` as the current wall-clock
        time. This does not perform the parent-session cross-check
        (infer_completion_status) since that requires additional context
        (parent_events, subagent_meta) not available in the base Detector
        signature; cli.py orchestrates that richer check directly via
        infer_completion_status() when scanning full project directories.
        """
        if not events:
            return []

        from datetime import timezone

        now = datetime.now(timezone.utc)
        last_event = max(events, key=lambda e: e.timestamp)
        elapsed = now - last_event.timestamp

        if elapsed >= timedelta(minutes=self.stopped_threshold_minutes):
            return [
                Finding(
                    rule_id="LIVENESS-001",
                    severity=Severity.WARNING,
                    message=(
                        f"停止疑い: {int(elapsed.total_seconds() // 60)}分間無更新"
                        f"（閾値 {self.stopped_threshold_minutes}分）"
                    ),
                    evidence_event_uuids=[last_event.uuid],
                    judgement="判定不能",
                )
            ]
        return []
