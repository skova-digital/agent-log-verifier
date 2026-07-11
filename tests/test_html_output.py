"""Tests for agent_log_verifier.report.html_output.

[Coordinator addition, 2026-07-11] `alv dashboard` request: "テストは
ユニット2〜3本（HTML 生成関数が有効な HTML を返す・件数がデータと一致・
機密ガード不要の確認）+統合1本（dashboard コマンドがファイルを生成する）
-- 速度優先のため v0.1/0.2 級の重装備レビューは不要". Findings are
constructed directly here (rather than via parse_jsonl + a detector, the
pattern the rest of this test suite uses) since html_output.py is a pure
rendering layer over an already-built findings dict -- there is nothing
transcript-shaped to parse for these cases.
"""

from __future__ import annotations

from agent_log_verifier.detectors.base import Finding, Severity
from agent_log_verifier.report.html_output import render_fragment_html, render_html


def _compliance_finding(rule_id: str, judgement: str, message: str) -> Finding:
    severity = Severity.INFO if judgement == "遵守" else Severity.WARNING
    return Finding(rule_id=rule_id, severity=severity, message=message, judgement=judgement)


def _liveness_finding(*, agent_label: str, agent_type: str, judgement: str, message: str) -> Finding:
    severity = Severity.INFO if judgement in ("running", "completed") else Severity.WARNING
    return Finding(rule_id="LIVENESS-001", severity=severity, message=message, judgement=judgement)


def test_render_html_returns_well_formed_self_contained_html():
    """render_html() must return a string starting with <!DOCTYPE html>,
    containing exactly one inline <style> block and no reference to any
    external resource (no http(s):// URL, no CDN hostname) -- the "自己
    完結の単一 HTML ファイル（外部 CDN・外部通信ゼロ・CSS/JS 全インライン）"
    requirement."""
    findings = {
        "compliance": [_compliance_finding("COMPLIANCE-001", "逸脱疑い", "テストメッセージ")],
        "liveness": [
            _liveness_finding(
                agent_label="agent-test",
                agent_type="writer",
                judgement="completed",
                message="COMPLETED agent-test (writer)  親セッション側で完了確認済み",
            )
        ],
    }

    rendered = render_html(scan_target="demo/", sessions={"main": 1, "subagents": 1}, findings=findings)

    assert rendered.startswith("<!DOCTYPE html>")
    assert rendered.count("<style>") == 1
    assert "https://" not in rendered
    assert "http://" not in rendered
    assert "cdn." not in rendered
    assert "<script" in rendered  # inline JS must still be present


def test_render_html_finding_counts_match_input_data():
    """The rendered HTML must contain exactly as many liveness/compliance
    table rows as Findings were passed in, and the KPI counts must match
    the judgement breakdown of the input -- "件数がデータと一致"."""
    compliance_findings = [
        _compliance_finding("COMPLIANCE-001", "遵守", "OK その1"),
        _compliance_finding("COMPLIANCE-001", "逸脱疑い", "NG その1"),
        _compliance_finding("COMPLIANCE-002", "逸脱疑い", "NG その2"),
    ]
    liveness_findings = [
        _liveness_finding(
            agent_label="agent-a", agent_type="writer", judgement="running", message="RUNNING agent-a (writer)  実行中"
        ),
        _liveness_finding(
            agent_label="agent-b",
            agent_type="planner",
            judgement="stopped_suspected",
            message="STOPPED? agent-b (planner)  最終更新: 30分前  [!] stopped_suspected",
        ),
    ]

    rendered = render_html(
        scan_target="demo/",
        sessions={"main": 2, "subagents": 2},
        findings={"compliance": compliance_findings, "liveness": liveness_findings},
    )

    assert rendered.count('class="compliance-row"') == 3
    assert rendered.count('class="liveness-row"') == 2
    # KPI cards: 1 遵守, 2 逸脱疑い for compliance; 1 running, 1 stopped_suspected for liveness.
    assert '<div class="v">1</div><div class="l">遵守</div>' in rendered
    assert '<div class="v warn">2</div><div class="l">逸脱疑い</div>' in rendered
    assert '<div class="v">1</div><div class="l">実行中</div>' in rendered
    assert '<div class="v warn">1</div><div class="l">停止疑い</div>' in rendered


def test_render_html_escapes_message_content_no_secrets_guard_needed():
    """Per the request, confidential-looking content (paths etc.) inside
    Finding.message is allowed to render as-is for local viewing --
    "メッセージ内の機密（パス等）はそのまま表示してよい" -- but arbitrary
    message text must still be HTML-escaped so it cannot break the page's
    markup structure (e.g. a message containing "<script>" must not
    become a live script tag). This is an escaping/well-formedness
    guarantee, not a confidentiality redaction feature."""
    dangerous_message = 'パス C:\\secret\\<script>alert(1)</script> への保存を検出'
    findings = {
        "compliance": [_compliance_finding("COMPLIANCE-003", "逸脱疑い", dangerous_message)],
        "liveness": [],
    }

    rendered = render_html(scan_target="demo/", sessions={"main": 1, "subagents": 0}, findings=findings)

    # The literal secret-looking path text is still present (no redaction)...
    assert "C:\\secret\\" in rendered
    # ...but it must be HTML-escaped, not literally injected as a tag.
    assert "<script>alert(1)</script>" not in rendered
    assert "&lt;script&gt;" in rendered


def test_render_fragment_html_has_no_outer_document_shell():
    """render_fragment_html() (used by `alv serve`'s /fragment.html
    endpoint) must return just the body sections, no <html>/<head>/<body>
    wrapper, since the live-mode shell swaps this into an existing page
    via innerHTML rather than navigating to it."""
    findings = {"compliance": [], "liveness": []}

    fragment = render_fragment_html(sessions={"main": 0, "subagents": 0}, findings=findings)

    assert "<!DOCTYPE" not in fragment
    assert "<html" not in fragment
    assert 'class="kpis"' in fragment
    assert 'id="liveness-body"' in fragment
    assert 'id="compliance-body"' in fragment
