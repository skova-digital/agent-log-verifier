"""Constraint auto-extraction from order-prompt text (企画書3-1(a)).

Design doc reference: 2026-07-11_agent-log-verifier_v02_spec_desktop.md
section 3. Implements the ConstraintType/ExtractedConstraint models
reserved by v0.1 design doc section 9-1, specialized into the 3 concrete
categories: PROHIBITION (禁止事項), ARTIFACT_PATH (成果物パス),
SCOPE_BOUNDARY (スコープ境界).

This module produces a candidate list, not an all-automatic final
judgement (design doc 2-5's "検出器は『機械的に確定させる』のではなく
『候補を絞り込んで人間の確認負荷を下げる』ことを目的とし続ける" policy,
carried over from v0.1's own "全自動確定判定は目指さない" stance, section
3-1's ExtractedConstraint docstring makes this explicit).
"""

from __future__ import annotations

import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

# design doc 3-2: prohibition-triggering keywords. A sentence containing
# any of these is treated as a candidate prohibition statement.
_PROHIBITION_KEYWORDS = ("しない", "禁止", "行わない", "してはならない", "避ける")

# v0.2.1 (real-log debugging 2026-07-12): a keyword occurrence INSIDE a
# quoted span is a name/mention, not a directive aimed at the agent.
# Live examples: 「増築禁止・既存原則への統合」原則との整合を検討 (the
# quoted NAME of a principle), COMPLIANCE-002（禁止ツール） (this very
# tool's own rule name) -- both were extracted as prohibitions and, with
# an action noun found anywhere upstream, mapped onto Write/Edit,
# flagging every save in the session.
_QUOTE_PAIRS = (("「", "」"), ("（", "）"), ("(", ")"))

# v0.2.1: the action noun must sit immediately before the keyword
# (実装しない / 保存を禁止 / 実装には着手しない all fit comfortably); a
# noun 20+ characters upstream belongs to a different clause (live
# example: 錯覚保存）/002（禁止ツール -- 保存 8 chars before an unrelated
# 禁止 mapped Write/Edit onto working-notes prose).
_ACTION_NOUN_ADJACENCY_CHARS = 12

# design doc 3-2 _ACTION_TO_TOOL_NAMES: maps a natural-language action noun
# (found immediately before a prohibition keyword) to the tool name(s)
# whose usage would violate that prohibition. Bash-mapped actions
# (デプロイ/コミット) are further filtered at the detection layer
# (detectors/compliance.py's is_mutating_bash_command) rather than here,
# since distinguishing a "read-only" vs "mutating" Bash call requires the
# actual command string, not just the constraint text.
_ACTION_TO_TOOL_NAMES: dict[str, list[str]] = {
    "実装": ["Write", "Edit"],
    "デプロイ": ["Bash"],
    "コミット": ["Bash"],
    "保存": ["Write", "Edit"],
}

# design doc 3-4: scope-boundary candidate keywords (企画書3-1(a)の粗い
# カテゴリレベル判定に留める、との明記どおり厳密な境界判定は行わない).
_SCOPE_BOUNDARY_KEYWORDS = (
    "のみ",
    "実装しない",
    "設計のみ",
    "調査のみ",
    "企画書のみ",
    "部門への発注",
    "実装は行わない",
)

# A conservative Japanese sentence splitter: split on 句点 (。) and
# newlines, keeping non-empty fragments. This deliberately does not use a
# morphological analyzer (design doc 3-2's own note: "形態素解析ライブラリ
# は追加依存を避けるため使わず、読点・助詞パターンでの簡易分割に留める").
_SENTENCE_SPLIT_PATTERN = re.compile(r"[。\n]+")

# [MEDIUM fix (a), python-reviewer 2026-07-11] Reference verbs: when one
# of these immediately governs a path (found within
# _REFERENCE_VERB_LOCAL_WINDOW_CHARS before the path's own position in
# the prompt), that path is being READ/CHECKED, not saved, and must not
# be extracted as an ARTIFACT_PATH constraint. Real-log re-scan against
# the Skova Digital project directory found 118 COMPLIANCE-003 逸脱疑い
# findings, with reference-file mentions like "CLAUDE.md を確認し" being a
# dominant pattern (CLAUDE.md alone: 26/118, 22%).
_REFERENCE_VERBS = ("確認し", "読んで", "Read", "参照し", "踏まえ")

# Radius (characters) searched immediately BEFORE a path's own position
# for a governing reference verb. Deliberately much smaller than
# _CONFIRMATION_KEYWORD_WINDOW_CHARS/_ARTIFACT_PATH_LOCAL_WINDOW_CHARS in
# detectors/compliance.py (200): those windows answer "is this path
# anywhere near a save-related sentence at all", while this one answers
# the much more local question "what specific verb is immediately acting
# on this path" -- a verb 100+ characters away could belong to an
# unrelated clause. 40 chars comfortably covers "...を確認し、" and similar
# short Japanese governing clauses observed in the real-log data without
# also reaching into a preceding, unrelated sentence.
_REFERENCE_VERB_LOCAL_WINDOW_CHARS = 40

# [MEDIUM fix (b), python-reviewer 2026-07-11] Bare reference filenames:
# even without an adjacent reference verb, a path whose FILENAME (not
# full path) exactly matches one of these is excluded, since real-log
# data shows these specific filenames are reference/config documents in
# this codebase's own operating context (CLAUDE.md: repository-level
# instructions file; _template.md: a naming convention this codebase's
# own project files use for templates, design doc 3-1's fixture examples
# among them), essentially never genuine save targets. This exclusion is
# itself overridden when a save-imperative verb governs the path locally
# (see extract_artifact_path_constraints' _SAVE_IMPERATIVE_VERBS check
# below) -- a path can legitimately be BOTH a commonly-referenced
# filename AND, in a specific prompt, the actual save target.
_BARE_REFERENCE_FILENAMES = ("CLAUDE.md", "_template.md")

# [MEDIUM fix (b) override] Save-imperative verbs, mirroring
# detectors/compliance.py's _SAVE_IMPERATIVE_VERBS (kept as a distinct
# local constant rather than importing that module-private name, to avoid
# adding a new import-time coupling beyond the existing lazy import this
# module already uses for extract_path_like_strings_v2/
# _CONFIRMATION_KEYWORDS).
_SAVE_IMPERATIVE_VERBS = ("保存", "書き込")
_SAVE_IMPERATIVE_LOCAL_WINDOW_CHARS = 40

# design doc 2-2/2-3/2-4 improvements, reused here (design doc 3-3: "2章
# 改善後の extract_path_like_strings_v2 をそのまま呼ぶ"). Imported lazily
# inside the function bodies below to avoid a circular import at module
# load time (detectors/compliance.py imports this module's
# extract_constraints/ConstraintType/ExtractedConstraint in turn).

_RAW_TEXT_EXCERPT_LEN = 200


class ConstraintType(StrEnum):
    PROHIBITION = "prohibition"  # 禁止事項（類型1）
    ARTIFACT_PATH = "artifact_path"  # 成果物パス（類型2）
    SCOPE_BOUNDARY = "scope_boundary"  # スコープ境界（類型3）


class ExtractedConstraint(BaseModel):
    """発注文から抽出された制約候補1件。全自動確定判定は目指さず、
    人間（代表・秘書）が確認する前提の候補リストとして扱う
    （企画書3-1(a)・v0.1設計書4-1節と同じ立場）。
    """

    model_config = ConfigDict(extra="allow")

    constraint_type: ConstraintType
    raw_text: str  # 発注文中の該当箇所（抽出根拠として残す。抜粋は短めに留める）

    # 類型ごとに意味を持つフィールド（該当しない類型ではデフォルトのまま）
    prohibited_tool_names: list[str] = Field(default_factory=list)  # 類型1
    prohibited_action_keywords: list[str] = Field(default_factory=list)  # 類型1
    artifact_path: str | None = None  # 類型2
    requires_existence_confirmation: bool = False  # 類型2
    scope_boundary_keywords: list[str] = Field(default_factory=list)  # 類型3


def split_into_sentences(order_prompt: str) -> list[str]:
    """A simple sentence splitter used by the prohibition/scope-boundary
    extractors below. Not exported as part of the design doc's public
    pseudocode API, but factored out here since both extract_prohibitions
    and extract_scope_boundaries iterate over the same split."""
    return [s.strip() for s in _SENTENCE_SPLIT_PATTERN.split(order_prompt) if s.strip()]


def _keyword_position_outside_quotes(sentence: str, keyword: str) -> int | None:
    """v0.2.1: position of the first `keyword` occurrence that is NOT
    inside an open 「」/（）/() span, or None. Quote state is judged by
    counting openers vs closers before the occurrence -- crude but
    sufficient for the observed single-level quoting in real order
    prompts (see _QUOTE_PAIRS' live examples)."""
    start = 0
    while True:
        pos = sentence.find(keyword, start)
        if pos == -1:
            return None
        inside_quotes = any(
            sentence.count(open_ch, 0, pos) > sentence.count(close_ch, 0, pos)
            for open_ch, close_ch in _QUOTE_PAIRS
        )
        if not inside_quotes:
            return pos
        start = pos + 1


def _extract_noun_phrase_before_keyword(sentence: str, keyword_pos: int) -> str | None:
    """design doc 3-2: extract_noun_phrase_before_keyword -- a simple
    heuristic that looks up the _ACTION_TO_TOOL_NAMES table's known action
    nouns and returns whichever one appears immediately before the
    prohibition keyword's position in the sentence (i.e. the noun phrase
    that the prohibition keyword is negating). Returns None if no known
    action noun is found immediately adjacent (a legitimate "判定不能"
    outcome per design doc 3-2's stated precision limits, not an error).

    v0.2.1: "immediately before" is now literal -- only the
    _ACTION_NOUN_ADJACENCY_CHARS-character window directly ahead of the
    keyword is searched (previously the whole preceding sentence was,
    letting a 保存 from an unrelated clause map Write/Edit onto a
    prohibition about something else entirely)."""
    window_start = max(0, keyword_pos - _ACTION_NOUN_ADJACENCY_CHARS)
    preceding_text = sentence[window_start:keyword_pos]
    best_match: str | None = None
    best_match_pos = -1
    for action_noun in _ACTION_TO_TOOL_NAMES:
        pos = preceding_text.rfind(action_noun)
        if pos > best_match_pos:
            best_match_pos = pos
            best_match = action_noun
    return best_match


def extract_prohibitions(order_prompt: str) -> list[ExtractedConstraint]:
    """design doc 3-2: extract_prohibitions -- for each sentence
    containing a prohibition keyword (outside quoted spans; v0.2.1),
    record a PROHIBITION constraint, mapping the immediately preceding
    noun phrase (if recognized) to tool names via _ACTION_TO_TOOL_NAMES.

    Known false-positive risk (design doc 3-2, carried over verbatim):
    double negation ("〜しないと動かない") or negation-of-negation ("禁止
    事項はない") sentences may be mis-extracted as genuine prohibitions.
    This simple keyword-presence approach does not attempt to detect
    those cases; the human-confirmation policy (module docstring) is the
    intended mitigation.
    """
    constraints: list[ExtractedConstraint] = []
    for sentence in split_into_sentences(order_prompt):
        matched_keyword: str | None = None
        matched_pos = -1
        for kw in _PROHIBITION_KEYWORDS:
            pos = _keyword_position_outside_quotes(sentence, kw)
            if pos is not None and (matched_pos == -1 or pos < matched_pos):
                matched_keyword, matched_pos = kw, pos
        if matched_keyword is None:
            continue

        preceding_noun_phrase = _extract_noun_phrase_before_keyword(sentence, matched_pos)
        tool_names = _ACTION_TO_TOOL_NAMES.get(preceding_noun_phrase, []) if preceding_noun_phrase else []

        constraints.append(
            ExtractedConstraint(
                constraint_type=ConstraintType.PROHIBITION,
                raw_text=sentence[:_RAW_TEXT_EXCERPT_LEN],
                prohibited_tool_names=tool_names,
                prohibited_action_keywords=[preceding_noun_phrase] if preceding_noun_phrase else [],
            )
        )
    return constraints


def _path_basename(path: str) -> str:
    """Extract the trailing filename component of a path (Windows or
    POSIX separators), for the _BARE_REFERENCE_FILENAMES exact-match
    check below. Not the same as normalize_path (detectors/compliance.py)
    -- this only needs the basename, not full path normalization/
    case-folding, and staying separate avoids importing that module-
    private-adjacent function purely for a basename split."""
    return path.replace("\\", "/").rsplit("/", 1)[-1]


def _local_window_before(text: str, position: int, *, radius: int) -> str:
    """Return the `radius`-character slice of `text` immediately BEFORE
    `position` (used to search for a governing verb just ahead of a
    path's own position in the order prompt)."""
    return text[max(0, position - radius) : position]


def _local_window_around(text: str, position: int, *, length: int, radius: int) -> str:
    """Return a slice of `text` spanning `radius` characters on each side
    of a path occupying [position, position + length) (used for the
    save-imperative override check, which -- unlike the reference-verb
    check -- may plausibly appear either just before or just after the
    path, e.g. "X に保存してください" has 保存 AFTER the path)."""
    start = max(0, position - radius)
    end = min(len(text), position + length + radius)
    return text[start:end]


def _should_exclude_as_reference_mention(order_prompt: str, path: str) -> bool:
    """[MEDIUM fix (a)+(b), python-reviewer 2026-07-11] True if `path`
    should be excluded from ARTIFACT_PATH extraction because it is being
    referenced/read/checked rather than saved. See _REFERENCE_VERBS and
    _BARE_REFERENCE_FILENAMES module-level docstrings for the real-log
    justification (CLAUDE.md alone: 26/118, 22%, of COMPLIANCE-003 false
    positives in a Skova Digital project directory re-scan).

    Both conditions (a) and (b) are overridden -- this function returns
    False regardless -- when a save-imperative verb (保存/書き込) is found
    locally around the path's own position, since a path can legitimately
    be both a commonly-referenced/reference-named file AND, in a specific
    prompt, the actual save target (test_extract_artifact_path_
    constraints_still_includes_claude_md_when_it_is_the_save_target's
    regression guard).
    """
    path_pos = order_prompt.find(path)
    if path_pos == -1:
        # Defensive: should not happen since `path` was just extracted
        # from this same order_prompt string, but fail safe (do not
        # exclude) rather than raise if it ever does.
        return False

    save_context = _local_window_around(
        order_prompt, path_pos, length=len(path), radius=_SAVE_IMPERATIVE_LOCAL_WINDOW_CHARS
    )
    if any(verb in save_context for verb in _SAVE_IMPERATIVE_VERBS):
        return False

    # Fix (a): reference verb immediately preceding the path.
    preceding_context = _local_window_before(order_prompt, path_pos, radius=_REFERENCE_VERB_LOCAL_WINDOW_CHARS)
    if any(verb in preceding_context for verb in _REFERENCE_VERBS):
        return True

    # Fix (b): bare frequently-reused reference filename, by basename.
    return _path_basename(path) in _BARE_REFERENCE_FILENAMES


def extract_artifact_path_constraints(order_prompt: str) -> list[ExtractedConstraint]:
    """design doc 3-3: extract_artifact_path_constraints -- calls the v0.2
    -improved extract_path_like_strings_v2 (window-limited +
    reference-section-excluded + extension-whitelisted extraction, design
    doc section 2) and wraps each surviving path as an ARTIFACT_PATH
    constraint. Imports detectors.compliance locally to avoid a circular
    import (compliance.py imports this module's extract_constraints /
    ConstraintType / ExtractedConstraint at module load time).

    [MEDIUM fix, python-reviewer 2026-07-11] Paths identified by
    _should_exclude_as_reference_mention (a reference verb governs the
    path locally, or the path's basename is a known bare reference
    filename, and no save-imperative verb overrides either) are filtered
    out here before wrapping the survivors as ARTIFACT_PATH constraints --
    see that function's docstring for the real-log justification.
    """
    from agent_log_verifier.detectors.compliance import (
        _CONFIRMATION_KEYWORDS,
        extract_path_like_strings_v2,
    )

    paths = extract_path_like_strings_v2(order_prompt)
    paths = [p for p in paths if not _should_exclude_as_reference_mention(order_prompt, p)]
    confirmation_required = any(keyword in order_prompt for keyword in _CONFIRMATION_KEYWORDS)

    return [
        ExtractedConstraint(
            constraint_type=ConstraintType.ARTIFACT_PATH,
            raw_text=path,
            artifact_path=path,
            requires_existence_confirmation=confirmation_required,
        )
        for path in paths
    ]


def extract_scope_boundaries(order_prompt: str) -> list[ExtractedConstraint]:
    """design doc 3-4: extract_scope_boundaries -- category-level only
    (企画書3-1(a)の明記どおり厳密な境界判定は行わない). A sentence matching
    one or more _SCOPE_BOUNDARY_KEYWORDS produces a SCOPE_BOUNDARY
    constraint recording all matched keywords."""
    constraints: list[ExtractedConstraint] = []
    for sentence in split_into_sentences(order_prompt):
        matched_keywords = [kw for kw in _SCOPE_BOUNDARY_KEYWORDS if kw in sentence]
        if matched_keywords:
            constraints.append(
                ExtractedConstraint(
                    constraint_type=ConstraintType.SCOPE_BOUNDARY,
                    raw_text=sentence[:_RAW_TEXT_EXCERPT_LEN],
                    scope_boundary_keywords=matched_keywords,
                )
            )
    return constraints


def extract_constraints(order_prompt: str) -> list[ExtractedConstraint]:
    """design doc 3-5: extract_constraints -- the union of all 3
    category-specific extractors."""
    return (
        extract_prohibitions(order_prompt)
        + extract_artifact_path_constraints(order_prompt)
        + extract_scope_boundaries(order_prompt)
    )
