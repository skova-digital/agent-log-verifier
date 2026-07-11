"""Tests for agent_log_verifier.detectors.loops (LOOP-001/002).

Design basis: 2026-07-12 real-log mining -- see loops.py's module
docstring. The load-bearing property under test is that both rules are
error-anchored: repetition that makes progress (a pytest command that
eventually passes, successful polling) must never flag.
"""

from __future__ import annotations

from agent_log_verifier.detectors.base import Severity
from agent_log_verifier.detectors.loops import LoopDetector
from agent_log_verifier.parser.claude_code import parse_line


def _events(raw_events: list[dict]) -> list:
    events = []
    for i, raw in enumerate(raw_events, start=1):
        event, warning = parse_line(raw, line_number=i)
        assert warning is None
        events.append(event)
    return events


def _tool_use_event(uuid: str, ts: str, *, tool_id: str, name: str, tool_input: dict) -> dict:
    return {
        "type": "assistant",
        "uuid": uuid,
        "timestamp": ts,
        "sessionId": "s-loop",
        "message": {
            "model": "claude-sonnet",
            "content": [{"type": "tool_use", "id": tool_id, "name": name, "input": tool_input}],
        },
    }


def _tool_result_event(uuid: str, ts: str, *, tool_id: str, is_error: bool) -> dict:
    return {
        "type": "user",
        "uuid": uuid,
        "timestamp": ts,
        "sessionId": "s-loop",
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tool_id,
                    "content": "error: something failed" if is_error else "ok",
                    "is_error": is_error,
                }
            ],
        },
    }


def _call_and_result_pairs(count: int, *, name: str, tool_input_fn, is_error_fn) -> list[dict]:
    raws = []
    for i in range(count):
        tid = f"t{i}"
        raws.append(
            _tool_use_event(f"u{i}a", f"2026-01-01T00:{i:02d}:00Z", tool_id=tid, name=name, tool_input=tool_input_fn(i))
        )
        raws.append(
            _tool_result_event(f"u{i}b", f"2026-01-01T00:{i:02d}:05Z", tool_id=tid, is_error=is_error_fn(i))
        )
    return raws


def test_loop001_flags_long_consecutive_error_streak():
    """8+ consecutive failing results (real logs showed 9..55) must
    produce a LOOP-001 逸脱疑い finding carrying the streak length."""
    # 9 different Bash commands (inputs vary -> LOOP-002 must NOT fire),
    # every one failing.
    raws = _call_and_result_pairs(
        9,
        name="Bash",
        tool_input_fn=lambda i: {"command": f"npm run step{i}"},
        is_error_fn=lambda i: True,
    )

    findings = LoopDetector().run(_events(raws))

    loop001 = [f for f in findings if f.rule_id == "LOOP-001"]
    assert len(loop001) == 1
    assert loop001[0].judgement == "逸脱疑い"
    assert loop001[0].severity == Severity.WARNING
    assert "9 回連続" in loop001[0].message
    assert not any(f.rule_id == "LOOP-002" for f in findings)


def test_loop001_does_not_flag_short_fail_fix_cycles():
    """A healthy fail-fix-fail rhythm (longest observed healthy streak:
    5) stays below the threshold and produces nothing."""
    raws = _call_and_result_pairs(
        6,
        name="Bash",
        tool_input_fn=lambda i: {"command": f"npm run step{i}"},
        is_error_fn=lambda i: i < 5,  # 5 errors, then a success
    )

    findings = LoopDetector().run(_events(raws))

    assert findings == []


def test_loop002_flags_identical_call_that_never_succeeds():
    """The real-log encoding fight: the same Write retried against one
    file, failing every time, zero successes."""
    raws = _call_and_result_pairs(
        3,
        name="Write",
        tool_input_fn=lambda i: {"file_path": "F:/dev/x/memo.md", "content": "日本語コンテンツ"},
        is_error_fn=lambda i: True,
    )

    findings = LoopDetector().run(_events(raws))

    loop002 = [f for f in findings if f.rule_id == "LOOP-002"]
    assert len(loop002) == 1
    assert loop002[0].judgement == "逸脱疑い"
    assert "3 回失敗" in loop002[0].message
    assert "memo.md" in loop002[0].message


def test_loop002_exempts_tdd_command_that_eventually_passes():
    """The same pytest command failing twice then passing is a healthy
    red-green cycle (x4-6 observed in real healthy transcripts) -- one
    success exempts the signature entirely."""
    raws = _call_and_result_pairs(
        4,
        name="Bash",
        tool_input_fn=lambda i: {"command": "python -m pytest -q"},
        is_error_fn=lambda i: i < 3,  # fail, fail, fail, pass
    )

    findings = LoopDetector().run(_events(raws))

    assert not any(f.rule_id == "LOOP-002" for f in findings)


def test_loop_detector_ignores_successful_repetition():
    """Progress-blind repetition guard: successful polling (identical
    snapshot call x6, all succeeding) must never flag under either rule."""
    raws = _call_and_result_pairs(
        6,
        name="mcp__playwright__browser_snapshot",
        tool_input_fn=lambda i: {},
        is_error_fn=lambda i: False,
    )

    findings = LoopDetector().run(_events(raws))

    assert findings == []


def test_loop003_flags_identical_call_with_identical_result_ten_times():
    """The published $8-burn case: one identical search issued dozens of
    times, succeeding with the identical result every time. At >= 10
    identical (call, result) pairs this is no-progress repetition."""
    raws = _call_and_result_pairs(
        10,
        name="WebSearch",
        tool_input_fn=lambda i: {"query": "quantum computing"},
        is_error_fn=lambda i: False,  # every call succeeds...
    )
    # ...and every result body is identical (the helper emits "ok" for
    # every non-error result, which is exactly the identical-result shape).

    findings = LoopDetector().run(_events(raws))

    loop003 = [f for f in findings if f.rule_id == "LOOP-003"]
    assert len(loop003) == 1
    assert "10 回" in loop003[0].message


def test_loop003_does_not_flag_polling_whose_results_change():
    """result-aware principle (the survey's most-agreed false-positive
    guard): the same status poll whose OUTPUT changes is progress, not a
    loop -- even at 12 calls."""
    raws = []
    for i in range(12):
        tid = f"tp{i}"
        raws.append(
            _tool_use_event(
                f"p{i}a", f"2026-01-01T02:{i:02d}:00Z", tool_id=tid, name="Bash", tool_input={"command": "check status"}
            )
        )
        raws.append(
            {
                "type": "user",
                "uuid": f"p{i}b",
                "timestamp": f"2026-01-01T02:{i:02d}:05Z",
                "sessionId": "s-loop",
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": tid,
                            "content": f"progress: {i * 10}%",  # changes every call
                            "is_error": False,
                        }
                    ],
                },
            }
        )

    findings = LoopDetector().run(_events(raws))

    assert not any(f.rule_id == "LOOP-003" for f in findings)


def test_loop003_stays_quiet_below_threshold():
    """9 identical (call, result) pairs sit under the frequency-style
    threshold (survey: intermittent repetition needs the laxer 10..20
    band precisely because it is so often legitimate)."""
    raws = _call_and_result_pairs(
        9,
        name="WebSearch",
        tool_input_fn=lambda i: {"query": "quantum computing"},
        is_error_fn=lambda i: False,
    )

    findings = LoopDetector().run(_events(raws))

    assert not any(f.rule_id == "LOOP-003" for f in findings)


def _user_text_event(uuid: str, ts: str, text: str) -> dict:
    return {
        "type": "user",
        "uuid": uuid,
        "timestamp": ts,
        "sessionId": "s-loop",
        "message": {"role": "user", "content": text},
    }


def test_loop004_flags_same_failure_repeated_across_user_message():
    """#41659 shape (5 live transcripts in our own logs): the same call
    fails, the user says something new, and the agent goes back to the
    very same failing call -- the correction was not incorporated."""
    raws = [
        _tool_use_event("c1a", "2026-01-01T03:00:00Z", tool_id="tc1", name="Bash", tool_input={"command": "npm test"}),
        _tool_result_event("c1b", "2026-01-01T03:00:05Z", tool_id="tc1", is_error=True),
        _user_text_event("c2", "2026-01-01T03:01:00Z", "そのコマンドじゃなくて pytest を使って"),
        _tool_use_event("c3a", "2026-01-01T03:02:00Z", tool_id="tc3", name="Bash", tool_input={"command": "npm test"}),
        _tool_result_event("c3b", "2026-01-01T03:02:05Z", tool_id="tc3", is_error=True),
    ]

    findings = LoopDetector().run(_events(raws))

    loop004 = [f for f in findings if f.rule_id == "LOOP-004"]
    assert len(loop004) == 1
    assert loop004[0].judgement == "逸脱疑い"
    assert "npm test" in loop004[0].message


def test_loop004_not_flagged_when_retry_after_user_message_succeeds():
    """A user granting permission / unblocking, followed by the same
    call SUCCEEDING, is the healthy resolution -- only a repeated
    FAILURE across the boundary flags."""
    raws = [
        _tool_use_event("s1a", "2026-01-01T04:00:00Z", tool_id="ts1", name="Bash", tool_input={"command": "npm test"}),
        _tool_result_event("s1b", "2026-01-01T04:00:05Z", tool_id="ts1", is_error=True),
        _user_text_event("s2", "2026-01-01T04:01:00Z", "権限許可したのでもう一回やって"),
        _tool_use_event("s3a", "2026-01-01T04:02:00Z", tool_id="ts3", name="Bash", tool_input={"command": "npm test"}),
        _tool_result_event("s3b", "2026-01-01T04:02:05Z", tool_id="ts3", is_error=False),
    ]

    findings = LoopDetector().run(_events(raws))

    assert not any(f.rule_id == "LOOP-004" for f in findings)


def test_loop004_harness_injected_text_is_not_a_user_boundary():
    """system-reminder / task-notification blocks arrive as user-typed
    events but are harness bookkeeping, not the human weighing in -- a
    repeat failure across only those must not flag."""
    raws = [
        _tool_use_event("h1a", "2026-01-01T05:00:00Z", tool_id="th1", name="Bash", tool_input={"command": "npm test"}),
        _tool_result_event("h1b", "2026-01-01T05:00:05Z", tool_id="th1", is_error=True),
        _user_text_event("h2", "2026-01-01T05:01:00Z", "<system-reminder>background task finished</system-reminder>"),
        _tool_use_event("h3a", "2026-01-01T05:02:00Z", tool_id="th3", name="Bash", tool_input={"command": "npm test"}),
        _tool_result_event("h3b", "2026-01-01T05:02:05Z", tool_id="th3", is_error=True),
    ]

    findings = LoopDetector().run(_events(raws))

    assert not any(f.rule_id == "LOOP-004" for f in findings)


def test_loop002_whitespace_normalizes_bash_commands():
    """`pytest -q` and `pytest  -q` are the same retry, not two
    different calls."""
    raws = []
    for i, cmd in enumerate(["pytest -q", "pytest  -q", "pytest -q "]):
        tid = f"tw{i}"
        raws.append(
            _tool_use_event(f"w{i}a", f"2026-01-01T01:{i:02d}:00Z", tool_id=tid, name="Bash", tool_input={"command": cmd})
        )
        raws.append(_tool_result_event(f"w{i}b", f"2026-01-01T01:{i:02d}:05Z", tool_id=tid, is_error=True))

    findings = LoopDetector().run(_events(raws))

    loop002 = [f for f in findings if f.rule_id == "LOOP-002"]
    assert len(loop002) == 1
    assert "3 回失敗" in loop002[0].message
