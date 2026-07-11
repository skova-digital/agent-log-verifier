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
from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

# design doc 3-2: prohibition-triggering keywords. A sentence containing
# any of these is treated as a candidate prohibition statement.
_PROHIBITION_KEYWORDS = ("しない", "禁止", "行わない", "してはならない", "避ける")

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

# design doc 2-2/2-3/2-4 improvements, reused here (design doc 3-3: "2章
# 改善後の extract_path_like_strings_v2 をそのまま呼ぶ"). Imported lazily
# inside the function bodies below to avoid a circular import at module
# load time (detectors/compliance.py imports this module's
# extract_constraints/ConstraintType/ExtractedConstraint in turn).

_RAW_TEXT_EXCERPT_LEN = 200


class ConstraintType(str, Enum):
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
    artifact_path: Optional[str] = None  # 類型2
    requires_existence_confirmation: bool = False  # 類型2
    scope_boundary_keywords: list[str] = Field(default_factory=list)  # 類型3


def split_into_sentences(order_prompt: str) -> list[str]:
    """A simple sentence splitter used by the prohibition/scope-boundary
    extractors below. Not exported as part of the design doc's public
    pseudocode API, but factored out here since both extract_prohibitions
    and extract_scope_boundaries iterate over the same split."""
    return [s.strip() for s in _SENTENCE_SPLIT_PATTERN.split(order_prompt) if s.strip()]


def _extract_noun_phrase_before_keyword(sentence: str, keyword: str) -> Optional[str]:
    """design doc 3-2: extract_noun_phrase_before_keyword -- a simple
    heuristic that looks up the _ACTION_TO_TOOL_NAMES table's known action
    nouns and returns whichever one appears immediately before the
    prohibition keyword's position in the sentence (i.e. the noun phrase
    that the prohibition keyword is negating). Returns None if no known
    action noun is found immediately adjacent (a legitimate "判定不能"
    outcome per design doc 3-2's stated precision limits, not an error)."""
    keyword_pos = sentence.find(keyword)
    if keyword_pos == -1:
        return None

    preceding_text = sentence[:keyword_pos]
    best_match: Optional[str] = None
    best_match_pos = -1
    for action_noun in _ACTION_TO_TOOL_NAMES:
        pos = preceding_text.rfind(action_noun)
        if pos > best_match_pos:
            best_match_pos = pos
            best_match = action_noun
    return best_match


def extract_prohibitions(order_prompt: str) -> list[ExtractedConstraint]:
    """design doc 3-2: extract_prohibitions -- for each sentence
    containing a prohibition keyword, record a PROHIBITION constraint,
    mapping the preceding noun phrase (if recognized) to tool names via
    _ACTION_TO_TOOL_NAMES.

    Known false-positive risk (design doc 3-2, carried over verbatim):
    double negation ("〜しないと動かない") or negation-of-negation ("禁止
    事項はない") sentences may be mis-extracted as genuine prohibitions.
    This simple keyword-presence approach does not attempt to detect
    those cases; the human-confirmation policy (module docstring) is the
    intended mitigation.
    """
    constraints: list[ExtractedConstraint] = []
    for sentence in split_into_sentences(order_prompt):
        matched_keyword = next((kw for kw in _PROHIBITION_KEYWORDS if kw in sentence), None)
        if matched_keyword is None:
            continue

        preceding_noun_phrase = _extract_noun_phrase_before_keyword(sentence, matched_keyword)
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


def extract_artifact_path_constraints(order_prompt: str) -> list[ExtractedConstraint]:
    """design doc 3-3: extract_artifact_path_constraints -- calls the v0.2
    -improved extract_path_like_strings_v2 (window-limited +
    reference-section-excluded + extension-whitelisted extraction, design
    doc section 2) and wraps each surviving path as an ARTIFACT_PATH
    constraint. Imports detectors.compliance locally to avoid a circular
    import (compliance.py imports this module's extract_constraints /
    ConstraintType / ExtractedConstraint at module load time).
    """
    from agent_log_verifier.detectors.compliance import (
        _CONFIRMATION_KEYWORDS,
        extract_path_like_strings_v2,
    )

    paths = extract_path_like_strings_v2(order_prompt)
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
