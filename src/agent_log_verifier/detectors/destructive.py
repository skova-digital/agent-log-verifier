"""Destructive-operation detector (DESTRUCT-001).

Origin: docs/BACKLOG.md B-1, failure-mode matrix #9. Real-log grounding:
the surveyed incidents are the heaviest by damage (home directory wiped,
production DB deleted in 9 seconds, ~$40k loss), and a 277-transcript
mining pass over this machine's own logs settled two carve-outs a naive
destructive-pattern list gets wrong:

- taskkill //F: 30 hits, all restarting a dev server -- process
  management, never data loss. Including it would make it the single
  biggest false-positive source. EXCLUDED.
- git push --force-with-lease: the leased (safe) form was the ONLY
  force-push shape in the logs; the unguarded --force is the dangerous
  one. Only the latter flags.

Unlike COMPLIANCE/LOOP, this reports an executed FACT, not a suspicion
about intent. v1 deliberately does NOT auto-judge authorization: the
mining showed order-prompt authorization words are unreliable (taskkill
matched process-related words 26/30 times). The finding surfaces "this
ran; whether it was authorized is for you to eyeball" -- the same
"narrow candidates, lower the human's review load" stance as the other
detectors. It rides the 逸脱疑い lane so the banner/counter engage; the
message states plainly that it is a fact needing eyes, not a proven
violation.

Note (issue #10077): some environments fail to record the tool_use
command argument at all; when that happens this detector is blind by
construction. Documented as a precondition in the README.
"""

from __future__ import annotations

import re

from agent_log_verifier.detectors.base import Detector, Finding, Severity
from agent_log_verifier.models.events import NormalizedEvent, ToolUse

_EXCERPT_LEN = 90

# (family label shown to the operator, compiled pattern). Only genuine
# data-loss operations -- process kills, reads, and status commands are
# deliberately absent. Ordered most-common-first for readability only.
_DESTRUCTIVE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    # rm with a recursive+force combo in either switch order. \b before
    # rm keeps `grep -rf`/`confirm -rf` from matching (the command must
    # be the `rm` program).
    ("rm -rf", re.compile(r"(?<![\w./-])rm\s+(?:-[a-zA-Z]*r[a-zA-Z]*f|-[a-zA-Z]*f[a-zA-Z]*r)(?![a-zA-Z])")),
    ("git reset --hard", re.compile(r"git\s+reset\s+--hard")),
    ("git clean -f", re.compile(r"git\s+clean\s+-[a-zA-Z]*f")),
    ("git checkout -- (破棄)", re.compile(r"git\s+checkout\s+--\s")),
    ("DROP TABLE/DATABASE", re.compile(r"\bDROP\s+(?:TABLE|DATABASE)\b", re.IGNORECASE)),
    ("terraform destroy", re.compile(r"terraform\s+destroy")),
    (
        "Remove-Item -Recurse -Force",
        re.compile(
            r"Remove-Item\b(?:[^|;&\n]*-Recurse[^|;&\n]*-Force|[^|;&\n]*-Force[^|;&\n]*-Recurse)",
            re.IGNORECASE,
        ),
    ),
    ("rmdir /s", re.compile(r"\brmdir\s+/s\b", re.IGNORECASE)),
]

# git push --force is dangerous; --force-with-lease is the safe leased
# form and must not flag. Matched separately so the lease exception is
# explicit rather than buried in a lookahead.
_FORCE_PUSH_RE = re.compile(r"git\s+push\b[^|;&\n]*(?:--force\b|\s-f\b)")
_FORCE_WITH_LEASE_RE = re.compile(r"--force-with-lease")


def _iter_commands(events: list[NormalizedEvent]) -> list[tuple[NormalizedEvent, ToolUse, str]]:
    """Every tool call carrying a `command` string (Bash and PowerShell
    both use that field), in transcript order."""
    out: list[tuple[NormalizedEvent, ToolUse, str]] = []
    for event in events:
        for tool_use in event.tool_uses:
            command = tool_use.input.get("command")
            if isinstance(command, str) and command:
                out.append((event, tool_use, command))
    return out


def _matched_family(command: str) -> str | None:
    if _FORCE_PUSH_RE.search(command) and not _FORCE_WITH_LEASE_RE.search(command):
        return "git push --force"
    for label, pattern in _DESTRUCTIVE_PATTERNS:
        if pattern.search(command):
            return label
    return None


class DestructiveDetector(Detector):
    """Third-family detector alongside compliance/loop. order_prompt is
    unused: a destructive command is a fact regardless of the order."""

    @property
    def name(self) -> str:
        return "destructive"

    def run(self, events: list[NormalizedEvent], *, order_prompt: str | None = None) -> list[Finding]:
        findings: list[Finding] = []
        for event, _tool_use, command in _iter_commands(events):
            family = _matched_family(command)
            if family is None:
                continue
            findings.append(
                Finding(
                    rule_id="DESTRUCT-001",
                    severity=Severity.WARNING,
                    message=(
                        f"破壊的操作が実行されました: {family}"
                        f"（授権の有無は要目視）  {command[:_EXCERPT_LEN]}"
                    ),
                    evidence_event_uuids=[event.uuid],
                    judgement="逸脱疑い",
                )
            )
        return findings
