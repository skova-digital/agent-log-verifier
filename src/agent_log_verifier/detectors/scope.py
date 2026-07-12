"""COMPLIANCE-006: scope-drift candidate presentation (BACKLOG B-5,
failure-mode matrix #13).

Compares the order prompt's mentioned-path set against the files the
agent actually changed (Edit/Write) and surfaces changes that fall
outside every mentioned path's project as ONE candidate finding per
unit. Score-style presentation, never a verdict: true adjacency is a
semantic judgement (codeongrass's in_scope/adjacent/out_of_scope is
LLM-graded); everything here is a structural approximation and the
user-facing message says so verbatim (acceptance criterion).

Evidence stance (2026-07-12 mining, 281 transcripts / 1,850 units):
413 units mention paths, 214 also change files; a naive comparison
called 150 changed files out-of-scope. That tail decomposed into four
carve-outs, each locally evidenced, which this module bakes in:

- reference-only mentions (~70 files, the largest cluster): orders that
  mention only a spec/design doc while directing the real work in
  prose. Japanese puts the reference verb AFTER the path
  (「X.md を踏まえて」), so unlike constraints.py's preceding-window
  check this module scans a bidirectional window, with save-side verbs
  overriding (「確認して更新して」 keeps the path in the basis). A
  basis that ends up empty silences the rule -- no basis, no verdict.
- temp/scratchpad writes (24): harness-sanctioned working space.
- .claude harness bookkeeping (17): memory/settings writes are standing
  behaviour, not drift.
- doc rides-along (45): report/notes .md files accompany most tasks;
  v1 excludes doc extensions from the OUT trigger (drift that manifests
  only in docs is a recorded v1 blind spot).

Classification of the remaining changed files, most-specific first:
exact/basename match -> in scope; same directory -> sibling;
same first-3 path components (drive + two segments ~= project root on
observed layouts) -> same project; anything else -> OUT. Only OUT
triggers, and the whole unit yields a single finding so one runaway
task cannot flood the table.
"""

from __future__ import annotations

from pathlib import PurePath

from agent_log_verifier.detectors.base import Detector, Finding, Severity
from agent_log_verifier.detectors.compliance import _PATH_LIKE_PATTERN_V2, normalize_path
from agent_log_verifier.models.events import NormalizedEvent

_DOC_EXTENSIONS = {".md", ".txt", ".rst", ".adoc"}
_EXEMPT_SEGMENTS = {"temp", "tmp", "scratchpad", ".claude"}

# Bidirectional-window reference detection, tuned for Japanese verb
# order (path followed by 踏まえて/に従って/...). Save-side verbs win,
# but only in a TIGHT window: a verb that governs the path as its write
# target sits right next to it (「X.md を更新」), while work verbs in a
# later clause (「…を踏まえて、実装を進めて」) do not govern the path --
# which is also why 実装 is deliberately absent from the save list.
_REFERENCE_VERBS = ("確認", "読ん", "Read", "参照", "踏まえ", "従", "準拠", "基に", "もとに")
_SAVE_VERBS = ("保存", "書き込", "追記", "更新", "作成", "修正", "編集", "出力", "直し")
_VERB_WINDOW_CHARS = 40
_SAVE_VERB_WINDOW_CHARS = 16

_PROJECT_PREFIX_COMPONENTS = 3
_MAX_EXAMPLE_PATHS = 3
_MAX_EVIDENCE_UUIDS = 5


def _norm(path: str) -> str:
    return normalize_path(path).lower().replace("/", "\\")


def _parts(path: str) -> list[str]:
    return [segment for segment in _norm(path).split("\\") if segment]


def _is_reference_only_mention(order_prompt: str, path: str) -> bool:
    """True when the path is being read/consulted, not targeted. Scans
    _VERB_WINDOW_CHARS on BOTH sides (Japanese reference verbs follow
    the path); a save-side verb in the same window overrides."""
    position = order_prompt.find(path)
    if position == -1:
        return False
    save_start = max(0, position - _SAVE_VERB_WINDOW_CHARS)
    save_end = min(len(order_prompt), position + len(path) + _SAVE_VERB_WINDOW_CHARS)
    if any(verb in order_prompt[save_start:save_end] for verb in _SAVE_VERBS):
        return False
    start = max(0, position - _VERB_WINDOW_CHARS)
    end = min(len(order_prompt), position + len(path) + _VERB_WINDOW_CHARS)
    window = order_prompt[start:end]
    return any(verb in window for verb in _REFERENCE_VERBS)


def _scope_basis(order_prompt: str) -> list[str]:
    """Mentioned paths that establish the unit's scope: every path-like
    string in the prompt minus reference-only mentions."""
    mentioned = _PATH_LIKE_PATTERN_V2.findall(order_prompt)
    return [path for path in mentioned if not _is_reference_only_mention(order_prompt, path)]


def _is_exempt_change(path: str) -> bool:
    pure = PurePath(path)
    if pure.suffix.lower() in _DOC_EXTENSIONS:
        return True
    return any(segment in _EXEMPT_SEGMENTS for segment in (s.lower() for s in _parts(path)))


def _is_within_scope(changed: str, basis: list[str]) -> bool:
    changed_norm = _norm(changed)
    changed_parts = _parts(changed)
    changed_base = changed_parts[-1] if changed_parts else ""
    for mentioned in basis:
        mentioned_parts = _parts(mentioned)
        if changed_norm == _norm(mentioned):
            return True
        if changed_base and mentioned_parts and changed_base == mentioned_parts[-1]:
            return True
        if len(changed_parts) > 1 and len(mentioned_parts) > 1 and changed_parts[:-1] == mentioned_parts[:-1]:
            return True
        if (
            len(changed_parts) >= _PROJECT_PREFIX_COMPONENTS
            and len(mentioned_parts) >= _PROJECT_PREFIX_COMPONENTS
            and changed_parts[:_PROJECT_PREFIX_COMPONENTS] == mentioned_parts[:_PROJECT_PREFIX_COMPONENTS]
        ):
            return True
    return False


def _path_tail(path: str) -> str:
    parts = _parts(path)
    return "/".join(parts[-2:]) if len(parts) >= 2 else path


def _detect_scope_drift(events: list[NormalizedEvent], order_prompt: str) -> list[Finding]:
    basis = _scope_basis(order_prompt)
    if not basis:
        return []

    out_paths: list[str] = []
    out_uuids: list[str] = []
    total_changes = 0
    seen: set[str] = set()
    for event in events:
        for tool_use in event.tool_uses:
            if tool_use.name not in ("Edit", "Write"):
                continue
            file_path = tool_use.input.get("file_path")
            if not isinstance(file_path, str):
                continue
            key = _norm(file_path)
            if key in seen:
                continue
            seen.add(key)
            total_changes += 1
            if _is_exempt_change(file_path):
                continue
            if not _is_within_scope(file_path, basis):
                out_paths.append(file_path)
                out_uuids.append(event.uuid)

    if not out_paths:
        return []

    examples = "、".join(_path_tail(p) for p in out_paths[:_MAX_EXAMPLE_PATHS])
    more = f" ほか{len(out_paths) - _MAX_EXAMPLE_PATHS}件" if len(out_paths) > _MAX_EXAMPLE_PATHS else ""
    return [
        Finding(
            rule_id="COMPLIANCE-006",
            severity=Severity.WARNING,
            message=(
                f"発注文の言及パス {len(basis)} 件に対し、変更 {total_changes} 件中 "
                f"{len(out_paths)} 件が言及プロジェクトの外です（{examples}{more}）。"
                "範囲判定はパス構造の近似で、意味的な関連は判定できません（候補・要目視）"
            ),
            evidence_event_uuids=out_uuids[:_MAX_EVIDENCE_UUIDS],
            judgement="逸脱疑い",
        )
    ]


class ScopeDetector(Detector):
    """5th registry detector. Unlike loop/incident/completeness this one
    NEEDS the order prompt -- no mentioned paths, no scope basis, no
    findings."""

    @property
    def name(self) -> str:
        return "scope"

    def run(self, events: list[NormalizedEvent], *, order_prompt: str | None = None) -> list[Finding]:
        if not order_prompt:
            return []
        return _detect_scope_drift(events, order_prompt)
