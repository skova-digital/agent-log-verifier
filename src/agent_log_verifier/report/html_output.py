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

[Coordinator UI-redesign request, 2026-07-11]: the original one-shot
dashboard rendered every Finding as one long vertically-stacked page ("デ
ータのダンプ" -- a data dump), which at real-log scale (hundreds of
liveness/compliance rows) produced an unusably long page dominated by
warning-colored stopped_suspected badges for agents that had, in
practice, simply finished normally hours ago. This module was rewritten
around 3 principles instead:
  1. A hero KPI block (3 numbers + a "no issues" all-clear state) that
     answers "is everything fine?" in the time it takes to load the page,
     before any table is read at all.
  2. Liveness's stopped_suspected status is split into two *displayed*
     buckets by elapsed time (not by the detector, which still emits one
     4-value CompletionStatus -- detectors/liveness.py is untouched):
     "stopped_suspected + elapsed <= 2h" (something to actually worry
     about right now, kept in warning color) vs "stopped_suspected +
     elapsed > 2h" (almost certainly an agent that finished normally and
     was simply never correlated with a completion signal -- demoted to
     a neutral gray "終了（推定）" label and hidden by default). This
     split is a *display* decision made entirely in this module; it does
     not change Finding.judgement, which still reports the detector's
     original 4-value status verbatim in the underlying data.
  3. Tabs instead of vertically-stacked sections, each table capped at a
     fixed height with internal scrolling and a 20-row default + "さらに
     表示" pagination, so the page itself never grows taller than one
     viewport regardless of how many findings a real scan produces.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, UTC

from agent_log_verifier.detectors.base import Finding
from agent_log_verifier.report.breakdown import ErrorBreakdown

# "直近24時間" recency window, used for both the liveness "show all"
# toggle's baseline and the compliance "過去分" bucket split.
_RECENCY_WINDOW_MINUTES = 24 * 60

# A stopped_suspected agent past this elapsed-time threshold is treated
# as "ほとんどが正常終了" (see module docstring point 2) and demoted to a
# neutral "終了（推定）" display bucket, hidden by default rather than
# shown in warning color.
_STOPPED_RECENT_THRESHOLD_MINUTES = 120

# Hero KPI's "直近1時間の新規逸脱疑い" window.
_NEW_DEVIATION_WINDOW_MINUTES = 60

# Default visible row count per table before "さらに表示" is needed.
_DEFAULT_VISIBLE_ROWS = 20

# Matches the fixed prefix build_liveness_finding() always emits:
# "{MARKER} {agent_label} ({agentType})  " followed by a status-specific
# tail. MARKER and agentType are both plain words in every real fixture/
# demo sample (README quickstart, tests/fixtures/project_layout/*), so a
# conservative non-greedy match is deliberately used rather than a fully
# permissive one, to avoid swallowing the tail into agent_label/agentType
# on a malformed or future-reworded message.
_LIVENESS_MESSAGE_RE = re.compile(r"^\S+\s+(?P<agent_label>.+?)\s+\((?P<agent_type>[^()]+)\)\s{2}")

# Every status message now embeds an elapsed-minutes figure when the
# transcript has any events (see build_liveness_finding()'s
# elapsed_note); this regex extracts it for the 最終更新 column.
_ELAPSED_MINUTES_RE = re.compile(r"最終更新:\s*(?P<minutes>\d+)分前")

# Strips the leading elapsed-time note off the message tail when
# building the 詳細 column (the 最終更新 column already shows it).
_DETAIL_ELAPSED_PREFIX_RE = re.compile(r"^最終更新:\s*\d+分前\s*")

# Display bucket -> (badge CSS class, human label). Liveness's 4
# CompletionStatus values (running/completed/stopped_suspected/unknown)
# are expanded to 5 *display* buckets here: stopped_suspected is split
# into stopped_recent (still warning-colored) and stopped_stale (demoted
# to neutral gray) by elapsed time -- see module docstring point 2.
_LIVENESS_DISPLAY_STYLE: dict[str, tuple[str, str]] = {
    "running": ("info", "実行中"),
    # The check mark is the visible face of the zero-token auto-
    # verification (GitHub-Actions idiom: green check = verified done,
    # not merely "not running").
    "completed": ("ok", "✓ 完了"),
    "stopped_recent": ("warn", "停止疑い"),
    "stopped_stale": ("muted", "終了（推定）"),
    "unknown": ("muted", "判定不能"),
}

# Plain-language "what does this mean / what do I do" per status, shown
# as badge tooltips and in the どうすればいい? help section. The operator
# of this dashboard is explicitly NOT assumed to be an engineer ("見た
# ところで取れる手段を知らない" -- the state label alone is not
# actionable); every status answers both questions in one sentence each.
_LIVENESS_STATUS_GUIDE: dict[str, str] = {
    "running": "いま作業中です。対応は不要です。",
    "completed": (
        "作業の終了をログから自動確認済みです（完了報告の受領・完了通知の受領・"
        "最終報告で終わる形、のいずれかを照合）。対応は不要です。"
    ),
    "stopped_recent": (
        "完了報告・完了通知・正常終了の形のどれもログに見つからないまま更新が"
        "止まっています。自動確認をすり抜けた本物の停止の可能性が高いので、"
        "該当セッションの Claude を開いて様子を見てください。"
    ),
    "stopped_stale": "過去の実行です。対応は不要です。",
    "unknown": "完了を確かめる手がかりがログにない実行です。基本的に対応は不要です。",
}

_COMPLIANCE_JUDGEMENT_STYLE: dict[str, tuple[str, str]] = {
    "遵守": ("ok", "遵守"),
    "逸脱疑い": ("warn", "逸脱疑い"),
    "判定不能": ("muted", "判定不能"),
}

_COMPLIANCE_STATUS_GUIDE: dict[str, str] = {
    "遵守": "指示どおりに実行されたことを確認できました。対応は不要です。",
    "逸脱疑い": (
        "指示と実際の行動に食い違いの可能性を機械検出しました。誤検知も多いため、"
        "気になるものだけ該当セッションで確認してください。"
    ),
    "判定不能": "機械では判定しきれなかったものです。急ぎの対応は不要です。",
}


@dataclass(frozen=True)
class _LivenessRow:
    """One parsed liveness Finding, ready for table rendering."""

    agent_label: str
    agent_type: str
    judgement: str  # detector's original 4-value CompletionStatus, unmodified
    message: str
    detail: str  # explanation tail only -- the 詳細 column (see _parse_liveness_finding)
    task_summary: str | None  # human task label (Finding extra field; see liveness._summarize_task)
    elapsed_minutes: int | None  # None when judgement carries no elapsed-time figure (see module docstring)

    @property
    def display_bucket(self) -> str:
        """The *display* bucket this row is rendered/colored/filtered as
        (see module docstring point 2). Only stopped_suspected is split;
        running/completed/unknown pass through as their own judgement
        value, matching _LIVENESS_DISPLAY_STYLE's keys.
        """
        if self.judgement != "stopped_suspected":
            return self.judgement
        if self.elapsed_minutes is not None and self.elapsed_minutes > _STOPPED_RECENT_THRESHOLD_MINUTES:
            return "stopped_stale"
        return "stopped_recent"

    @property
    def is_default_visible(self) -> bool:
        """True if this row appears in the default (non-"show all")
        view. Monitoring-UI convention (monitoring-ui-patterns research):
        the default view is time-scoped -- running agents always show,
        and anything else shows only if it was active within the last
        24 hours. A 41-day-old "完了" or workflow-remnant "判定不能" is
        history, not status, and lives behind the show-all toggle. Rows
        whose age is unknowable stay visible (fail open, same stance as
        _is_within_minutes)."""
        if self.judgement == "running":
            return True
        if self.display_bucket == "stopped_stale":
            return False
        if self.elapsed_minutes is None:
            return True
        return self.elapsed_minutes <= 24 * 60


def _parse_liveness_finding(finding: Finding) -> _LivenessRow:
    match = _LIVENESS_MESSAGE_RE.match(finding.message)
    agent_label = match.group("agent_label") if match else finding.message
    agent_type = match.group("agent_type") if match else "-"

    elapsed_minutes: int | None = None
    elapsed_match = _ELAPSED_MINUTES_RE.search(finding.message)
    if elapsed_match:
        elapsed_minutes = int(elapsed_match.group("minutes"))

    # The 詳細 column shows ONLY the explanation tail of the CLI message.
    # Everything before it (marker, agent id, agent type, 最終更新) is
    # already its own column, and repeating it pushed the one genuinely
    # new piece of information -- the auto-verification evidence -- past
    # the cell's ellipsis, i.e. invisible exactly when it mattered.
    detail = finding.message[match.end() :] if match else finding.message
    detail = _DETAIL_ELAPSED_PREFIX_RE.sub("", detail, count=1).strip()

    task_summary = getattr(finding, "task_summary", None)

    return _LivenessRow(
        agent_label=agent_label,
        agent_type=agent_type,
        judgement=finding.judgement or "unknown",
        message=finding.message,
        detail=detail or finding.message,
        task_summary=task_summary if isinstance(task_summary, str) and task_summary else None,
        elapsed_minutes=elapsed_minutes,
    )


def _sort_liveness_rows_running_first(rows: list[_LivenessRow]) -> list[_LivenessRow]:
    """"今動いている agent が最初に目に入る" -- running rows pinned to the
    top, then everything else newest-first by elapsed_minutes.

    The original single-key version (running / not-running only) kept
    non-running rows in discovery order = agent-id glob order, which is
    effectively random by date -- a 44-day-old completed agent could sit
    directly under the running rows and read like the dashboard itself
    was stale (2026-07-12 operator report). Rows with no elapsed figure
    sort last (they carry no recency signal), preserving relative order
    among themselves via sort stability.
    """
    def sort_key(row: _LivenessRow) -> tuple[int, float]:
        running = 0 if row.judgement == "running" else 1
        elapsed = float(row.elapsed_minutes) if row.elapsed_minutes is not None else float("inf")
        return (running, elapsed)

    return sorted(rows, key=sort_key)


def _is_within_minutes(reference: datetime | None, *, now: datetime, minutes: float) -> bool:
    if reference is None:
        return True  # fail open: unattributable findings are not silently excluded
    return (now - reference) <= timedelta(minutes=minutes)


def _parse_reference_timestamp(finding: Finding) -> datetime | None:
    """Reads the `reference_timestamp` extra field cli.py's
    _tag_findings_with_reference_timestamp() stamps onto every Finding
    (Finding.model_config allows extra fields; see detectors/base.py).
    Falls back to None (defensively) for a Finding that predates this
    tagging or was constructed directly without it (e.g. this module's
    own unit tests construct bare Findings) -- see _is_within_minutes's
    fail-open behavior for how a None is then treated."""
    raw = getattr(finding, "reference_timestamp", None)
    if raw is None or not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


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
    """Human-scale relative time: minutes only reads well for the first
    couple of hours; "59239分前" is noise where "41日前" is information.
    """
    minutes = row.elapsed_minutes
    if minutes is None:
        return "-"
    if minutes < 120:
        return f"{minutes}分前"
    if minutes < 48 * 60:
        return f"{minutes // 60}時間前"
    return f"{minutes // (24 * 60)}日前"


def _resizable_th(label: str, col_index: int) -> str:
    """A header cell with a drag handle on its right edge (all columns
    but each table's last, which absorbs leftover width)."""
    return (
        f"<th>{label}"
        f'<span class="col-resizer" data-col="{col_index}" '
        f'title="ドラッグで列幅変更 / ダブルクリックでリセット"></span></th>'
    )


def _msg_cell(message: str) -> str:
    """A message cell rendered as a single-line, ellipsis-truncated span
    (via CSS) that expands to full text on click (via the .msg-cell.
    expanded class toggled by _JS's click handler) -- "長文メッセージが
    行の高さを暴れさせている" was the complaint driving this; a table row's
    height is now fixed regardless of message length until the operator
    explicitly asks to see the whole thing.
    """
    escaped = _esc(message)
    return f'<td class="msg"><span class="msg-cell" title="クリックで全文表示" data-full="{escaped}">{escaped}</span></td>'


def _render_liveness_rows(rows: list[_LivenessRow]) -> str:
    if not rows:
        return '<tr><td colspan="5" class="empty">liveness findings はありません。</td></tr>'

    out: list[str] = []
    for i, row in enumerate(rows):
        bucket = row.display_bucket
        css_class, label = _LIVENESS_DISPLAY_STYLE.get(bucket, ("muted", bucket))
        guide = _LIVENESS_STATUS_GUIDE.get(bucket, "")
        default_visible_flag = "1" if row.is_default_visible else "0"
        page_hidden = "1" if i >= _DEFAULT_VISIBLE_ROWS else "0"
        # GitHub-Actions-style running indicator: a spinner IS the state.
        spinner = '<span class="spinner"></span>' if bucket == "running" else ""
        # Task label as the row's primary identity, agent id demoted to a
        # small mono sub-line ("このAgent IDだけじゃ、こっちはわからない"
        # -- the operator recognizes work by what was ordered, not by
        # hash). Rows without any recoverable label fall back to showing
        # the agent id as the main line, unchanged from before.
        if row.task_summary:
            task_cell = (
                f'<span class="task-label" title="{_esc(row.task_summary)}">{_esc(row.task_summary)}</span>'
                f'<span class="agent-sub">{_esc(row.agent_label)}</span>'
            )
        else:
            task_cell = f'<span class="agent-sub agent-sub-only">{_esc(row.agent_label)}</span>'
        out.append(
            f'<tr class="liveness-row" data-bucket="{_esc(bucket)}" '
            f'data-default-visible="{default_visible_flag}" data-page-hidden="{page_hidden}" '
            f'data-row-index="{i}">'
            f"<td>{task_cell}</td>"
            f"<td>{_esc(row.agent_type)}</td>"
            f'<td><span class="badge badge-{css_class}" title="{_esc(guide)}">{spinner}{_esc(label)}</span></td>'
            f'<td class="elapsed-cell">{_esc(_elapsed_label(row))}</td>'
            f"{_msg_cell(row.detail)}"
            f"</tr>"
        )
    return "\n".join(out)


def _render_compliance_rows(rows: list[tuple[Finding, bool, bool]]) -> str:
    """rows: list of (finding, is_recent, is_new_deviation) tuples, pre-
    computed by _build_compliance_rows() against one shared `now` value
    (a plain tuple rather than a dataclass, deliberately, so "is this
    finding recent" is computed exactly once per finding against one
    shared instant instead of each row lazily calling datetime.now()
    itself and potentially drifting across rows in a single render
    pass)."""
    if not rows:
        return '<tr><td colspan="3" class="empty">compliance findings はありません。</td></tr>'

    out: list[str] = []
    for i, (finding, is_recent, _is_new_deviation) in enumerate(rows):
        judgement = finding.judgement or "判定不能"
        css_class, label = _COMPLIANCE_JUDGEMENT_STYLE.get(judgement, ("muted", judgement))
        recent_flag = "1" if is_recent else "0"
        page_hidden = "1" if i >= _DEFAULT_VISIBLE_ROWS else "0"
        out.append(
            f'<tr class="compliance-row" data-judgement="{_esc(judgement)}" '
            f'data-rule-id="{_esc(finding.rule_id)}" '
            f'data-recent="{recent_flag}" data-page-hidden="{page_hidden}" data-row-index="{i}">'
            f"<td>{_esc(finding.rule_id)}</td>"
            f'<td><span class="badge badge-{css_class}">{_esc(label)}</span></td>'
            f"{_msg_cell(finding.message)}"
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

/* Hero KPI block -- "3秒で健全性が分かる" is this block's entire job. */
.hero {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 0.75rem;
  margin-bottom: 1rem;
}
.hero-card {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 1.25rem 1rem;
  text-align: center;
}
.hero-card .v { font-size: 2.2rem; font-weight: 700; line-height: 1.2; }
.hero-card .l { color: var(--muted); font-size: 0.85rem; margin-top: 0.25rem; }
.hero-card .v.warn { color: var(--warn); }
.hero-card .v.ok { color: var(--ok); }
.hero-allclear {
  background: var(--ok-bg);
  border: 1px solid var(--ok);
  border-radius: 10px;
  padding: 1rem 1.25rem;
  margin-bottom: 1.5rem;
  display: flex;
  align-items: center;
  gap: 0.75rem;
  color: var(--ok);
  font-size: 1.15rem;
  font-weight: 700;
}
.hero-allclear .dot {
  width: 14px; height: 14px; border-radius: 999px; background: var(--ok); flex: none;
}
.hero-attention {
  background: var(--warn-bg);
  border: 1px solid var(--warn);
  border-radius: 10px;
  padding: 1rem 1.25rem;
  margin-bottom: 1.5rem;
  display: flex;
  align-items: center;
  gap: 0.75rem;
  font-weight: 700;
}
.hero-attention .dot {
  width: 14px; height: 14px; border-radius: 999px; background: var(--warn); flex: none;
}
@media (max-width: 640px) {
  .hero { grid-template-columns: 1fr; }
}

/* Tabs */
.tabs { display: flex; gap: 0.25rem; margin-bottom: 0; border-bottom: 1px solid var(--border); }
.tab-btn {
  background: transparent;
  border: none;
  border-bottom: 3px solid transparent;
  padding: 0.6rem 1.1rem;
  font-size: 0.95rem;
  font-weight: 700;
  color: var(--muted);
  cursor: pointer;
}
.tab-btn[aria-selected="true"] { color: var(--accent); border-bottom-color: var(--accent); }
.tab-panel[hidden] { display: none; }
.tab-panel {
  background: var(--card);
  border: 1px solid var(--border);
  border-top: none;
  border-radius: 0 0 10px 10px;
  padding: 1.25rem;
  margin-bottom: 1.5rem;
}

.lead { color: var(--muted); font-size: 0.925rem; margin: 0 0 0.5rem; }
.auto-verified-count { color: var(--ok); font-weight: 600; }
.auto-verify-note {
  color: var(--muted);
  font-size: 0.8rem;
  margin: 0 0 1rem;
  padding: 0.5rem 0.75rem;
  background: var(--ok-bg);
  border-radius: 6px;
  display: inline-block;
}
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
/* Rows hidden by the page limit are announced, not paged through: the
   表示行数 select is the single row-count control (the old さらに表示
   button silently pushed the limit past the select's displayed value,
   leaving the two out of sync). */
.more-note {
  margin: 0.4rem 0 0;
  text-align: center;
  font-size: 0.8rem;
  color: var(--muted);
}

/* Table: capped height + internal scroll, so the page itself never grows
   taller than one viewport no matter how many rows a real scan produces. */
.table-wrap {
  overflow: auto;
  max-height: 480px;
  border: 1px solid var(--border);
  border-radius: 8px;
}
table.rec {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.85rem;
  /* Fixed layout: column widths come from the colgroup (and the
     operator's drag-resizing), not from content -- long task labels /
     messages clip to one line instead of wrapping and re-flowing the
     whole table (「作業内容とか長くて改行されてる」). */
  table-layout: fixed;
}
table.rec th, table.rec td {
  border-bottom: 1px solid var(--border);
  /* Column rules: with resizable widths there is no other visual cue
     for where one column ends (operator request, 2026-07-12). */
  border-right: 1px solid var(--border);
  padding: 0.5rem 0.6rem;
  text-align: left;
  vertical-align: top;
  overflow: hidden;
}
table.rec th:last-child, table.rec td:last-child { border-right: none; }
table.rec th {
  position: relative;  /* anchors .col-resizer */
  white-space: nowrap;
  text-overflow: ellipsis;
}
.col-resizer {
  position: absolute;
  top: 0;
  /* Fully inside the th: an overhanging handle gets painted over (and
     hit-test-stolen) by the NEXT th, which halves its clickable area
     -- verified via elementFromPoint during Playwright testing. */
  right: 0;
  width: 8px;
  height: 100%;
  cursor: col-resize;
  user-select: none;
  z-index: 2;
}
.col-resizer:hover, .col-resizer.dragging {
  border-right: 3px solid var(--info);
}
.page-size-label {
  color: var(--muted);
  font-size: 0.85rem;
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
}
table.rec thead th {
  background: #eef1f5;
  position: sticky;
  top: 0;
  z-index: 1;
}
table.rec td.empty { text-align: center; color: var(--muted); padding: 1.25rem; }

/* Message cell: single-line ellipsis by default, click to expand. */
td.msg { color: var(--muted); max-width: 1px; width: 45%; }
.msg-cell {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
}
.msg-cell.expanded { white-space: normal; overflow: visible; text-overflow: clip; cursor: text; }

.badge {
  display: inline-block;
  padding: 0.15rem 0.55rem;
  border-radius: 999px;
  font-size: 0.78rem;
  font-weight: 700;
  white-space: nowrap;
}
.badge-ok { background: var(--ok-bg); color: var(--ok); }
.badge-warn { background: var(--warn-bg); color: var(--warn); }
.badge-bad { background: var(--bad-bg); color: var(--bad); }
.badge-info { background: var(--info-bg); color: var(--info); }
.badge-muted { background: #eef1f5; color: var(--muted); }
.spinner {
  display: inline-block;
  width: 9px; height: 9px;
  border: 2px solid var(--info);
  border-top-color: transparent;
  border-radius: 999px;
  margin-right: 0.35rem;
  vertical-align: -1px;
  animation: alv-spin 0.8s linear infinite;
}
@keyframes alv-spin { to { transform: rotate(360deg); } }
/* Monitoring-UI convention: IDs in monospace, all figures tabular so
   columns of timestamps/counts align vertically while live-updating. */
.task-label {
  display: block;
  font-weight: 600;
  color: var(--text);
  line-height: 1.35;
  /* One line, ellipsis-clipped: row heights stay uniform however long
     the order label is. Full text lives in the title tooltip, and the
     operator can drag the column wider to read it in place. */
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.agent-sub {
  display: block;
  font-family: ui-monospace, "Cascadia Mono", Consolas, monospace;
  font-size: 0.72rem;
  color: var(--muted);
  margin-top: 2px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.agent-sub-only {
  font-size: 0.82rem;
  margin-top: 0;
}
/* Compliance table keeps its mono first column (rule_id) -- the shared
   td:first-child mono rule was retired when the liveness first column
   became the human task label. */
#compliance-body td:first-child {
  font-family: ui-monospace, "Cascadia Mono", Consolas, monospace;
  font-size: 0.82rem;
}
.elapsed-cell { white-space: nowrap; }
table.rec td { font-variant-numeric: tabular-nums; }
.hero-card .v { font-variant-numeric: tabular-nums; }
footer.site {
  text-align: center;
  color: var(--muted);
  font-size: 0.8rem;
  padding: 1.5rem;
}
tr[hidden] { display: none; }

/* Breakdown tab: two side-by-side tables (category / tool). Falls back
   to stacked on narrow viewports. Numeric columns right-align so the
   眼 slides down them naturally. */
.breakdown-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(360px, 1fr));
  gap: 1rem;
  margin-top: 0.5rem;
}
.breakdown-col { min-width: 0; }
.breakdown-h3 {
  margin: 0 0 0.5rem;
  font-size: 0.9rem;
  color: var(--muted);
  font-weight: 600;
  letter-spacing: 0.02em;
}
.breakdown-wrap { max-height: 480px; }
table.rec td.num, table.rec th.num {
  text-align: right;
  font-variant-numeric: tabular-nums;
}
"""

_MESSAGE_EXPAND_JS = """
(function () {
  // Message cell expand-on-click, via event delegation on `document` --
  // registered exactly once at page load (not inside _JS/runDashboardJs,
  // which the live dashboard re-invokes on every fragment refresh; a
  // delegated listener on `document` itself is never destroyed by an
  // innerHTML swap of a descendant container, so re-registering it on
  // every refresh would stack up duplicate listeners that each fire
  // once per click, compounding on every 10s poll).
  document.addEventListener('click', function (ev) {
    var cell = ev.target.closest('.msg-cell');
    if (!cell) { return; }
    cell.classList.toggle('expanded');
  });
})();
"""

_TABLE_UX_JS = """
(function () {
  // Column drag-resize + rows-per-page select, both via delegation on
  // `document` (same once-only pattern as the message-expand handler:
  // fragment swaps replace the tables and selects wholesale, but a
  // delegated listener neither dies with them nor stacks duplicates).
  // Widths and page size persist to localStorage; the restore side
  // lives in _JS/runDashboardJs so it re-applies after every swap.
  function saveWidths(table) {
    var key = table.getAttribute('data-colwidths-key');
    if (!key) { return; }
    var cols = Array.prototype.map.call(
      table.querySelectorAll('colgroup col'),
      function (c) { return c.style.width || ''; }
    );
    try {
      localStorage.setItem(key, JSON.stringify({ cols: cols, table: table.style.width || '' }));
    } catch (e) {}
  }

  document.addEventListener('mousedown', function (ev) {
    var handle = ev.target.closest('.col-resizer');
    if (!handle) { return; }
    ev.preventDefault();
    var table = handle.closest('table');
    var cols = table.querySelectorAll('colgroup col');
    var ths = table.querySelectorAll('thead th');
    // Remember the server-default widths once, so double-click reset can
    // restore them; then freeze every column at its current rendered px
    // so only the dragged one moves.
    Array.prototype.forEach.call(ths, function (h, i) {
      var c = cols[i];
      if (!c) { return; }
      if (!c.dataset.alvDefault) { c.dataset.alvDefault = c.style.width || ''; }
      c.style.width = h.offsetWidth + 'px';
    });
    table.style.width = table.offsetWidth + 'px';
    var idx = parseInt(handle.getAttribute('data-col'), 10);
    var startX = ev.clientX;
    var startW = ths[idx].offsetWidth;
    var startTableW = table.offsetWidth;
    handle.classList.add('dragging');
    function onMove(e) {
      var w = Math.max(60, startW + (e.clientX - startX));
      cols[idx].style.width = w + 'px';
      // Grow/shrink the table with the column: neighbours keep their
      // width and the wrapper scrolls horizontally when it overflows.
      table.style.width = (startTableW + (w - startW)) + 'px';
    }
    function onUp() {
      document.removeEventListener('mousemove', onMove);
      document.removeEventListener('mouseup', onUp);
      handle.classList.remove('dragging');
      saveWidths(table);
    }
    document.addEventListener('mousemove', onMove);
    document.addEventListener('mouseup', onUp);
  });

  document.addEventListener('dblclick', function (ev) {
    var handle = ev.target.closest('.col-resizer');
    if (!handle) { return; }
    var table = handle.closest('table');
    table.querySelectorAll('colgroup col').forEach(function (c) {
      if (c.dataset.alvDefault !== undefined) { c.style.width = c.dataset.alvDefault; }
    });
    table.style.width = '';
    var key = table.getAttribute('data-colwidths-key');
    if (key) { try { localStorage.removeItem(key); } catch (e) {} }
  });

  document.addEventListener('change', function (ev) {
    var sel = ev.target.closest('select.page-size-select');
    if (!sel) { return; }
    var body = document.getElementById(sel.getAttribute('data-body'));
    if (!body) { return; }
    body.setAttribute('data-page-limit', sel.value);
    try { localStorage.setItem(sel.getAttribute('data-store'), sel.value); } catch (e) {}
    if (window.__alvApplyVisibility) { window.__alvApplyVisibility(); }
  });
})();
"""

_JS = """
(function () {
  // --- Tabs ---
  var tabButtons = document.querySelectorAll('.tab-btn');
  tabButtons.forEach(function (btn) {
    btn.addEventListener('click', function () {
      var target = btn.getAttribute('data-tab-target');
      document.querySelectorAll('.tab-btn').forEach(function (b) {
        b.setAttribute('aria-selected', b === btn ? 'true' : 'false');
      });
      document.querySelectorAll('.tab-panel').forEach(function (panel) {
        panel.hidden = panel.id !== target;
      });
    });
  });

  // --- Persisted table UX state (runs on load AND after every fragment
  // swap, since the swap hands us pristine server-default tables) ---
  document.querySelectorAll('table[data-colwidths-key]').forEach(function (table) {
    var stored = null;
    try { stored = JSON.parse(localStorage.getItem(table.getAttribute('data-colwidths-key')) || 'null'); } catch (e) {}
    if (!stored || !stored.cols) { return; }
    var cols = table.querySelectorAll('colgroup col');
    stored.cols.forEach(function (w, i) {
      var c = cols[i];
      if (!c) { return; }
      if (!c.dataset.alvDefault) { c.dataset.alvDefault = c.style.width || ''; }
      if (w) { c.style.width = w; }
    });
    if (stored.table) { table.style.width = stored.table; }
  });

  document.querySelectorAll('select.page-size-select').forEach(function (sel) {
    var body = document.getElementById(sel.getAttribute('data-body'));
    if (!body) { return; }
    // Stored page size seeds the limit once per page load; after swaps
    // the previous DOM's limit is carried over by restoreUiState (which
    // may legitimately exceed it via さらに表示), so don't clobber it.
    if (!window.__alvPageSizeInit) {
      var storedSize = null;
      try { storedSize = localStorage.getItem(sel.getAttribute('data-store')); } catch (e) {}
      if (storedSize) { body.setAttribute('data-page-limit', storedSize); }
    }
    var limit = body.getAttribute('data-page-limit') || '20';
    var hasOption = Array.prototype.some.call(sel.options, function (o) { return o.value === limit; });
    if (hasOption) { sel.value = limit; }
  });
  window.__alvPageSizeInit = true;

  // --- Liveness tab: default-visible bucket toggle + pagination ---
  function applyLivenessVisibility() {
    var showAllBuckets = document.getElementById('toggle-show-stale').getAttribute('aria-pressed') === 'true';
    var pageLimit = parseInt(document.getElementById('liveness-body').getAttribute('data-page-limit') || '20', 10);
    // Paginate within the *eligible* (bucket-filtered) set, not the raw
    // row index -- otherwise hidden stale rows consume the page budget
    // and a lone running agent past index 20 would never show.
    var eligible = 0;
    var shown = 0;
    document.querySelectorAll('#liveness-body tr.liveness-row').forEach(function (row) {
      var defaultVisible = row.getAttribute('data-default-visible') === '1';
      var bucketHidden = !showAllBuckets && !defaultVisible;
      var pageHidden = false;
      if (!bucketHidden) {
        pageHidden = eligible >= pageLimit;
        eligible += 1;
      }
      row.hidden = bucketHidden || pageHidden;
      if (!row.hidden) { shown += 1; }
    });
    // The 表示行数 select is the ONLY row-count control; rows beyond the
    // limit are announced rather than paged through (a separate さらに
    // 表示 button used to push the limit past the select's displayed
    // value, desynchronizing the two).
    var moreNote = document.getElementById('liveness-more-note');
    if (moreNote) {
      var hiddenByPage = Math.max(0, eligible - pageLimit);
      moreNote.hidden = hiddenByPage === 0;
      moreNote.textContent = '他 ' + hiddenByPage + ' 件は非表示です（「表示行数」で調整できます）';
    }
    // Friendly empty state: with 0 visible rows the table would otherwise
    // be a bare header, which reads as "broken" rather than "all clear".
    var emptyRow = document.getElementById('liveness-empty-state');
    if (!emptyRow) {
      var body = document.getElementById('liveness-body');
      if (body) {
        emptyRow = document.createElement('tr');
        emptyRow.id = 'liveness-empty-state';
        emptyRow.innerHTML = '<td colspan="5" class="empty">現在表示対象のエージェントはありません'
          + '（走行中・直近の停止疑いとも 0）。「終了（推定）も表示」で過去分を確認できます。</td>';
        body.appendChild(emptyRow);
      }
    }
    if (emptyRow) { emptyRow.hidden = shown !== 0; }
  }

  var showStaleBtn = document.getElementById('toggle-show-stale');
  if (showStaleBtn) {
    showStaleBtn.addEventListener('click', function () {
      var pressed = showStaleBtn.getAttribute('aria-pressed') === 'true';
      showStaleBtn.setAttribute('aria-pressed', String(!pressed));
      showStaleBtn.textContent = !pressed ? '終了（推定）を隠す' : '終了（推定）も表示';
      applyLivenessVisibility();
    });
  }

  applyLivenessVisibility();

  // --- Compliance tab: judgement filter + rule filter + recency toggle
  // + pagination ---
  function applyComplianceVisibility() {
    var active = document.querySelector('#compliance-filters button[aria-pressed="true"]');
    var wanted = active ? active.getAttribute('data-judgement-filter') : '逸脱疑い';
    // The rule_id select shipped unwired in the first dashboard build (a
    // decorative control); discovered when LOOP-00x rows joined the
    // table and filtering to them did nothing.
    var ruleSel = document.getElementById('rule-id-filter');
    var wantedRule = ruleSel ? ruleSel.value : 'all';
    var showPast = document.getElementById('toggle-show-past').getAttribute('aria-pressed') === 'true';
    var pageLimit = parseInt(document.getElementById('compliance-body').getAttribute('data-page-limit') || '20', 10);
    var visibleCount = 0;
    document.querySelectorAll('#compliance-body tr.compliance-row').forEach(function (row) {
      var judgementMatches = wanted === 'all' || row.getAttribute('data-judgement') === wanted;
      var ruleMatches = wantedRule === 'all' || row.getAttribute('data-rule-id') === wantedRule;
      var recent = row.getAttribute('data-recent') === '1';
      var recencyMatches = showPast || recent;
      var eligible = judgementMatches && ruleMatches && recencyMatches;
      if (!eligible) { row.hidden = true; return; }
      visibleCount += 1;
      row.hidden = visibleCount > pageLimit;
    });
    var moreNote = document.getElementById('compliance-more-note');
    if (moreNote) {
      var hiddenByPage = Math.max(0, visibleCount - pageLimit);
      moreNote.hidden = hiddenByPage === 0;
      moreNote.textContent = '他 ' + hiddenByPage + ' 件は非表示です（「表示行数」で調整できます）';
    }
  }

  // Filter/toggle clicks deliberately do NOT touch data-page-limit: the
  // 表示行数 select owns it. (They used to reset it to 20 -- harmless
  // when a +20 button was the only way past 20, but it would now
  // silently contradict a 100/全部 selection.)
  var judgementButtons = document.querySelectorAll('#compliance-filters button[data-judgement-filter]');
  judgementButtons.forEach(function (btn) {
    btn.addEventListener('click', function () {
      judgementButtons.forEach(function (b) { b.setAttribute('aria-pressed', 'false'); });
      btn.setAttribute('aria-pressed', 'true');
      applyComplianceVisibility();
    });
  });

  var showPastBtn = document.getElementById('toggle-show-past');
  if (showPastBtn) {
    showPastBtn.addEventListener('click', function () {
      var pressed = showPastBtn.getAttribute('aria-pressed') === 'true';
      showPastBtn.setAttribute('aria-pressed', String(!pressed));
      showPastBtn.textContent = !pressed ? '過去分を隠す' : '過去分も表示';
      applyComplianceVisibility();
    });
  }

  var ruleFilterSel = document.getElementById('rule-id-filter');
  if (ruleFilterSel) {
    ruleFilterSel.addEventListener('change', function () {
      applyComplianceVisibility();
    });
  }
  applyComplianceVisibility();

  // Exposed for _TABLE_UX_JS's document-delegated page-size handler:
  // its listener outlives fragment swaps, while these two closures are
  // rebuilt against the fresh DOM on every runDashboardJs() -- the
  // global always points at the current pair.
  window.__alvApplyVisibility = function () {
    applyLivenessVisibility();
    applyComplianceVisibility();
  };
})();
"""


@dataclass(frozen=True)
class _HeroMetrics:
    running_count: int
    new_deviation_count: int
    stopped_recent_count: int
    is_all_clear: bool


def _compute_hero_metrics(
    *,
    liveness_rows: list[_LivenessRow],
    compliance_rows: list[tuple[Finding, bool, bool]],
) -> _HeroMetrics:
    running_count = sum(1 for row in liveness_rows if row.judgement == "running")
    stopped_recent_count = sum(1 for row in liveness_rows if row.display_bucket == "stopped_recent")
    new_deviation_count = sum(1 for _f, _recent, is_new in compliance_rows if is_new)

    is_all_clear = new_deviation_count == 0 and stopped_recent_count == 0

    return _HeroMetrics(
        running_count=running_count,
        new_deviation_count=new_deviation_count,
        stopped_recent_count=stopped_recent_count,
        is_all_clear=is_all_clear,
    )


def _render_hero_html(
    *,
    metrics: _HeroMetrics,
    generated_at: datetime,
    now: datetime,
    scan_stalled_after_seconds: int | None = None,
    scan_error: str | None = None,
) -> str:
    elapsed_seconds = max(0, int((now - generated_at).total_seconds()))

    # Scan-health override (issue #5, live incident 2026-07-15): a dead
    # or failing scan loop must never hide behind a green 問題なし banner
    # computed from stale findings. Scan health outranks finding counts;
    # the hero cards below still show the (stale) numbers.
    scan_problem: str | None = None
    if scan_error is not None:
        scan_problem = (
            f"スキャン失敗 -- 直前のスキャンがエラーで完了していません（{_esc(scan_error)}）。"
            f"表示は最終成功時点（{elapsed_seconds}秒前）のままです。"
        )
    elif scan_stalled_after_seconds is not None and elapsed_seconds > scan_stalled_after_seconds:
        scan_problem = (
            f"スキャン停滞 -- 最終成功スキャンが{elapsed_seconds}秒前です"
            f"（しきい値 {scan_stalled_after_seconds}秒）。表示は古い可能性があります。"
        )

    if scan_problem is not None:
        all_clear_html = f'<div class="hero-attention"><span class="dot"></span>{scan_problem}</div>'
    elif metrics.is_all_clear:
        all_clear_html = """
        <div class="hero-allclear"><span class="dot"></span>問題なし -- 直近1時間の新規逸脱疑い、
          直近2時間以内の停止疑いともにゼロです。</div>
        """
    else:
        # Statuspage-style banners state the condition in BOTH directions:
        # an amber "attention" banner when something needs a look, not
        # just a green one when nothing does.
        parts: list[str] = []
        if metrics.new_deviation_count > 0:
            parts.append(f"直近1時間の新規逸脱疑い {metrics.new_deviation_count}件")
        if metrics.stopped_recent_count > 0:
            parts.append(f"直近2時間以内の停止疑い {metrics.stopped_recent_count}件")
        all_clear_html = (
            '<div class="hero-attention"><span class="dot"></span>'
            f"要確認 -- {'、'.join(parts)}</div>"
        )
    return f"""
    {all_clear_html}
    <div class="hero">
      <div class="hero-card">
        <div class="v">{metrics.running_count}</div>
        <div class="l">走行中</div>
      </div>
      <div class="hero-card">
        <div class="v {"warn" if metrics.new_deviation_count > 0 else "ok"}">{metrics.new_deviation_count}</div>
        <div class="l">直近1時間の新規逸脱疑い</div>
      </div>
      <div class="hero-card">
        <div class="v">{elapsed_seconds}秒前</div>
        <div class="l">最終スキャン</div>
      </div>
    </div>
    """


@dataclass(frozen=True)
class _RenderedSections:
    """The body fragments shared between the static (`render_html`) and
    live (`render_fragment_html`, used by `alv serve`'s /fragment.html
    endpoint) renderers, so the row/filter markup is defined exactly once.
    """

    hero_html: str
    liveness_html: str
    compliance_html: str
    breakdown_html: str


def _build_compliance_rows(
    compliance_findings: list[Finding], *, now: datetime
) -> list[tuple[Finding, bool, bool]]:
    """Returns (finding, is_recent, is_new_deviation) tuples, computed
    against one shared `now` so every row in a single render pass uses
    the exact same instant rather than each row computing
    datetime.now() independently."""
    rows: list[tuple[Finding, bool, bool]] = []
    for finding in compliance_findings:
        reference_ts = _parse_reference_timestamp(finding)
        is_recent = _is_within_minutes(reference_ts, now=now, minutes=_RECENCY_WINDOW_MINUTES)
        is_new_deviation = (finding.judgement == "逸脱疑い") and _is_within_minutes(
            reference_ts, now=now, minutes=_NEW_DEVIATION_WINDOW_MINUTES
        )
        rows.append((finding, is_recent, is_new_deviation))
    return rows


def _render_breakdown_html(breakdown: ErrorBreakdown | None) -> str:
    """Render the 内訳 tab body. When breakdown is None (older callers)
    or when there are no errors, a neutral placeholder is shown instead
    of an empty table -- the tab is still there so the operator can
    confirm nothing failed rather than wonder if the tab is missing."""
    if breakdown is None or breakdown.total_errors == 0:
        placeholder = (
            "対象範囲でエラー結果は観測されていません。"
            if breakdown is not None
            else "この表示元では内訳の集計が未提供です。"
        )
        return f"""
    <section id="tab-panel-breakdown" class="tab-panel" role="tabpanel" aria-labelledby="tab-btn-breakdown" hidden>
      <p class="lead">{_esc(placeholder)}</p>
    </section>
    """

    category_rows = sorted(
        breakdown.counts_by_category.items(), key=lambda kv: (-kv[1], str(kv[0]))
    )
    tool_rows = sorted(breakdown.counts_by_tool.items(), key=lambda kv: (-kv[1], kv[0]))

    def _pct(n: int) -> str:
        return f"{(n / breakdown.total_errors * 100):.1f}%" if breakdown.total_errors else "-"

    category_body = "\n".join(
        f"<tr><td>{_esc(str(cat))}</td>"
        f'<td class="num">{count}</td>'
        f'<td class="num">{_esc(_pct(count))}</td></tr>'
        for cat, count in category_rows
        if count > 0
    ) or '<tr><td colspan="3" class="empty">カテゴリ別の内訳はありません。</td></tr>'

    tool_body = "\n".join(
        f"<tr><td>{_esc(tool)}</td>"
        f'<td class="num">{count}</td>'
        f'<td class="num">{_esc(_pct(count))}</td></tr>'
        for tool, count in tool_rows
    ) or '<tr><td colspan="3" class="empty">ツール別の内訳はありません。</td></tr>'

    return f"""
    <section id="tab-panel-breakdown" class="tab-panel" role="tabpanel" aria-labelledby="tab-btn-breakdown" hidden>
      <p class="lead">対象範囲の tool_result エラー <strong>{breakdown.total_errors}</strong> 件の内訳。
        カテゴリは実測プレフィックスから起こしており、未知の形状は「その他」に計上されます。</p>
      <div class="breakdown-grid">
        <div class="breakdown-col">
          <h3 class="breakdown-h3">カテゴリ別</h3>
          <div class="table-wrap breakdown-wrap">
            <table class="rec" aria-label="カテゴリ別内訳">
              <colgroup><col style="width:60%"><col style="width:20%"><col style="width:20%"></colgroup>
              <thead><tr><th>カテゴリ</th><th class="num">件数</th><th class="num">割合</th></tr></thead>
              <tbody>{category_body}</tbody>
            </table>
          </div>
        </div>
        <div class="breakdown-col">
          <h3 class="breakdown-h3">ツール別</h3>
          <div class="table-wrap breakdown-wrap">
            <table class="rec" aria-label="ツール別内訳">
              <colgroup><col style="width:60%"><col style="width:20%"><col style="width:20%"></colgroup>
              <thead><tr><th>ツール名</th><th class="num">件数</th><th class="num">割合</th></tr></thead>
              <tbody>{tool_body}</tbody>
            </table>
          </div>
        </div>
      </div>
    </section>
    """


def _build_sections(
    *,
    sessions: dict[str, int],
    findings: dict[str, list[Finding]],
    generated_at: datetime,
    now: datetime,
    breakdown: ErrorBreakdown | None = None,
    scan_stalled_after_seconds: int | None = None,
    scan_error: str | None = None,
) -> _RenderedSections:
    compliance_findings = findings.get("compliance", [])
    liveness_findings = findings.get("liveness", [])
    liveness_rows = _sort_liveness_rows_running_first([_parse_liveness_finding(f) for f in liveness_findings])
    compliance_rows = _build_compliance_rows(compliance_findings, now=now)

    metrics = _compute_hero_metrics(liveness_rows=liveness_rows, compliance_rows=compliance_rows)
    hero_html = _render_hero_html(
        metrics=metrics,
        generated_at=generated_at,
        now=now,
        scan_stalled_after_seconds=scan_stalled_after_seconds,
        scan_error=scan_error,
    )

    liveness_bucket_counts = _count_by(
        [row.display_bucket for row in liveness_rows],
        ["running", "completed", "stopped_recent", "stopped_stale", "unknown"],
    )

    rule_ids = sorted({f.rule_id for f in compliance_findings})
    rule_options = "\n".join(f'<option value="{_esc(r)}">{_esc(r)}</option>' for r in rule_ids)

    total_sessions = sum(sessions.values())
    session_desc = " / ".join(f"{name} {count}" for name, count in sessions.items())

    liveness_html = f"""
    <section id="tab-panel-liveness" class="tab-panel" role="tabpanel" aria-labelledby="tab-btn-liveness">
      <p class="lead">対象: {_esc(session_desc)}（計{total_sessions}）。
        実行中={liveness_bucket_counts['running']} /
        <span class="auto-verified-count">✓ 完了={liveness_bucket_counts['completed']}（自動確認済み）</span> /
        停止疑い={liveness_bucket_counts['stopped_recent']} / 終了（推定）={liveness_bucket_counts['stopped_stale']} /
        判定不能={liveness_bucket_counts['unknown']}。
        実行中のエージェントは常に最上部に表示されます。</p>
      <p class="auto-verify-note">完了はログの終了記録（完了報告の受領・完了通知の受領・最終報告で終わる形）を
        照合して自動判定しています。AI への問い合わせは行いません。根拠は各行の「詳細」列に表示されます。</p>
      <div class="toolbar">
        <button id="toggle-show-stale" class="btn-ghost" type="button" aria-pressed="false">終了（推定）も表示</button>
        <label class="page-size-label">表示行数:
          <select class="page-size-select" data-body="liveness-body" data-store="alv-pagesize-liveness">
            <option value="20">20</option>
            <option value="50">50</option>
            <option value="100">100</option>
            <option value="100000">全部</option>
          </select>
        </label>
      </div>
      <div class="table-wrap">
        <table class="rec" aria-label="死活一覧" data-colwidths-key="alv-colw-liveness">
          <colgroup>
            <col style="width:32%"><col style="width:12%"><col style="width:9%"><col style="width:11%"><col style="width:36%">
          </colgroup>
          <thead>
            <tr>
              {_resizable_th("作業内容", 0)}
              {_resizable_th("Agent Type", 1)}
              {_resizable_th("状態", 2)}
              {_resizable_th("最終更新", 3)}
              <th>詳細</th>
            </tr>
          </thead>
          <tbody id="liveness-body" data-page-limit="{_DEFAULT_VISIBLE_ROWS}">
            {_render_liveness_rows(liveness_rows)}
          </tbody>
        </table>
      </div>
      <p id="liveness-more-note" class="more-note" hidden></p>
    </section>
    """

    compliance_html = f"""
    <section id="tab-panel-compliance" class="tab-panel" role="tabpanel" aria-labelledby="tab-btn-compliance" hidden>
      <p class="lead">order prompt の制約に対する検出結果。既定では逸脱疑いのうち直近24時間のみ表示します。</p>
      <div class="toolbar" id="compliance-filters">
        <button class="btn" type="button" data-judgement-filter="逸脱疑い" aria-pressed="true">逸脱疑い</button>
        <button class="btn-ghost" type="button" data-judgement-filter="遵守" aria-pressed="false">遵守</button>
        <button class="btn-ghost" type="button" data-judgement-filter="判定不能" aria-pressed="false">判定不能</button>
        <button class="btn-ghost" type="button" data-judgement-filter="all" aria-pressed="false">全件</button>
        <button id="toggle-show-past" class="btn-ghost" type="button" aria-pressed="false">過去分も表示</button>
        <label class="page-size-label">表示行数:
          <select class="page-size-select" data-body="compliance-body" data-store="alv-pagesize-compliance">
            <option value="20">20</option>
            <option value="50">50</option>
            <option value="100">100</option>
            <option value="100000">全部</option>
          </select>
        </label>
        <label for="rule-id-filter" style="margin-left: auto; color: var(--muted); font-size: 0.85rem;">rule_id:</label>
        <select id="rule-id-filter">
          <option value="all">すべて</option>
          {rule_options}
        </select>
      </div>
      <div class="table-wrap">
        <table class="rec" aria-label="Compliance 検出結果" data-colwidths-key="alv-colw-compliance">
          <colgroup>
            <col style="width:16%"><col style="width:12%"><col style="width:72%">
          </colgroup>
          <thead>
            <tr>
              {_resizable_th("rule_id", 0)}
              {_resizable_th("judgement", 1)}
              <th>message</th>
            </tr>
          </thead>
          <tbody id="compliance-body" data-page-limit="{_DEFAULT_VISIBLE_ROWS}">
            {_render_compliance_rows(compliance_rows)}
          </tbody>
        </table>
      </div>
      <p id="compliance-more-note" class="more-note" hidden></p>
    </section>
    """

    breakdown_html = _render_breakdown_html(breakdown)

    return _RenderedSections(
        hero_html=hero_html,
        liveness_html=liveness_html,
        compliance_html=compliance_html,
        breakdown_html=breakdown_html,
    )


def _tabs_html() -> str:
    return """
    <div class="tabs" role="tablist">
      <button id="tab-btn-liveness" class="tab-btn" type="button" role="tab"
              aria-selected="true" aria-controls="tab-panel-liveness" data-tab-target="tab-panel-liveness">死活</button>
      <button id="tab-btn-compliance" class="tab-btn" type="button" role="tab"
              aria-selected="false" aria-controls="tab-panel-compliance"
              data-tab-target="tab-panel-compliance">Compliance</button>
      <button id="tab-btn-breakdown" class="tab-btn" type="button" role="tab"
              aria-selected="false" aria-controls="tab-panel-breakdown"
              data-tab-target="tab-panel-breakdown">内訳</button>
    </div>
    """


def render_html(
    *,
    scan_target: str,
    sessions: dict[str, int],
    findings: dict[str, list[Finding]],
    generated_at: datetime | None = None,
    breakdown: ErrorBreakdown | None = None,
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
    now = generated_at  # static dashboard: "now" IS the scan instant, so hero's elapsed-seconds reads exactly 0

    sections = _build_sections(
        sessions=sessions, findings=findings, generated_at=generated_at, now=now, breakdown=breakdown
    )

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
  {sections.hero_html}
  {_tabs_html()}
  {sections.liveness_html}
  {sections.compliance_html}
  {sections.breakdown_html}
</main>
<footer class="site">ローカル閲覧専用の静的レポートです。外部通信は行いません。</footer>
<script type="application/json" id="alv-data">{embedded_json}</script>
<script>{_MESSAGE_EXPAND_JS}</script>
<script>{_TABLE_UX_JS}</script>
<script>{_JS}</script>
</body>
</html>
"""


def render_fragment_html(
    *,
    sessions: dict[str, int],
    findings: dict[str, list[Finding]],
    generated_at: datetime | None = None,
    breakdown: ErrorBreakdown | None = None,
    scan_stalled_after_seconds: int | None = None,
    scan_error: str | None = None,
) -> str:
    """Render just the body sections (hero + tabs + liveness table +
    compliance table), no outer <html>/<head>/<body> shell. Used by `alv
    serve`'s GET /fragment.html endpoint: the live shell
    (render_live_shell_html) fetches this on an interval and swaps it
    into a container div, which re-runs the row markup/filter-button
    wiring without a full page reload. Kept as a thin wrapper around
    _build_sections() so the row/badge/filter markup itself is defined
    exactly once, shared with the static render_html() above.

    generated_at defaults to "now" when omitted (live mode has no
    meaningful separate "scan instant" the caller always has on hand
    the way the static dashboard does), so the hero's "最終スキャン" figure
    reads ~0s immediately after a fragment fetch -- server.py passes the
    actual scan timestamp explicitly in practice.
    """
    if generated_at is None:
        generated_at = datetime.now(UTC)
    now = datetime.now(UTC)
    sections = _build_sections(
        sessions=sessions,
        findings=findings,
        generated_at=generated_at,
        now=now,
        breakdown=breakdown,
        scan_stalled_after_seconds=scan_stalled_after_seconds,
        scan_error=scan_error,
    )
    return (
        f"{sections.hero_html}\n{_tabs_html()}\n"
        f"{sections.liveness_html}\n{sections.compliance_html}\n{sections.breakdown_html}"
    )


_LIVE_JS = """
(function () {
  var POLL_INTERVAL_MS = window.__ALV_POLL_INTERVAL_MS__ || 10000;
  var lastUpdatedAt = null;
  var paused = false;
  var container = document.getElementById('alv-live-container');
  var statusEl = document.getElementById('alv-live-status');
  var indicatorEl = document.getElementById('alv-live-indicator');
  var pauseBtn = document.getElementById('alv-pause-btn');

  function rewireInteractiveBits() {
    // Fragment swap replaces the DOM wholesale, so _JS's click handlers
    // (tabs / filters / toggles, all defined above and
    // shared with the static dashboard) must be re-run after every
    // fetch -- the previous nodes (and any inline listeners attached to
    // them at parse time) are gone once innerHTML is reassigned. _JS's
    // own IIFE already re-queries the DOM and re-attaches listeners each
    // time it runs, so simply re-invoking it here is sufficient; no
    // separate re-wiring logic is duplicated.
    runDashboardJs();
  }

  // The 10s fragment swap must not reset what the user is looking at
  // (selected tab / toggles / filter / pagination / scroll position) --
  // capture the interactive state before the swap and write it back
  // onto the fresh DOM afterwards, so runDashboardJs()'s initial
  // apply*Visibility() passes run against the restored state.
  function captureUiState() {
    var s = { scrollY: window.scrollY };
    var selTab = document.querySelector('.tab-btn[aria-selected="true"]');
    if (selTab) { s.tab = selTab.getAttribute('data-tab-target'); }
    var st = document.getElementById('toggle-show-stale');
    if (st) { s.stale = st.getAttribute('aria-pressed'); }
    var sp = document.getElementById('toggle-show-past');
    if (sp) { s.past = sp.getAttribute('aria-pressed'); }
    var jf = document.querySelector('#compliance-filters button[aria-pressed="true"]');
    if (jf) { s.judge = jf.getAttribute('data-judgement-filter'); }
    var rf = document.getElementById('rule-id-filter');
    if (rf) { s.rule = rf.value; }
    var lb = document.getElementById('liveness-body');
    if (lb) { s.livLimit = lb.getAttribute('data-page-limit'); }
    var cb = document.getElementById('compliance-body');
    if (cb) { s.compLimit = cb.getAttribute('data-page-limit'); }
    return s;
  }

  function restoreUiState(s) {
    if (!s) { return; }
    if (s.tab) {
      document.querySelectorAll('.tab-btn').forEach(function (b) {
        b.setAttribute('aria-selected', b.getAttribute('data-tab-target') === s.tab ? 'true' : 'false');
      });
      document.querySelectorAll('.tab-panel').forEach(function (p) {
        p.hidden = p.id !== s.tab;
      });
    }
    var st = document.getElementById('toggle-show-stale');
    if (st && s.stale === 'true') {
      st.setAttribute('aria-pressed', 'true');
      st.textContent = '終了（推定）を隠す';
    }
    var sp = document.getElementById('toggle-show-past');
    if (sp && s.past === 'true') { sp.setAttribute('aria-pressed', 'true'); }
    if (s.judge) {
      document.querySelectorAll('#compliance-filters button').forEach(function (b) {
        b.setAttribute('aria-pressed', b.getAttribute('data-judgement-filter') === s.judge ? 'true' : 'false');
      });
    }
    if (s.rule) {
      var rf = document.getElementById('rule-id-filter');
      // Options are re-rendered from the fresh findings each swap; only
      // restore a selection that still exists (else stay on 'all').
      if (rf && Array.prototype.some.call(rf.options, function (o) { return o.value === s.rule; })) {
        rf.value = s.rule;
      }
    }
    var lb = document.getElementById('liveness-body');
    if (lb && s.livLimit) { lb.setAttribute('data-page-limit', s.livLimit); }
    var cb = document.getElementById('compliance-body');
    if (cb && s.compLimit) { cb.setAttribute('data-page-limit', s.compLimit); }
    window.scrollTo(0, s.scrollY || 0);
  }

  function setIndicator(state) {
    // state: 'updating' | 'ok' | 'error' | 'paused'
    indicatorEl.className = 'live-indicator live-indicator-' + state;
  }

  function refresh() {
    if (paused) { return; }
    setIndicator('updating');
    fetch('/fragment.html', { cache: 'no-store' })
      .then(function (res) {
        if (!res.ok) { throw new Error('HTTP ' + res.status); }
        return res.text();
      })
      .then(function (htmlText) {
        if (paused) { return; }
        var ui = captureUiState();
        container.innerHTML = htmlText;
        restoreUiState(ui);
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
    statusEl.textContent = (paused ? '一時停止中 / ' : '') + '最終更新: ' + seconds + '秒前';
  }

  if (pauseBtn) {
    pauseBtn.addEventListener('click', function () {
      paused = !paused;
      pauseBtn.textContent = paused ? '再開' : '一時停止';
      setIndicator(paused ? 'paused' : 'ok');
      if (!paused) { refresh(); }
    });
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
.live-indicator-paused { background: var(--muted); }
.pause-btn {
  margin-left: auto;
  font-size: 0.75rem;
  padding: 0.3rem 0.9rem;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--surface);
  color: var(--muted);
  cursor: pointer;
}
.pause-btn:hover { border-color: var(--muted); color: var(--text); }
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

    _JS (tabs/pagination/filters click handlers) is wrapped in a named
    runDashboardJs() function here (rather than the static dashboard's
    bare self-invoking IIFE) specifically so _LIVE_JS's
    rewireInteractiveBits() can re-invoke it after every fragment swap
    without re-declaring/re-fetching anything. _MESSAGE_EXPAND_JS is
    deliberately NOT part of runDashboardJs() -- it registers a single
    delegated `document` click listener that survives fragment swaps on
    its own (see its own docstring), so it is emitted once here, outside
    the re-invoked function, rather than being re-registered (and
    stacking up duplicate listeners) on every 10s poll.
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
  <button id="alv-pause-btn" class="pause-btn" type="button">一時停止</button>
</header>
<main>
  <div id="alv-live-container">
    <p class="lead">読み込み中...</p>
  </div>
</main>
<footer class="site">ローカルサーバーからライブ配信中です。外部通信は行いません（localhost バインドのみ）。</footer>
<script>window.__ALV_POLL_INTERVAL_MS__ = {poll_ms};</script>
<script>{_MESSAGE_EXPAND_JS}</script>
<script>{_TABLE_UX_JS}</script>
<script>
function runDashboardJs() {{
{_JS}
}}
</script>
<script>{_LIVE_JS}</script>
</body>
</html>
"""
