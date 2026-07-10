"""JSON report renderer.

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 5-3 (JSON sample output).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from agent_log_verifier.detectors.base import Finding


def render_json(
    *,
    scan_target: str,
    sessions: dict[str, int],
    findings: dict[str, list[Finding]],
    generated_at: datetime | None = None,
) -> str:
    """Design doc 5-3 JSON sample:
    {
      "scan_target": ..., "generated_at": ..., "sessions": {...},
      "findings": {"liveness": [...], "compliance": [...]}
    }
    """
    if generated_at is None:
        generated_at = datetime.now(timezone.utc)

    payload: dict[str, Any] = {
        "scan_target": scan_target,
        "generated_at": generated_at.isoformat(),
        "sessions": sessions,
        "findings": {
            detector_name: [f.model_dump(mode="json") for f in detector_findings]
            for detector_name, detector_findings in findings.items()
        },
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)
