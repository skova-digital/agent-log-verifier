"""Tests for agent_log_verifier.report.html_output.

[Coordinator addition, 2026-07-11, UI-redesign request]: "めっちゃ見づら
い" feedback against the original data-dump layout drove a rewrite around
a hero KPI block + tabs + a stopped_suspected display-bucket split (see
html_output.py's module docstring for the full rationale). These tests
were rewritten to match: Findings are constructed directly here (rather
than via parse_jsonl + a detector, the pattern the rest of this test
suite uses) since html_output.py is a pure rendering layer over an
already-built findings dict -- there is nothing transcript-shaped to
parse for these cases.
"""

from __future__ import annotations

from datetime import datetime, timedelta, UTC

from agent_log_verifier.detectors.base import Finding, Severity
from agent_log_verifier.report.html_output import render_fragment_html, render_html

_NOW = datetime(2026, 7, 11, 12, 0, 0, tzinfo=UTC)


def _compliance_finding(
    rule_id: str, judgement: str, message: str, *, reference_timestamp: datetime | None = _NOW
) -> Finding:
    """reference_timestamp defaults to _NOW (i.e. "just happened") since
    that is cli.py's actual tagging behavior in practice
    (_tag_findings_with_reference_timestamp stamps every finding); tests
    that specifically need an *old* finding pass an explicit older
    timestamp."""
    severity = Severity.INFO if judgement == "遵守" else Severity.WARNING
    finding = Finding(rule_id=rule_id, severity=severity, message=message, judgement=judgement)
    if reference_timestamp is None:
        return finding
    return finding.model_copy(update={"reference_timestamp": reference_timestamp.isoformat()})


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
    table rows as Findings were passed in -- "件数がデータと一致"."""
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
        generated_at=_NOW,
    )

    assert rendered.count('class="compliance-row"') == 3
    assert rendered.count('class="liveness-row"') == 2


def test_render_html_shows_task_summary_as_primary_label_with_agent_id_demoted():
    """A liveness Finding carrying the task_summary extra field renders
    the human task label as the row's main line and the agent id as the
    small sub-line; a Finding without one keeps the agent id as the
    only line (fallback)."""
    with_summary = _liveness_finding(
        agent_label="agent-x1",
        agent_type="research",
        judgement="completed",
        message="COMPLETED agent-x1 (research)  最終更新: 30分前  完了通知の受領をログで自動確認",
    ).model_copy(update={"task_summary": "架空市場の需要調査"})
    without_summary = _liveness_finding(
        agent_label="agent-x2",
        agent_type="research",
        judgement="completed",
        message="COMPLETED agent-x2 (research)  最終更新: 40分前  完了通知の受領をログで自動確認",
    )

    rendered = render_html(
        scan_target="demo/",
        sessions={"main": 1, "subagents": 2},
        findings={"compliance": [], "liveness": [with_summary, without_summary]},
        generated_at=_NOW,
    )

    assert '<span class="task-label" title="架空市場の需要調査">架空市場の需要調査</span>' in rendered
    assert '<span class="agent-sub">agent-x1</span>' in rendered
    assert '<span class="agent-sub agent-sub-only">agent-x2</span>' in rendered
    assert "<th>作業内容" in rendered


def test_render_html_tables_are_user_adjustable():
    """Both tables must ship the operator-adjustable UX hooks: a
    colgroup (drag-resizable column widths, persisted via
    data-colwidths-key), col-resizer handles in the header, and a
    rows-per-page select (「列とか行はこっちで可変出来る方がいい」)."""
    rendered = render_html(
        scan_target="demo/",
        sessions={"main": 1, "subagents": 0},
        findings={"compliance": [], "liveness": []},
        generated_at=_NOW,
    )

    assert 'data-colwidths-key="alv-colw-liveness"' in rendered
    assert 'data-colwidths-key="alv-colw-compliance"' in rendered
    assert rendered.count("<colgroup>") == 2
    assert 'class="col-resizer"' in rendered
    assert '<select class="page-size-select" data-body="liveness-body"' in rendered
    assert '<select class="page-size-select" data-body="compliance-body"' in rendered
    # Long labels clip to one line instead of re-flowing the table.
    assert "table-layout: fixed" in rendered


def test_render_html_compliance_rows_carry_rule_id_for_filtering():
    """The rule_id select shipped unwired in the first dashboard build;
    rows now carry data-rule-id so the (newly wired) filter can act on
    them -- discovered when LOOP-00x rows joined the table and filtering
    to them did nothing."""
    findings = {
        "compliance": [
            _compliance_finding("COMPLIANCE-001", "逸脱疑い", "パスが見つからない"),
            _compliance_finding("LOOP-002", "逸脱疑い", "ループ疑い: 同一呼び出しが3回失敗"),
        ],
        "liveness": [],
    }

    rendered = render_html(
        scan_target="demo/",
        sessions={"main": 1, "subagents": 0},
        findings=findings,
        generated_at=_NOW,
    )

    assert 'data-rule-id="COMPLIANCE-001"' in rendered
    assert 'data-rule-id="LOOP-002"' in rendered
    assert '<option value="LOOP-002">LOOP-002</option>' in rendered


def test_render_html_hero_metrics_reflect_running_and_new_deviation_counts():
    """Hero block's 3 headline numbers -- "走行中 N体" / "直近1時間の新規
    逸脱疑い N件" / "最終スキャン N秒前" -- must reflect the actual input
    data: 2 running agents, and exactly 1 of 2 逸脱疑い compliance findings
    falling inside the 1h "new deviation" window (the other is 3 hours
    old and must NOT be counted)."""
    old_deviation = _compliance_finding(
        "COMPLIANCE-001", "逸脱疑い", "3時間前の逸脱疑い", reference_timestamp=_NOW - timedelta(hours=3)
    )
    new_deviation = _compliance_finding(
        "COMPLIANCE-002", "逸脱疑い", "30分前の逸脱疑い", reference_timestamp=_NOW - timedelta(minutes=30)
    )
    liveness_findings = [
        _liveness_finding(
            agent_label="agent-a", agent_type="writer", judgement="running", message="RUNNING agent-a (writer)  実行中"
        ),
        _liveness_finding(
            agent_label="agent-b", agent_type="planner", judgement="running", message="RUNNING agent-b (planner)  実行中"
        ),
    ]

    rendered = render_html(
        scan_target="demo/",
        sessions={"main": 1, "subagents": 2},
        findings={"compliance": [old_deviation, new_deviation], "liveness": liveness_findings},
        generated_at=_NOW,
    )

    assert '<div class="v">2</div>\n        <div class="l">走行中</div>' in rendered
    assert '<div class="v warn">1</div>\n        <div class="l">直近1時間の新規逸脱疑い</div>' in rendered
    assert "0秒前" in rendered  # generated_at == the implicit "now" used for hero rendering


def test_render_html_shows_all_clear_banner_when_no_issues():
    """With zero running-but-stale-stopped agents and zero new deviations,
    a green "問題なし" all-clear banner must appear."""
    rendered = render_html(
        scan_target="demo/",
        sessions={"main": 1, "subagents": 0},
        findings={"compliance": [], "liveness": []},
        generated_at=_NOW,
    )

    # class="hero-allclear" (the rendered element's actual class attribute),
    # not the bare substring "hero-allclear" -- that substring is also
    # present in every render as the CSS ruleset's own selector text
    # (.hero-allclear { ... } in <style>), so a bare "in rendered" check
    # would pass regardless of whether the element itself is emitted.
    assert 'class="hero-allclear"' in rendered
    assert "問題なし" in rendered


def test_render_html_does_not_show_all_clear_banner_when_recent_stopped_suspected_exists():
    """A stopped_suspected agent whose last update was within the 2h
    "actually worth worrying about" window must suppress the all-clear
    banner and be shown in warning color (not demoted to gray)."""
    liveness_findings = [
        _liveness_finding(
            agent_label="agent-recent",
            agent_type="researcher",
            judgement="stopped_suspected",
            message="STOPPED? agent-recent (researcher)  最終更新: 45分前  [!] stopped_suspected",
        )
    ]

    rendered = render_html(
        scan_target="demo/",
        sessions={"main": 1, "subagents": 1},
        findings={"compliance": [], "liveness": liveness_findings},
        generated_at=_NOW,
    )

    # See test_render_html_shows_all_clear_banner_when_no_issues for why
    # this checks the rendered element's class attribute specifically,
    # not the bare substring (which the <style> block's own CSS selector
    # always contains regardless of whether the element is emitted).
    assert 'class="hero-allclear"' not in rendered
    assert 'data-bucket="stopped_recent"' in rendered
    assert "badge-warn" in rendered


def test_render_html_demotes_old_stopped_suspected_to_gray_and_hides_by_default():
    """A stopped_suspected agent whose last update was more than 2h ago
    must be relabeled "終了（推定）", rendered with the neutral gray badge
    (not warning color), and hidden from the default view (data-default-
    visible="0") -- "ほとんどが正常終了" per the request, so it should not
    dominate the page in warning color."""
    liveness_findings = [
        _liveness_finding(
            agent_label="agent-old",
            agent_type="researcher",
            judgement="stopped_suspected",
            message="STOPPED? agent-old (researcher)  最終更新: 300分前  [!] stopped_suspected",
        )
    ]

    rendered = render_html(
        scan_target="demo/",
        sessions={"main": 1, "subagents": 1},
        findings={"compliance": [], "liveness": liveness_findings},
        generated_at=_NOW,
    )

    assert 'data-bucket="stopped_stale"' in rendered
    assert 'data-default-visible="0"' in rendered
    assert "終了（推定）" in rendered
    # Must NOT dominate in warning color -- it is in the neutral/muted badge
    # class. The badge span now also carries a title="..." plain-language
    # guide attribute between the class and the label, so match the class
    # and the label without pinning the exact attribute order.
    import re

    assert re.search(r'badge-muted"[^>]*>終了（推定）', rendered)


def test_render_html_compliance_default_view_excludes_old_deviations():
    """Per the request, the compliance tab's default view is 逸脱疑い
    findings from the last 24h only; an older 逸脱疑い finding must still
    be present in the DOM (for the "過去分も表示" toggle to reveal) but
    marked data-recent="0"."""
    old_deviation = _compliance_finding(
        "COMPLIANCE-001", "逸脱疑い", "2日前の逸脱疑い", reference_timestamp=_NOW - timedelta(days=2)
    )
    recent_deviation = _compliance_finding(
        "COMPLIANCE-002", "逸脱疑い", "1時間前の逸脱疑い", reference_timestamp=_NOW - timedelta(hours=1)
    )

    rendered = render_html(
        scan_target="demo/",
        sessions={"main": 1, "subagents": 0},
        findings={"compliance": [old_deviation, recent_deviation], "liveness": []},
        generated_at=_NOW,
    )

    assert rendered.count('class="compliance-row"') == 2
    assert 'data-recent="0"' in rendered
    assert 'data-recent="1"' in rendered


def test_render_html_message_cells_use_single_line_ellipsis_markup():
    """Message column cells must be wrapped in the .msg-cell span (CSS
    ellipsis truncation + click-to-expand JS), not rendered as raw
    unbounded text directly in the <td> -- "長文メッセージが行の高さを暴れ
    させている" was the complaint driving this."""
    findings = {
        "compliance": [_compliance_finding("COMPLIANCE-001", "逸脱疑い", "とても長いメッセージのテスト" * 10)],
        "liveness": [],
    }

    rendered = render_html(scan_target="demo/", sessions={"main": 1, "subagents": 0}, findings=findings, generated_at=_NOW)

    assert 'class="msg-cell"' in rendered
    assert 'data-full="' in rendered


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

    rendered = render_html(scan_target="demo/", sessions={"main": 1, "subagents": 0}, findings=findings, generated_at=_NOW)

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

    fragment = render_fragment_html(sessions={"main": 0, "subagents": 0}, findings=findings, generated_at=_NOW)

    assert "<!DOCTYPE" not in fragment
    assert "<html" not in fragment
    assert 'class="hero"' in fragment
    assert 'id="liveness-body"' in fragment
    assert 'id="compliance-body"' in fragment
    assert 'id="tab-panel-liveness"' in fragment
    assert 'id="tab-panel-compliance"' in fragment


def test_hero_banner_goes_amber_when_the_scan_is_stalled():
    """A green 問題なし banner over stale data misled the operator in the
    2026-07-15 live incident (scan loop dead 22 minutes, banner green).
    When the last successful scan is older than the caller's stall
    threshold, the banner must state the stall instead of all-clear."""
    from datetime import UTC, datetime, timedelta

    from agent_log_verifier.report.html_output import render_fragment_html

    stale = datetime.now(UTC) - timedelta(seconds=600)
    fragment = render_fragment_html(
        sessions={"main": 0, "subagents": 0},
        findings={},
        generated_at=stale,
        scan_stalled_after_seconds=60,
    )

    assert "スキャン停滞" in fragment
    assert "問題なし" not in fragment


def test_hero_banner_reports_a_failed_scan_cycle():
    """When the latest scan cycle failed (state carries scan_error), the
    banner must say so and name the error, keeping the stale-but-real
    numbers visible in the cards below."""
    from datetime import UTC, datetime

    from agent_log_verifier.report.html_output import render_fragment_html

    fragment = render_fragment_html(
        sessions={"main": 0, "subagents": 0},
        findings={},
        generated_at=datetime.now(UTC),
        scan_error="MemoryError: boom",
    )

    assert "スキャン失敗" in fragment
    assert "MemoryError" in fragment
    assert "問題なし" not in fragment


def test_liveness_rows_sort_running_first_then_newest():
    """Bug report 2026-07-12 (operator): rows showing 44日前 sat near the top
    because non-running rows kept discovery order (= agent-id glob order,
    effectively random by date). Contract: running pinned first, then
    newest-first by elapsed_minutes, rows without a timestamp last."""
    from agent_log_verifier.report.html_output import _LivenessRow, _sort_liveness_rows_running_first

    def row(label: str, judgement: str, elapsed: int | None) -> _LivenessRow:
        return _LivenessRow(
            agent_label=label, agent_type="t", judgement=judgement,
            message="", detail="", task_summary=None, elapsed_minutes=elapsed,
        )

    rows = [
        row("old-may", "completed", 63360),      # 44 days ago
        row("fresh", "completed", 5),
        row("running", "running", None),
        row("two-hours", "stopped_suspected", 120),
        row("no-timestamp", "unknown", None),
    ]
    ordered = [r.agent_label for r in _sort_liveness_rows_running_first(rows)]
    assert ordered == ["running", "fresh", "two-hours", "old-may", "no-timestamp"]
