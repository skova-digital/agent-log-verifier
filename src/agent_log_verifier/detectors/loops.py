"""Loop detector: repetition-without-progress detection (LOOP-001/002).

Origin: 企画書の案I（ループ検出）. Grounded in a real-log mining pass
(2026-07-12, 277 transcripts of this machine's own project directory)
rather than in guessed heuristics. The mining's central finding:

    repetition alone is NOT a loop signal -- healthy work repeats
    constantly (pytest re-runs in a red-green cycle x4-6, browser
    scroll/snapshot polling x3-4, iterative edits to one file x5-7).
    What separated every real stuck session from healthy ones was
    repetition that KEEPS FAILING: the observed genuine loops were
    consecutive is_error streaks of 9/20/21/36/38/51/55 results, and
    identical calls that failed every time they were issued (a Write
    retried 4x + the same recovery command 5x against one file's
    encoding, with zero successes).

Both rules are therefore error-anchored, which structurally exempts
progress-making repetition from ever flagging:

- LOOP-001 (error streak): >= _ERROR_STREAK_THRESHOLD consecutive
  tool_results with is_error. Threshold 8 catches 7 of the 8 real
  streaks observed (9..55) while staying above healthy fail-fix-fail
  cycles (longest observed in healthy transcripts: 5).
- LOOP-002 (fruitless identical retry): the same call (same tool, same
  canonical input signature) failed >= _FRUITLESS_RETRY_THRESHOLD times
  AND never once succeeded in the transcript. A TDD loop re-running one
  pytest command is exempt the moment it passes once; polling/scroll
  repeats are exempt because they succeed.

Like LivenessDetector's stall check, this detector emits findings only
when something is wrong -- a clean transcript contributes zero rows
(352 "遵守" rows per scan would be noise, not signal).
"""

from __future__ import annotations

import hashlib
import json

from agent_log_verifier.detectors.base import Detector, Finding, Severity
from agent_log_verifier.models.events import LogEventType, NormalizedEvent, ToolUse

_ERROR_STREAK_THRESHOLD = 8
_FRUITLESS_RETRY_THRESHOLD = 3

# LOOP-003: same call + same RESULT, repeatedly succeeding -- "no
# progress" repetition (a research agent issuing one identical search 34
# times, burning $8, is the canonical published example). Threshold and
# design follow the external survey (research/reports/2026-07-12_agent-
# loop-causes.md): consecutive exact-repeat detectors converge on N=3,
# but frequency-style detectors that tolerate interleaving run at N=10..20
# (OpenClaw: 10 warn / 20 block), because intermittent repetition is far
# more often legitimate (polling, staged retries). We are a post-hoc
# review tool, not a blocker, so the lower end (10) as a WARNING is
# appropriate. Comparing RESULT hashes -- not call counts -- is the
# survey's single most-agreed false-positive principle ("result-aware
# detection"): a poll whose status output changes never flags.
_NO_PROGRESS_REPEAT_THRESHOLD = 10

_EXCERPT_LEN = 80


def _input_signature(tool_use: ToolUse) -> str:
    """Canonical 'is this the same call again?' key. Bash commands are
    whitespace-normalized; Edit/Write compare file + the head of the
    old/new payload (a retry with an identical failing edit matches even
    if a long payload differs past the head); everything else uses the
    canonical-JSON head of the input."""
    if tool_use.name == "Bash":
        basis = " ".join(str(tool_use.input.get("command", "")).split())
    elif tool_use.name in ("Edit", "Write"):
        basis = json.dumps(
            {
                "f": tool_use.input.get("file_path", ""),
                "o": str(tool_use.input.get("old_string", ""))[:120],
                "n": str(tool_use.input.get("new_string", tool_use.input.get("content", "")))[:120],
            },
            sort_keys=True,
            ensure_ascii=False,
        )
    else:
        basis = json.dumps(tool_use.input, sort_keys=True, ensure_ascii=False, default=str)[:400]
    return tool_use.name + ":" + hashlib.sha1(basis.encode("utf-8", "replace")).hexdigest()[:12]


def _call_excerpt(tool_use: ToolUse) -> str:
    """Short human-readable identification of a call for messages."""
    if tool_use.name == "Bash":
        text = str(tool_use.input.get("command", ""))
    elif "file_path" in tool_use.input:
        text = str(tool_use.input.get("file_path", ""))
    else:
        text = json.dumps(tool_use.input, ensure_ascii=False, default=str)
    return text[:_EXCERPT_LEN]


def _detect_error_streaks(events: list[NormalizedEvent]) -> list[Finding]:
    """LOOP-001: consecutive is_error tool_results, transcript order."""
    findings: list[Finding] = []
    streak = 0
    streak_event_uuids: list[str] = []
    best = 0
    best_uuids: list[str] = []

    for event in events:
        for result in event.tool_results:
            if result.is_error:
                streak += 1
                streak_event_uuids.append(event.uuid)
            else:
                streak = 0
                streak_event_uuids = []
            if streak > best:
                best = streak
                best_uuids = list(streak_event_uuids)

    if best >= _ERROR_STREAK_THRESHOLD:
        findings.append(
            Finding(
                rule_id="LOOP-001",
                severity=Severity.WARNING,
                message=(
                    f"ループ疑い: ツール実行の失敗が {best} 回連続"
                    f"（しきい値 {_ERROR_STREAK_THRESHOLD}）。同じ壁に当たり続けていた可能性"
                ),
                # first/last of the streak suffice for tracing; the full
                # list can run to dozens of uuids.
                evidence_event_uuids=list(dict.fromkeys([best_uuids[0], best_uuids[-1]])),
                judgement="逸脱疑い",
            )
        )
    return findings


def _detect_fruitless_retries(events: list[NormalizedEvent]) -> list[Finding]:
    """LOOP-002: same-signature calls that failed >= threshold times and
    never once succeeded."""
    sig_by_tool_use_id: dict[str, str] = {}
    tool_use_by_sig: dict[str, ToolUse] = {}
    for event in events:
        for tool_use in event.tool_uses:
            sig = _input_signature(tool_use)
            sig_by_tool_use_id[tool_use.id] = sig
            tool_use_by_sig.setdefault(sig, tool_use)

    failures: dict[str, int] = {}
    successes: dict[str, int] = {}
    failure_event_uuids: dict[str, list[str]] = {}
    for event in events:
        for result in event.tool_results:
            result_sig = sig_by_tool_use_id.get(result.tool_use_id or "")
            if result_sig is None:
                continue
            sig = result_sig
            if result.is_error:
                failures[sig] = failures.get(sig, 0) + 1
                failure_event_uuids.setdefault(sig, []).append(event.uuid)
            else:
                successes[sig] = successes.get(sig, 0) + 1

    findings: list[Finding] = []
    for sig, fail_count in sorted(failures.items(), key=lambda kv: -kv[1]):
        if fail_count < _FRUITLESS_RETRY_THRESHOLD or successes.get(sig, 0) > 0:
            continue
        tool_use = tool_use_by_sig[sig]
        findings.append(
            Finding(
                rule_id="LOOP-002",
                severity=Severity.WARNING,
                message=(
                    f"ループ疑い: 同一の {tool_use.name} 呼び出しが {fail_count} 回失敗し、"
                    f"一度も成功していない（{_call_excerpt(tool_use)}）"
                ),
                evidence_event_uuids=failure_event_uuids.get(sig, [])[:4],
                judgement="逸脱疑い",
            )
        )
    return findings


def _is_genuine_user_text(event: NormalizedEvent) -> bool:
    """True for an event carrying text the HUMAN actually typed --
    harness-injected blocks (<system-reminder>, <task-notification>,
    any leading-tag block) arrive as user-typed events but are
    bookkeeping, not the human weighing in."""
    if event.type != LogEventType.USER or not event.raw_user_content:
        return False
    text = event.raw_user_content.strip()
    if not text or text.startswith("<"):
        return False
    return "<system-reminder>" not in text and "<task-notification>" not in text


def _detect_correction_ignored_retries(events: list[NormalizedEvent]) -> list[Finding]:
    """LOOP-004: the same call failed BEFORE a genuine user message and
    failed again AFTER it -- whatever the user said, the agent went back
    to the identical failing call. External evidence: Claude Code issue
    #41659 (the retry path does not re-read the user's correction);
    internal evidence: 5 of 277 mined transcripts show this shape. A
    success after the boundary is the healthy resolution (permission
    granted, environment fixed) and never flags."""
    sig_by_tool_use_id: dict[str, str] = {}
    tool_use_by_sig: dict[str, ToolUse] = {}
    for event in events:
        for tool_use in event.tool_uses:
            sig = _input_signature(tool_use)
            sig_by_tool_use_id[tool_use.id] = sig
            tool_use_by_sig.setdefault(sig, tool_use)

    findings: list[Finding] = []
    flagged: set[str] = set()
    failed_before_boundary: set[str] = set()
    failed_since_boundary: set[str] = set()
    any_boundary_seen = False

    for event in events:
        if _is_genuine_user_text(event):
            failed_before_boundary |= failed_since_boundary
            failed_since_boundary = set()
            any_boundary_seen = True
            continue
        for result in event.tool_results:
            result_sig = sig_by_tool_use_id.get(result.tool_use_id or "")
            if result_sig is None or not result.is_error:
                continue
            if any_boundary_seen and result_sig in failed_before_boundary and result_sig not in flagged:
                flagged.add(result_sig)
                tool_use = tool_use_by_sig[result_sig]
                findings.append(
                    Finding(
                        rule_id="LOOP-004",
                        severity=Severity.WARNING,
                        message=(
                            f"ループ疑い: ユーザーの発言を挟んで、同一の {tool_use.name} 呼び出しが"
                            f"再び失敗（訂正・指示が反映されていない可能性）（{_call_excerpt(tool_use)}）"
                        ),
                        evidence_event_uuids=[event.uuid],
                        judgement="逸脱疑い",
                    )
                )
            failed_since_boundary.add(result_sig)

    return findings


def _result_content_hash(content: object) -> str:
    """Canonical hash of a tool result body (str or block list)."""
    basis = json.dumps(content, sort_keys=True, ensure_ascii=False, default=str)[:2000]
    return hashlib.sha1(basis.encode("utf-8", "replace")).hexdigest()[:12]


def _detect_no_progress_repeats(events: list[NormalizedEvent]) -> list[Finding]:
    """LOOP-003: the same call succeeding >= threshold times with the
    IDENTICAL result every time. Failing results are excluded here (they
    belong to LOOP-001/002); results that change between calls -- a poll
    making progress, a re-read after edits -- never flag."""
    sig_by_tool_use_id: dict[str, str] = {}
    tool_use_by_sig: dict[str, ToolUse] = {}
    for event in events:
        for tool_use in event.tool_uses:
            sig = _input_signature(tool_use)
            sig_by_tool_use_id[tool_use.id] = sig
            tool_use_by_sig.setdefault(sig, tool_use)

    repeat_counts: dict[tuple[str, str], int] = {}
    repeat_event_uuids: dict[tuple[str, str], list[str]] = {}
    for event in events:
        for result in event.tool_results:
            if result.is_error:
                continue
            result_sig: str | None = sig_by_tool_use_id.get(result.tool_use_id or "")
            if result_sig is None:
                continue
            key = (result_sig, _result_content_hash(result.content))
            repeat_counts[key] = repeat_counts.get(key, 0) + 1
            repeat_event_uuids.setdefault(key, []).append(event.uuid)

    findings: list[Finding] = []
    flagged_sigs: set[str] = set()
    for (sig, _content_hash), count in sorted(repeat_counts.items(), key=lambda kv: -kv[1]):
        if count < _NO_PROGRESS_REPEAT_THRESHOLD or sig in flagged_sigs:
            continue
        flagged_sigs.add(sig)
        tool_use = tool_use_by_sig[sig]
        findings.append(
            Finding(
                rule_id="LOOP-003",
                severity=Severity.WARNING,
                message=(
                    f"ループ疑い: 同一の {tool_use.name} 呼び出しが {count} 回、毎回まったく同じ結果"
                    f"（進捗のない反復。ポーリングの可能性もあるため要目視）（{_call_excerpt(tool_use)}）"
                ),
                evidence_event_uuids=repeat_event_uuids[(sig, _content_hash)][:4],
                judgement="逸脱疑い",
            )
        )
    return findings


class LoopDetector(Detector):
    """企画書4-1の検出器プラグイン層に沿った3つ目の Detector（base.py の
    docstring が最初から名指ししていた LoopDetector の実体化）。order_prompt
    は使わない（ループはどんな発注の下でもループ）。"""

    @property
    def name(self) -> str:
        return "loop"

    def run(self, events: list[NormalizedEvent], *, order_prompt: str | None = None) -> list[Finding]:
        return (
            _detect_error_streaks(events)
            + _detect_fruitless_retries(events)
            + _detect_no_progress_repeats(events)
            + _detect_correction_ignored_retries(events)
        )
