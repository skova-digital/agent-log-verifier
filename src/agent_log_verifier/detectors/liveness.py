"""Liveness detector: minimal running/stopped-suspected/completed inference.

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 4-2 (is_running / infer_completion_status algorithms and
threshold defaults).
"""

from __future__ import annotations

from datetime import datetime, timedelta, UTC
from typing import Literal

from agent_log_verifier.detectors.base import Detector, Finding, Severity
from agent_log_verifier.models.events import LogEventType, NormalizedEvent, SubagentMeta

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


def _parent_has_task_notification(
    parent_events: list[NormalizedEvent],
    *,
    agent_id: str | None,
    tool_use_id: str | None,
) -> bool:
    """Background subagents report completion to the parent session as a
    `<task-notification>` block inside a plain user event -- NOT as a
    tool_result. The original tool_result-only correlation therefore
    misclassified every finished background agent as stopped_suspected
    (observed: an agent that had plainly delivered its report 16 minutes
    earlier still showed as 停止疑い).

    Real-log shape (verified 2026-07-11 against this machine's own
    transcripts, 453 completed + 7 failed notifications):

        <task-notification>\\n<task-id>a4587...</task-id>\\n
        <tool-use-id>toolu_019B...</tool-use-id>\\n...<status>completed</status>

    Two correlation keys are matched, either one suffices:
    - `<task-id>{agent_id}</task-id>` -- agent_id read off the subagent's
      own events;
    - `<tool-use-id>{tool_use_id}</tool-use-id>` -- the spawning Task
      call's id from .meta.json, covering transcripts whose events carry
      no agentId field.

    A `<status>failed</status>` notification also counts: LIVENESS-001's
    question is "is anything silently stuck?", and a failure the parent
    was notified of is not a silent stall (success/failure verdicts are
    COMPLIANCE territory). This matching is the machine equivalent of
    "そっちで確認して" -- zero-token self-correction.
    """
    needles = []
    if agent_id:
        needles.append(f"<task-id>{agent_id}</task-id>")
    if tool_use_id:
        needles.append(f"<tool-use-id>{tool_use_id}</tool-use-id>")
    if not needles:
        return False
    return any(
        event.raw_user_content is not None
        and any(needle in event.raw_user_content for needle in needles)
        for event in parent_events
    )


def _ended_with_final_response(subagent_events: list[NormalizedEvent]) -> bool:
    """A subagent that finished normally ends its transcript with a final
    assistant message that carries no tool calls (the closing report).
    One that died mid-flight ends on a tool_use awaiting its result, or
    on a user/tool_result event awaiting the next assistant turn.
    Trailing attachment/system bookkeeping events are skipped: only the
    last *conversational* event decides.
    """
    for event in reversed(subagent_events):
        if event.type == LogEventType.ASSISTANT:
            return not event.tool_uses
        if event.type == LogEventType.USER:
            return False
    return False


def infer_completion_status(
    *,
    subagent_events: list[NormalizedEvent],
    parent_events: list[NormalizedEvent],
    subagent_meta: SubagentMeta,
    now: datetime,
    stale_threshold_minutes: float = STALE_THRESHOLD_MINUTES_DEFAULT,
) -> CompletionStatus:
    """Design doc 4-2, extended with two zero-cost auto-corrections:

    1. parent tool_result matching subagent_meta.tool_use_id (original)
    2. parent task-notification carrying this agent's task-id (background
       agents complete this way; see _parent_has_task_notification)
    3. transcript shape: ends with a final no-tool assistant response
       (see _ended_with_final_response)

    Any one of these counts as "completed". Only when none applies does
    the status fall through to stopped_suspected (correlatable) or
    unknown (no tool_use_id AND no shape/notification evidence).
    """
    if is_running(subagent_events, now=now, stale_threshold_minutes=stale_threshold_minutes):
        return "running"

    corresponding_tool_use_id = subagent_meta.tool_use_id
    if corresponding_tool_use_id is not None:
        parent_tool_result_found = any(
            tr.tool_use_id == corresponding_tool_use_id
            for event in parent_events
            for tr in event.tool_results
        )
        if parent_tool_result_found:
            return "completed"

    agent_id = next((e.agent_id for e in subagent_events if e.agent_id), None)
    if _parent_has_task_notification(
        parent_events, agent_id=agent_id, tool_use_id=corresponding_tool_use_id
    ):
        return "completed"

    if _ended_with_final_response(subagent_events):
        return "completed"

    if corresponding_tool_use_id is None:
        return "unknown"
    return "stopped_suspected"


# CompletionStatus -> Finding severity. "running" and "completed" are the
# expected/good outcomes (INFO); "stopped_suspected" and "unknown" both
# warrant operator attention (WARNING) -- "unknown" specifically because
# a judgement failure (no toolUseId to correlate against the parent
# session) is itself worth flagging, not because it implies a problem
# with the subagent.
_SEVERITY_BY_STATUS: dict[CompletionStatus, Severity] = {
    "running": Severity.INFO,
    "completed": Severity.INFO,
    "stopped_suspected": Severity.WARNING,
    "unknown": Severity.WARNING,
}

# Design doc 5-3 CLI sample markers.
_CLI_MARKER_BY_STATUS: dict[CompletionStatus, str] = {
    "running": "RUNNING",
    "completed": "COMPLETED",
    "stopped_suspected": "STOPPED?",
    "unknown": "UNKNOWN",
}


def build_liveness_finding(
    *,
    agent_label: str,
    subagent_events: list[NormalizedEvent],
    parent_events: list[NormalizedEvent],
    subagent_meta: SubagentMeta,
    now: datetime,
    stale_threshold_minutes: float = STALE_THRESHOLD_MINUTES_DEFAULT,
) -> Finding:
    """Wrap infer_completion_status()'s CompletionStatus result into a
    Finding whose `judgement` field is the exact status string (design
    doc 5-3's CLI sample shows a 3/4-value RUNNING/STOPPED?/COMPLETED
    marker per subagent), rather than the previous fixed
    judgement="判定不能" that LivenessDetector.run() alone could produce
    (that method has no access to parent_events/subagent_meta -- see its
    own docstring). cli.py calls this once per discovered subagent after
    correlating its parent session and reading its .meta.json.
    """
    status = infer_completion_status(
        subagent_events=subagent_events,
        parent_events=parent_events,
        subagent_meta=subagent_meta,
        now=now,
        stale_threshold_minutes=stale_threshold_minutes,
    )

    last_event = max(subagent_events, key=lambda e: e.timestamp) if subagent_events else None
    marker = _CLI_MARKER_BY_STATUS[status]

    # Every status carries the last-activity age when it is knowable --
    # the dashboard's 最終更新 column reads it from this message, and a
    # completed/unknown row with no timestamp renders as an uninformative
    # "-" (monitoring-UI research: relative timestamps on every row are
    # the norm; see 2026-07-11_monitoring-ui-patterns.md).
    elapsed_note = ""
    if last_event is not None:
        elapsed_minutes = int((now - last_event.timestamp).total_seconds() // 60)
        elapsed_note = f"  最終更新: {elapsed_minutes}分前"

    if status == "stopped_suspected":
        message = f"{marker} {agent_label} ({subagent_meta.agent_type}){elapsed_note}  [!] stopped_suspected"
    elif status == "unknown":
        message = f"{marker} {agent_label} ({subagent_meta.agent_type}){elapsed_note}  完了推測不能（toolUseId 欠落）"
    elif status == "completed":
        message = f"{marker} {agent_label} ({subagent_meta.agent_type}){elapsed_note}  親セッション側で完了確認済み"
    else:  # running
        message = f"{marker} {agent_label} ({subagent_meta.agent_type}){elapsed_note}  実行中"

    return Finding(
        rule_id="LIVENESS-001",
        severity=_SEVERITY_BY_STATUS[status],
        message=message,
        evidence_event_uuids=[last_event.uuid] if last_event is not None else [],
        judgement=status,
    )


class LivenessDetector(Detector):
    """Design doc section 3-2 names LivenessDetector as one of the two
    v0.1 detectors, alongside ComplianceDetector, both conforming to the
    same Detector interface (section 3-1).

    Review-fix note (python-reviewer HIGH, 2026-07-11): this class's
    run() method is a single-transcript-only staleness check (it cannot
    perform the parent-session cross-check infer_completion_status()
    needs, since Detector.run()'s signature has no way to receive
    parent_events/subagent_meta). Prior to this fix, run() was ALSO the
    only liveness logic cli.py actually invoked (via DetectorRegistry),
    despite this docstring/run()'s own docstring claiming "cli.py
    orchestrates that richer check directly" -- that orchestration did
    not yet exist. It now does: cli.py's run_scan() no longer registers
    LivenessDetector into its DetectorRegistry at all; it calls
    build_liveness_finding() (which calls infer_completion_status())
    directly for each discovered subagent, after locating that
    subagent's parent session JSONL and reading its .meta.json. See
    cli.py's module docstring for the full orchestration description.

    This class is kept as a standalone, registry-compatible fallback for
    callers that only have a single already-in-hand event list and no
    parent-session context available (e.g. ad hoc/library use of
    DetectorRegistry outside of the alv CLI) -- its judgement is
    deliberately fixed at "判定不能" (undeterminable) rather than one of
    the 4 CompletionStatus values, since without parent_events/
    subagent_meta it genuinely cannot distinguish stopped_suspected from
    completed from unknown.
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

    def run(self, events: list[NormalizedEvent], *, order_prompt: str | None = None) -> list[Finding]:
        """Minimal single-transcript liveness check: reports whether the
        given event list (typically one subagent's transcript) is stale
        beyond STOPPED_THRESHOLD, using `now` as the current wall-clock
        time. Genuinely cannot perform the parent-session cross-check
        (infer_completion_status) since that requires additional context
        (parent_events, subagent_meta) this method's signature has no way
        to receive -- see the class docstring above for where that
        richer check is actually invoked (cli.py's run_scan(), calling
        build_liveness_finding() directly, bypassing this class
        entirely).
        """
        if not events:
            return []

        now = datetime.now(UTC)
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
