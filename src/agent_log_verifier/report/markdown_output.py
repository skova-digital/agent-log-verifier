"""Markdown report renderer (for file output / recordkeeping).

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 5-3 (markdown sample output).
"""

from __future__ import annotations

from datetime import datetime, timezone

from agent_log_verifier.detectors.base import Finding


def render_markdown(
    *,
    scan_target: str,
    sessions: dict[str, int],
    findings: dict[str, list[Finding]],
    generated_at: datetime | None = None,
) -> str:
    """Design doc 5-3 markdown sample: title, metadata bullets, then one
    section+table per detector.
    """
    if generated_at is None:
        generated_at = datetime.now(timezone.utc)

    lines: list[str] = []
    lines.append("# agent-log-verifier scan report")
    lines.append("")
    lines.append(f"- 対象: `{scan_target}`")
    lines.append(f"- 生成日時: {generated_at.isoformat()}")
    session_desc = " / ".join(f"{name} {count}" for name, count in sessions.items())
    lines.append(f"- セッション数: {session_desc}")
    lines.append("")

    for detector_name, detector_findings in findings.items():
        lines.append(f"## {detector_name}")
        lines.append("")
        if not detector_findings:
            lines.append("(no findings)")
            lines.append("")
            continue

        lines.append("| ルール | 判定 | メッセージ |")
        lines.append("|---|---|---|")
        for finding in detector_findings:
            judgement = finding.judgement or "-"
            message = finding.message.replace("|", "\\|")
            lines.append(f"| {finding.rule_id} | {judgement} | {message} |")
        lines.append("")

    return "\n".join(lines)
