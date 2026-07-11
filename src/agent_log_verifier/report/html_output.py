"""Self-contained HTML dashboard renderer (`alv dashboard` subcommand).

Design intent: a single, self-contained HTML file (all CSS/JS inlined, zero
external CDN/network calls) that the operator (the repo owner, per the
originating request) opens locally in a browser to eyeball scan results
faster than reading raw CLI/JSON/markdown output. This is a *view* over the
same `findings` dict scan/report/watch already produce -- it adds no new
detection logic and does not touch detectors/ or parser/.

Visual language follows Atelier's 業務アプリUI (business-app UI) design
system (`F:\\dev\\atelier\\app-ui\\rules.md`): light theme, 4 fixed semantic
colors (ok/warn/bad/hl), no drop shadows (borders convey depth instead),
Hiragino/Noto Sans JP system font stack with no webfont network fetch. This
report renders read-only detection results (not an "AI draft, human
confirms" input workflow), so the A2/A3 screen-type component vocabulary is
used loosely as a starting palette rather than adopted wholesale -- it is
closest in spirit to A3 (dashboard) among that system's 4 catalogued types.

Liveness Finding.message strings follow a stable, README-documented format
(`{MARKER} {agent_label} ({agentType})  ...`) produced by
detectors/liveness.py's build_liveness_finding(); this module parses that
format defensively (regex, with a safe fallback to showing the raw message
in a single cell if parsing fails) rather than depending on liveness.py
internals, so a future message-wording change degrades gracefully instead
of raising.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, UTC

from agent_log_verifier.detectors.base import Finding

_RECENCY_WINDOW = timedelta(hours=24)

# Matches the fixed prefix build_liveness_finding() always emits:
# "{MARKER} {agent_label} ({agentType})  " followed by a status-specific
# tail. MARKER and agentType are both plain words in every real fixture/
# demo sample (README quickstart, tests/fixtures/project_layout/*), so a
# conservative non-greedy match is deliberately used rather than a fully
# permissive one, to avoid swallowing the tail into agent_label/agentType
# on a malformed or future-reworded message.
_LIVENESS_MESSAGE_RE = re.compile(r"^\S+\s+(?P<agent_label>.+?)\s+\((?P<agent_type>[^()]+)\)\s{2}")

# Only stopped_suspected messages embed an elapsed-minutes figure (see
# build_liveness_finding()'s status branches); this regex only needs to
# match that one tail shape.
_ELAPSED_MINUTES_RE = re.compile(r"最終更新:\s*(?P<minutes>\d+)分前")

# judgement -> (row CSS class, human label). Kept as a fixed mapping (not
# derived from Severity) because judgement carries the 4-value liveness
# status / 3-value compliance status directly, which is the axis this
# dashboard colors by (per the request: "遵守=緑/逸脱疑い=警告/判定不能=グレー"
# and "running=青系/completed=緑系/stopped_suspected=警告色/unknown=グレー").
_COMPLIANCE_JUDGEMENT_STYLE: dict[str, tuple[str, str]] = {
    "遵守": ("ok", "遵守"),
    "逸脱疑い": ("warn", "逸脱疑い"),
    "判定不能": ("muted", "判定不能"),
}

_LIVENESS_STATUS_STYLE: dict[str, tuple[str, str]] = {
    "running": ("info", "実行中"),
    "completed": ("ok", "完了"),
    "stopped_suspected": ("warn", "停止疑い"),
    "unknown": ("muted", "判定不能"),
}


@dataclass(frozen=True)
class _LivenessRow:
    """One parsed liveness Finding, ready for table rendering."""

    agent_label: str
    agent_type: str
    judgement: str
    message: str
    elapsed_minutes: int | None  # None when judgement carries no elapsed-time figure (see module docstring)

    @property
    def is_recent(self) -> bool:
        """True if this row should appear in the default (non-"show all")
        view. Only stopped_suspected messages embed an elapsed-minutes
        figure; running/completed/unknown all lack that data point in the
        message string (running is running *now*, completed/unknown carry
        no elapsed figure at all -- see build_liveness_finding()), so
        those three are always treated as "recent" here. This means the
        24h recency filter's practical effect is narrowing down old
        stopped_suspected rows specifically, which matches the motivating
        complaint (old completed agents cluttering a stopped-suspected-
        heavy view) without inventing elapsed-time data this module does
        not actually have for the other 3 statuses.
        """
        if self.elapsed_minutes is None:
            return True
        return self.elapsed_minutes < _RECENCY_WINDOW.total_seconds() / 60


def _parse_liveness_finding(finding: Finding) -> _LivenessRow:
    match = _LIVENESS_MESSAGE_RE.match(finding.message)
    agent_label = match.group("agent_label") if match else finding.message
    agent_type = match.group("agent_type") if match else "-"

    elapsed_minutes: int | None = None
    elapsed_match = _ELAPSED_MINUTES_RE.search(finding.message)
    if elapsed_match:
        elapsed_minutes = int(elapsed_match.group("minutes"))

    return _LivenessRow(
        agent_label=agent_label,
        agent_type=agent_type,
        judgement=finding.judgement or "unknown",
        message=finding.message,
        elapsed_minutes=elapsed_minutes,
    )


def _sort_liveness_rows_running_first(rows: list[_LivenessRow]) -> list[_LivenessRow]:
    """[Coordinator addition, live-mode request] "今動いている agent が
    最初に目に入る" -- running rows pinned to the top. Python's sort is
    stable, so this is a single-key sort (running=0, everything else=1)
    that otherwise preserves the original findings order (which itself
    mirrors run_scan()'s subagent discovery order), rather than a full
    multi-key sort that would also need to define an ordering among
    completed/stopped_suspected/unknown.
    """
    return sorted(rows, key=lambda row: 0 if row.judgement == "running" else 1)


def _esc(value: str) -> str:
    return html.escape(value, quote=True)


def _json_for_script_tag(value: object) -> str:
    """json.dumps() does not escape "<"/">"/"&", so embedding its output
    directly inside a <script> tag is unsafe whenever the source data can
    contain arbitrary text -- which Finding.message can (see module
    docstring: "メッセージ内の機密（パス等）はそのまま表示してよい", i.e.
    this module deliberately does not redact message content). A message
    containing the literal substring "</script>" would otherwise
    prematurely close the embedding <script> tag and let the remainder be
    parsed as HTML/executed as script (classic </script> injection).
    Escaping "<" to the equivalent JSON unicode escape neutralizes this
    for both "</script>" and "<!--" without altering the decoded JSON
    value (unicode escapes round-trip through json.loads() unchanged).
    """
    return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c")


def _elapsed_label(row: _LivenessRow) -> str:
    if row.elapsed_minutes is None:
        return "-"
    return f"{row.elapsed_minutes}分前"


def _render_liveness_rows(rows: list[_LivenessRow]) -> str:
    if not rows:
        return '<tr><td colspan="5" class="empty">liveness findings はありません。</td></tr>'

    out: list[str] = []
    for row in rows:
        css_class, label = _LIVENESS_STATUS_STYLE.get(row.judgement, ("muted", row.judgement))
        recent_flag = "1" if row.is_recent else "0"
        out.append(
            f'<tr class="liveness-row" data-recent="{recent_flag}" data-judgement="{_esc(row.judgement)}">'
            f"<td>{_esc(row.agent_label)}</td>"
            f"<td>{_esc(row.agent_type)}</td>"
            f'<td><span class="badge badge-{css_class}">{_esc(label)}</span></td>'
            f"<td>{_esc(_elapsed_label(row))}</td>"
            f"<td class=\"msg\">{_esc(row.message)}</td>"
            f"</tr>"
        )
    return "\n".join(out)


def _render_compliance_rows(findings: list[Finding]) -> str:
    if not findings:
        return '<tr><td colspan="3" class="empty">compliance findings はありません。</td></tr>'

    out: list[str] = []
    for finding in findings:
        judgement = finding.judgement or "判定不能"
        css_class, label = _COMPLIANCE_JUDGEMENT_STYLE.get(judgement, ("muted", judgement))
        out.append(
            f'<tr class="compliance-row" data-judgement="{_esc(judgement)}">'
            f"<td>{_esc(finding.rule_id)}</td>"
            f'<td><span class="badge badge-{css_class}">{_esc(label)}</span></td>'
            f"<td class=\"msg\">{_esc(finding.message)}</td>"
            f"</tr>"
        )
    return "\n".join(out)


def _count_by(values: list[str], keys: list[str]) -> dict[str, int]:
    counts = dict.fromkeys(keys, 0)
    for v in values:
        counts[v] = counts.get(v, 0) + 1
    return counts


_CSS = """
:root {
  --bg: #f5f7fa;
  --card: #ffffff;
  --text: #1a2332;
  --muted: #4a5568;
  --border: #d9dee6;
  --accent: #2d4a6e;
  --accent-lt: #3d6a9e;
  --ok: #1c7a3d;
  --ok-bg: #e6f4ea;
  --warn: #8a5a00;
  --warn-bg: #fff3c4;
  --bad: #b3261e;
  --bad-bg: #fbe6e4;
  --info: #1c4e8a;
  --info-bg: #e5eefb;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font-family: "Hiragino Sans", "Noto Sans JP", Meiryo, sans-serif;
  font-size: 16px;
  line-height: 1.8;
}
header.site {
  background: var(--card);
  border-bottom: 1px solid var(--border);
  padding: 1rem 1.5rem;
  display: flex;
  align-items: baseline;
  gap: 0.75rem;
  flex-wrap: wrap;
}
header.site h1 { font-size: 1.05rem; margin: 0; }
header.site .sub { color: var(--muted); font-size: 0.85rem; }
main { max-width: 1100px; margin: 0 auto; padding: 1.5rem; }
.kpis {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 0.75rem;
  margin-bottom: 1.5rem;
}
.kpi {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 0.9rem 1rem;
}
.kpi .v { font-size: 1.7rem; font-weight: 700; }
.kpi .l { color: var(--muted); font-size: 0.8rem; }
.kpi .v.warn { color: var(--warn); }
.kpi .v.bad { color: var(--bad); }
.card {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 1.25rem;
  margin-bottom: 1.5rem;
}
.card h2 { font-size: 1.1rem; margin: 0 0 0.25rem; }
.lead { color: var(--muted); font-size: 0.925rem; margin: 0 0 1rem; }
.toolbar {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  flex-wrap: wrap;
  margin-bottom: 0.75rem;
}
.btn, .btn-ghost {
  min-height: 40px;
  padding: 0.4rem 1rem;
  font-size: 0.85rem;
  border-radius: 6px;
  border: 1px solid var(--accent);
  cursor: pointer;
  background: var(--accent);
  color: #ffffff;
}
.btn-ghost { background: transparent; color: var(--accent); }
.btn[aria-pressed="false"], .btn-ghost[aria-pressed="false"] {
  background: transparent;
  color: var(--muted);
  border-color: var(--border);
}
.table-wrap { overflow-x: auto; }
table.rec {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.85rem;
}
table.rec th, table.rec td {
  border: 1px solid var(--border);
  padding: 0.5rem 0.6rem;
  text-align: left;
  vertical-align: top;
}
table.rec thead th { background: #eef1f5; }
table.rec td.msg { color: var(--muted); }
table.rec td.empty { text-align: center; color: var(--muted); padding: 1.25rem; }
.badge {
  display: inline-block;
  padding: 0.15rem 0.55rem;
  border-radius: 999px;
  font-size: 0.78rem;
  font-weight: 700;
}
.badge-ok { background: var(--ok-bg); color: var(--ok); }
.badge-warn { background: var(--warn-bg); color: var(--warn); }
.badge-bad { background: var(--bad-bg); color: var(--bad); }
.badge-info { background: var(--info-bg); color: var(--info); }
.badge-muted { background: #eef1f5; color: var(--muted); }
footer.site {
  text-align: center;
  color: var(--muted);
  font-size: 0.8rem;
  padding: 1.5rem;
}
tr[hidden] { display: none; }
"""

_JS = """
(function () {
  function applyLivenessFilter() {
    var showAll = document.getElementById('toggle-show-all').getAttribute('aria-pressed') === 'true';
    document.querySelectorAll('#liveness-body tr.liveness-row').forEach(function (row) {
      var recent = row.getAttribute('data-recent') === '1';
      row.hidden = !showAll && !recent;
    });
  }

  var showAllBtn = document.getElementById('toggle-show-all');
  showAllBtn.addEventListener('click', function () {
    var pressed = showAllBtn.getAttribute('aria-pressed') === 'true';
    showAllBtn.setAttribute('aria-pressed', String(!pressed));
    showAllBtn.textContent = !pressed ? '直近24時間のみ表示' : '全件表示';
    applyLivenessFilter();
  });
  applyLivenessFilter();

  var judgementButtons = document.querySelectorAll('#compliance-filters button[data-judgement-filter]');
  function applyComplianceFilter() {
    var active = document.querySelector('#compliance-filters button[aria-pressed="true"]');
    var wanted = active ? active.getAttribute('data-judgement-filter') : 'all';
    document.querySelectorAll('#compliance-body tr.compliance-row').forEach(function (row) {
      row.hidden = wanted !== 'all' && row.getAttribute('data-judgement') !== wanted;
    });
  }
  judgementButtons.forEach(function (btn) {
    btn.addEventListener('click', function () {
      judgementButtons.forEach(function (b) { b.setAttribute('aria-pressed', 'false'); });
      btn.setAttribute('aria-pressed', 'true');
      applyComplianceFilter();
    });
  });
  applyComplianceFilter();

  var ruleSelect = document.getElementById('rule-id-filter');
  if (ruleSelect) {
    ruleSelect.addEventListener('change', function () {
      var wanted = ruleSelect.value;
      document.querySelectorAll('#compliance-body tr.compliance-row').forEach(function (row) {
        if (wanted === 'all') { return; }
        var currentlyHiddenByJudgement = row.hidden && row.getAttribute('data-rule-hidden') !== '1';
        if (currentlyHiddenByJudgement) { return; }
      });
      document.querySelectorAll('#compliance-body tr.compliance-row').forEach(function (row) {
        var ruleId = row.children[0] ? row.children[0].textContent : '';
        var matchesRule = wanted === 'all' || ruleId === wanted;
        row.setAttribute('data-rule-hidden', matchesRule ? '0' : '1');
      });
      applyComplianceFilter();
    });
  }
})();
"""


@dataclass(frozen=True)
class _RenderedSections:
    """The 3 body fragments shared between the static (`render_html`) and
    live (`render_fragment_html`, used by `alv serve`'s /fragment.html
    endpoint) renderers, so the row/filter markup is defined exactly once.
    """

    kpi_html: str
    liveness_html: str
    compliance_html: str


def _build_sections(
    *,
    sessions: dict[str, int],
    findings: dict[str, list[Finding]],
) -> _RenderedSections:
    compliance_findings = findings.get("compliance", [])
    liveness_findings = findings.get("liveness", [])
    liveness_rows = _sort_liveness_rows_running_first([_parse_liveness_finding(f) for f in liveness_findings])

    compliance_judgement_counts = _count_by(
        [f.judgement or "判定不能" for f in compliance_findings],
        ["遵守", "逸脱疑い", "判定不能"],
    )
    liveness_status_counts = _count_by(
        [row.judgement for row in liveness_rows],
        ["running", "completed", "stopped_suspected", "unknown"],
    )

    rule_ids = sorted({f.rule_id for f in compliance_findings})
    rule_options = "\n".join(f'<option value="{_esc(r)}">{_esc(r)}</option>' for r in rule_ids)

    total_sessions = sum(sessions.values())
    session_desc = " / ".join(f"{name} {count}" for name, count in sessions.items())

    kpi_html = f"""
    <div class="kpis">
      <div class="kpi"><div class="v">{total_sessions}</div><div class="l">セッション数（{_esc(session_desc)}）</div></div>
      <div class="kpi"><div class="v">{compliance_judgement_counts['遵守']}</div><div class="l">遵守</div></div>
      <div class="kpi"><div class="v warn">{compliance_judgement_counts['逸脱疑い']}</div><div class="l">逸脱疑い</div></div>
      <div class="kpi"><div class="v">{compliance_judgement_counts['判定不能']}</div>
        <div class="l">判定不能（compliance）</div></div>
    </div>
    <div class="kpis">
      <div class="kpi"><div class="v">{liveness_status_counts['running']}</div><div class="l">実行中</div></div>
      <div class="kpi"><div class="v">{liveness_status_counts['completed']}</div><div class="l">完了</div></div>
      <div class="kpi"><div class="v warn">{liveness_status_counts['stopped_suspected']}</div><div class="l">停止疑い</div></div>
      <div class="kpi"><div class="v">{liveness_status_counts['unknown']}</div><div class="l">判定不能（liveness）</div></div>
    </div>
    """

    liveness_html = f"""
    <section class="card">
      <h2>死活一覧</h2>
      <p class="lead">エージェントの実行状態。既定では直近24時間に更新があったものだけを表示します。
        実行中のエージェントは常に最上部に表示されます。</p>
      <div class="toolbar">
        <button id="toggle-show-all" class="btn-ghost" type="button" aria-pressed="false">全件表示</button>
      </div>
      <div class="table-wrap">
        <table class="rec" aria-label="死活一覧">
          <thead>
            <tr><th>Agent ID</th><th>Agent Type</th><th>状態</th><th>最終更新</th><th>詳細</th></tr>
          </thead>
          <tbody id="liveness-body">
            {_render_liveness_rows(liveness_rows)}
          </tbody>
        </table>
      </div>
    </section>
    """

    compliance_html = f"""
    <section class="card">
      <h2>Compliance 検出</h2>
      <p class="lead">order prompt の制約に対する検出結果。既定では逸脱疑いのみ表示します。</p>
      <div class="toolbar" id="compliance-filters">
        <button class="btn" type="button" data-judgement-filter="逸脱疑い" aria-pressed="true">逸脱疑い</button>
        <button class="btn-ghost" type="button" data-judgement-filter="遵守" aria-pressed="false">遵守</button>
        <button class="btn-ghost" type="button" data-judgement-filter="判定不能" aria-pressed="false">判定不能</button>
        <button class="btn-ghost" type="button" data-judgement-filter="all" aria-pressed="false">全件</button>
        <label for="rule-id-filter" style="margin-left: auto; color: var(--muted); font-size: 0.85rem;">rule_id:</label>
        <select id="rule-id-filter">
          <option value="all">すべて</option>
          {rule_options}
        </select>
      </div>
      <div class="table-wrap">
        <table class="rec" aria-label="Compliance 検出結果">
          <thead>
            <tr><th>rule_id</th><th>judgement</th><th>message</th></tr>
          </thead>
          <tbody id="compliance-body">
            {_render_compliance_rows(compliance_findings)}
          </tbody>
        </table>
      </div>
    </section>
    """

    return _RenderedSections(kpi_html=kpi_html, liveness_html=liveness_html, compliance_html=compliance_html)


def render_html(
    *,
    scan_target: str,
    sessions: dict[str, int],
    findings: dict[str, list[Finding]],
    generated_at: datetime | None = None,
) -> str:
    """Render a self-contained, single-shot HTML dashboard (all CSS/JS
    inlined, zero external requests) summarizing the same `findings` dict
    scan/report already produce. See module docstring for design
    rationale. This is the `alv dashboard` subcommand's output -- a
    point-in-time snapshot meant for one-off viewing/sharing, distinct
    from `alv serve`'s auto-refreshing live view (render_fragment_html /
    render_live_shell_html below).
    """
    if generated_at is None:
        generated_at = datetime.now(UTC)

    sections = _build_sections(sessions=sessions, findings=findings)

    # Embedded for potential future client-side use (e.g. export); not
    # currently read by _JS, which operates on the rendered DOM directly.
    # A script type of application/json (not text/javascript) keeps this
    # inert as far as script *execution* is concerned, but does not by
    # itself prevent a "</script>" substring inside message content from
    # breaking out of the tag at the HTML-parsing level -- see
    # _json_for_script_tag()'s docstring for why the raw json.dumps()
    # output cannot be embedded directly.
    embedded_json = _json_for_script_tag(
        {
            "scan_target": scan_target,
            "generated_at": generated_at.isoformat(),
            "sessions": sessions,
            "findings": {name: [f.model_dump(mode="json") for f in fs] for name, fs in findings.items()},
        }
    )

    return f"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>agent-log-verifier dashboard</title>
<style>{_CSS}</style>
</head>
<body>
<header class="site">
  <h1>agent-log-verifier dashboard</h1>
  <span class="sub">対象: {_esc(scan_target)}</span>
  <span class="sub">生成日時: {_esc(generated_at.isoformat())}</span>
</header>
<main>
  {sections.kpi_html}
  {sections.liveness_html}
  {sections.compliance_html}
</main>
<footer class="site">ローカル閲覧専用の静的レポートです。外部通信は行いません。</footer>
<script type="application/json" id="alv-data">{embedded_json}</script>
<script>{_JS}</script>
</body>
</html>
"""


def render_fragment_html(
    *,
    sessions: dict[str, int],
    findings: dict[str, list[Finding]],
) -> str:
    """Render just the 3 body sections (KPI + liveness table + compliance
    table), no outer <html>/<head>/<body> shell. Used by `alv serve`'s
    GET /fragment.html endpoint: the live shell (render_live_shell_html)
    fetches this on an interval and swaps it into a container div, which
    re-runs the row markup/filter-button wiring without a full page
    reload. Kept as a thin wrapper around _build_sections() so the row/
    badge/filter markup itself is defined exactly once, shared with the
    static render_html() above.
    """
    sections = _build_sections(sessions=sessions, findings=findings)
    return f"{sections.kpi_html}\n{sections.liveness_html}\n{sections.compliance_html}"


_LIVE_JS = """
(function () {
  var POLL_INTERVAL_MS = window.__ALV_POLL_INTERVAL_MS__ || 10000;
  var lastUpdatedAt = null;
  var container = document.getElementById('alv-live-container');
  var statusEl = document.getElementById('alv-live-status');
  var indicatorEl = document.getElementById('alv-live-indicator');

  function rewireInteractiveBits() {
    // Fragment swap replaces the DOM wholesale, so filter/toggle click
    // handlers (defined in _JS below, shared with the static dashboard)
    // must be re-bound after every fetch -- the previous nodes (and their
    // listeners) are gone once innerHTML is reassigned.
    applyLivenessFilter();
    applyComplianceFilter();

    var showAllBtn = document.getElementById('toggle-show-all');
    if (showAllBtn) {
      showAllBtn.addEventListener('click', function () {
        var pressed = showAllBtn.getAttribute('aria-pressed') === 'true';
        showAllBtn.setAttribute('aria-pressed', String(!pressed));
        showAllBtn.textContent = !pressed ? '直近24時間のみ表示' : '全件表示';
        applyLivenessFilter();
      });
    }

    var judgementButtons = document.querySelectorAll('#compliance-filters button[data-judgement-filter]');
    judgementButtons.forEach(function (btn) {
      btn.addEventListener('click', function () {
        judgementButtons.forEach(function (b) { b.setAttribute('aria-pressed', 'false'); });
        btn.setAttribute('aria-pressed', 'true');
        applyComplianceFilter();
      });
    });

    var ruleSelect = document.getElementById('rule-id-filter');
    if (ruleSelect) {
      ruleSelect.addEventListener('change', function () {
        var wanted = ruleSelect.value;
        document.querySelectorAll('#compliance-body tr.compliance-row').forEach(function (row) {
          var ruleId = row.children[0] ? row.children[0].textContent : '';
          var matchesRule = wanted === 'all' || ruleId === wanted;
          row.setAttribute('data-rule-hidden', matchesRule ? '0' : '1');
        });
        applyComplianceFilter();
      });
    }
  }

  function applyLivenessFilter() {
    var toggle = document.getElementById('toggle-show-all');
    var showAll = toggle && toggle.getAttribute('aria-pressed') === 'true';
    document.querySelectorAll('#liveness-body tr.liveness-row').forEach(function (row) {
      var recent = row.getAttribute('data-recent') === '1';
      row.hidden = !showAll && !recent;
    });
  }

  function applyComplianceFilter() {
    var active = document.querySelector('#compliance-filters button[aria-pressed="true"]');
    var wanted = active ? active.getAttribute('data-judgement-filter') : '逸脱疑い';
    document.querySelectorAll('#compliance-body tr.compliance-row').forEach(function (row) {
      var ruleHidden = row.getAttribute('data-rule-hidden') === '1';
      row.hidden = ruleHidden || (wanted !== 'all' && row.getAttribute('data-judgement') !== wanted);
    });
  }

  function setIndicator(state) {
    // state: 'updating' | 'ok' | 'error'
    indicatorEl.className = 'live-indicator live-indicator-' + state;
  }

  function refresh() {
    setIndicator('updating');
    fetch('/fragment.html', { cache: 'no-store' })
      .then(function (res) {
        if (!res.ok) { throw new Error('HTTP ' + res.status); }
        return res.text();
      })
      .then(function (htmlText) {
        container.innerHTML = htmlText;
        rewireInteractiveBits();
        lastUpdatedAt = new Date();
        setIndicator('ok');
      })
      .catch(function () {
        setIndicator('error');
      });
  }

  function tickStatusLabel() {
    if (!lastUpdatedAt) { return; }
    var seconds = Math.floor((new Date() - lastUpdatedAt) / 1000);
    statusEl.textContent = '最終更新: ' + seconds + '秒前';
  }

  refresh();
  setInterval(refresh, POLL_INTERVAL_MS);
  setInterval(tickStatusLabel, 1000);
})();
"""

_LIVE_CSS_EXTRA = """
.live-indicator {
  display: inline-block;
  width: 10px;
  height: 10px;
  border-radius: 999px;
  margin-right: 0.4rem;
  vertical-align: middle;
}
.live-indicator-updating { background: var(--info); animation: alv-pulse 0.9s ease-in-out infinite; }
.live-indicator-ok { background: var(--ok); }
.live-indicator-error { background: var(--bad); }
@keyframes alv-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.35; }
}
"""


def render_live_shell_html(*, scan_target: str, poll_interval_seconds: float) -> str:
    """Render the (mostly empty) live-mode HTML shell served at `alv
    serve`'s GET /. Body content is populated client-side on load via a
    fetch('/fragment.html') call (see _LIVE_JS), then re-fetched on an
    interval -- "画面リロード不要" per the live-mode request. The "最終更新
    N秒前" label + pulsing indicator dot (_LIVE_CSS_EXTRA's
    live-indicator-updating class) are the "ちゃんと動いている" signal the
    live-mode request calls out as its most important requirement.
    """
    poll_ms = int(poll_interval_seconds * 1000)
    return f"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>agent-log-verifier live dashboard</title>
<style>{_CSS}{_LIVE_CSS_EXTRA}</style>
</head>
<body>
<header class="site">
  <h1>agent-log-verifier live dashboard</h1>
  <span class="sub">対象: {_esc(scan_target)}</span>
  <span class="sub"><span id="alv-live-indicator" class="live-indicator live-indicator-updating"></span>
    <span id="alv-live-status">最終更新: -</span></span>
</header>
<main>
  <div id="alv-live-container">
    <p class="lead">読み込み中...</p>
  </div>
</main>
<footer class="site">ローカルサーバーからライブ配信中です。外部通信は行いません（localhost バインドのみ）。</footer>
<script>window.__ALV_POLL_INTERVAL_MS__ = {poll_ms};</script>
<script>{_LIVE_JS}</script>
</body>
</html>
"""
