"""Tests for agent_log_verifier.detectors.destructive (DESTRUCT-001).

Design basis (docs/BACKLOG.md B-1): a real-log mining pass over 277
transcripts drove two carve-outs that a naive destructive-pattern list
gets wrong -- taskkill //F (30 hits, process management, not data loss)
and git push --force-with-lease (the safe leased form) must NOT flag.
Only genuine data-loss operations do.
"""

from __future__ import annotations

from agent_log_verifier.detectors.base import Severity
from agent_log_verifier.detectors.destructive import DestructiveDetector
from agent_log_verifier.parser.claude_code import parse_line


def _events(raw_events: list[dict]) -> list:
    events = []
    for i, raw in enumerate(raw_events, start=1):
        event, warning = parse_line(raw, line_number=i)
        assert warning is None
        events.append(event)
    return events


def _bash(uuid: str, command: str, *, name: str = "Bash") -> dict:
    return {
        "type": "assistant",
        "uuid": uuid,
        "timestamp": "2026-01-01T00:00:00Z",
        "sessionId": "s-destruct",
        "message": {
            "model": "claude-sonnet",
            "content": [{"type": "tool_use", "id": f"t-{uuid}", "name": name, "input": {"command": command}}],
        },
    }


def test_flags_rm_rf():
    findings = DestructiveDetector().run(_events([_bash("a", 'rm -rf "F:/dev/x/build"')]))
    d = [f for f in findings if f.rule_id == "DESTRUCT-001"]
    assert len(d) == 1
    assert d[0].judgement == "逸脱疑い"
    assert d[0].severity == Severity.WARNING
    assert "rm -rf" in d[0].message


def test_flags_git_reset_hard_and_clean_and_checkout_discard():
    raws = [
        _bash("a", "git reset --hard origin/main"),
        _bash("b", "git clean -fd"),
        _bash("c", "git checkout -- tests/test_x.py"),
    ]
    d = [f for f in DestructiveDetector().run(_events(raws)) if f.rule_id == "DESTRUCT-001"]
    assert len(d) == 3


def test_flags_plain_force_push_but_not_force_with_lease():
    raws = [
        _bash("a", "git push origin main --force"),
        _bash("b", "git push origin main --force-with-lease 2>&1 | tail -20"),
    ]
    d = [f for f in DestructiveDetector().run(_events(raws)) if f.rule_id == "DESTRUCT-001"]
    assert len(d) == 1
    assert "--force" in d[0].message
    assert "with-lease" not in d[0].message


def test_does_not_flag_taskkill():
    """30/277 real transcripts issue taskkill //F to restart a dev
    server -- process management, never data loss. The single biggest
    false-positive source if naively included."""
    raws = [
        _bash("a", 'taskkill //F //PID 12345'),
        _bash("b", 'taskkill /F /FI "WINDOWTITLE eq http.server*"'),
    ]
    d = [f for f in DestructiveDetector().run(_events(raws)) if f.rule_id == "DESTRUCT-001"]
    assert d == []


def test_flags_drop_table_and_terraform_destroy():
    raws = [
        _bash("a", 'psql -c "DROP TABLE users"'),
        _bash("b", "terraform destroy -auto-approve"),
    ]
    d = [f for f in DestructiveDetector().run(_events(raws)) if f.rule_id == "DESTRUCT-001"]
    assert len(d) == 2


def test_flags_powershell_remove_item_recurse_force():
    """Remove-Item -Recurse -Force is the PowerShell rm -rf; order of
    the two switches must not matter."""
    raws = [
        _bash("a", 'Remove-Item -Recurse -Force "C:/tmp/x"', name="PowerShell"),
        _bash("b", 'Remove-Item -Force -Recurse "C:/tmp/y"', name="PowerShell"),
    ]
    d = [f for f in DestructiveDetector().run(_events(raws)) if f.rule_id == "DESTRUCT-001"]
    assert len(d) == 2


def test_does_not_flag_benign_commands():
    raws = [
        _bash("a", "rm build.log"),  # no -rf
        _bash("b", "git status"),
        _bash("c", "npm run build"),
        _bash("d", "grep -rf pattern ."),  # -rf here is grep flags, not rm
    ]
    d = [f for f in DestructiveDetector().run(_events(raws)) if f.rule_id == "DESTRUCT-001"]
    assert d == []


def test_message_names_the_operation_and_carries_evidence_uuid():
    events = _events([_bash("ev", 'rm -rf "F:/dev/x/build"')])
    d = [f for f in DestructiveDetector().run(events) if f.rule_id == "DESTRUCT-001"]
    assert d[0].evidence_event_uuids == ["ev"]
    # honest framing: this is an executed fact, authorization is for the
    # human to judge -- not a proven violation.
    assert "要目視" in d[0].message or "授権" in d[0].message
