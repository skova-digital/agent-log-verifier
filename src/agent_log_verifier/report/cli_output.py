"""Human-readable CLI report renderer (default output format).

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 5-3 (CLI sample output).
"""

from __future__ import annotations

from agent_log_verifier import __version__
from agent_log_verifier.detectors.base import Finding, Severity


def render_cli(
    *,
    scan_target: str,
    sessions: dict[str, int],
    findings: dict[str, list[Finding]],
    version: str = __version__,
) -> str:
    """Design doc 5-3 CLI sample: header, per-detector Finding blocks, and
    a trailing summary line counting warning/critical/info Findings.
    """
    lines: list[str] = []
    # ASCII "--" rather than an em dash: cp932 (Japanese Windows console
    # default) cannot encode U+2014, and the banner is the one line that
    # prints on every single run.
    lines.append(f"agent-log-verifier v{version} -- scan result")
    lines.append(f"target: {scan_target}")
    session_desc = ", ".join(f"{name}: {count}" for name, count in sessions.items())
    total_sessions = sum(sessions.values())
    lines.append(f"sessions found: {total_sessions} ({session_desc})")
    lines.append("")

    warning_count = 0
    critical_count = 0
    info_count = 0

    for detector_name, detector_findings in findings.items():
        lines.append(f"[{detector_name.upper()}]")
        if not detector_findings:
            lines.append("  (no findings)")
        for finding in detector_findings:
            if finding.severity == Severity.WARNING:
                warning_count += 1
            elif finding.severity == Severity.CRITICAL:
                critical_count += 1
            elif finding.severity == Severity.INFO:
                info_count += 1

            judgement_part = f"judgement: {finding.judgement}  " if finding.judgement else ""
            lines.append(f"  [{finding.severity.value.upper()}] {judgement_part}{finding.message}")
        lines.append("")

    lines.append(f"summary: {warning_count} warning, {critical_count} critical, {info_count} info")

    return "\n".join(lines)
