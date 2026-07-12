"""Error-result breakdown aggregation for the dashboard's 内訳 tab
(BACKLOG B-3).

Not a detector: this module surfaces WHAT tool_result errors actually
appeared, so the operator can see the shape of the wall the agents are
hitting. The classifier is not a suspicion generator.

The category set is seeded from a 281-transcript mining pass over this
machine's own logs (601 error results, 231 unique prefixes). Each key
below was picked because its shape was actually observed at least a
handful of times; anything the classifier does not know maps to OTHER
(the tail is honest, not hidden).

Design (aligned with docs/DEVELOPMENT.md):
- Structural, prefix-based classification -- no natural-language
  similarity.
- Every category must be reachable (guarded by a test) so dead surface
  area stays out.
- Unknown text falls to OTHER on purpose; unrecognised does not mean
  suppressed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import StrEnum

from agent_log_verifier.models.events import NormalizedEvent


class BreakdownCategory(StrEnum):
    """User-facing category labels for the 内訳 tab."""

    PRE_READ_EDIT = "Read前 Edit / Write"
    PATH_NOT_FOUND = "パス不在"
    INFRA_GUARD_HOOK = "infra-guard フック"
    STALE_EDIT_CONTEXT = "編集後 Read 未更新"
    USER_REJECTED = "ユーザー中止"
    SHELL_SYNTAX = "シェル構文"
    AUTO_MODE_DENIED = "auto mode 拒否"
    INVALID_ARGUMENTS = "引数不正"
    OLD_STRING_MISMATCH = "old_string 不一致"
    OTHER = "その他"


# (category, tuple of substrings that must ALL appear in the error text
#  for a match). Substring lists are ANDed within one row; the first
#  matching row wins (order matters).
#
# The list is deliberately ordered from most-specific / highest-signal
# to least-specific: infra-guard mentions "hook error" too but is
# strictly more specific than a bare hook error, so it must come first.
# Real-log frequencies drive the ordering choice as well -- higher
# volume in front so the common case exits early.
_CATEGORY_RULES: list[tuple[BreakdownCategory, tuple[str, ...]]] = [
    (BreakdownCategory.PRE_READ_EDIT, ("File has not been read yet",)),
    (BreakdownCategory.PATH_NOT_FOUND, ("File does not exist",)),
    (BreakdownCategory.INFRA_GUARD_HOOK, ("hook error", "infra-guard")),
    (BreakdownCategory.STALE_EDIT_CONTEXT, ("File has been modified since read",)),
    (BreakdownCategory.OLD_STRING_MISMATCH, ("String to replace not found in file",)),
    (BreakdownCategory.USER_REJECTED, ("doesn't want to proceed",)),
    (BreakdownCategory.USER_REJECTED, ("Cancelled: parallel tool call",)),
    (BreakdownCategory.SHELL_SYNTAX, ("Exit code 2", "/bin/bash: eval")),
    (BreakdownCategory.AUTO_MODE_DENIED, ("denied by the Claude Code auto mode",)),
    (BreakdownCategory.INVALID_ARGUMENTS, ("InputValidationError",)),
    (BreakdownCategory.INVALID_ARGUMENTS, ("Input validation error",)),
]


def classify_error_text(text: str) -> BreakdownCategory:
    """Structural prefix classification. Returns the first category whose
    marker substrings ALL appear in the text; falls back to OTHER."""
    if not isinstance(text, str) or not text:
        return BreakdownCategory.OTHER
    for category, markers in _CATEGORY_RULES:
        if all(marker in text for marker in markers):
            return category
    return BreakdownCategory.OTHER


def _stringify_result_content(content: object) -> str:
    if isinstance(content, str):
        return content
    return json.dumps(content, ensure_ascii=False, default=str)


@dataclass(frozen=True)
class ErrorBreakdown:
    """The aggregate view rendered by the 内訳 tab."""

    total_errors: int
    counts_by_category: dict[BreakdownCategory, int] = field(default_factory=dict)
    counts_by_tool: dict[str, int] = field(default_factory=dict)


def tally_error_breakdown(events: list[NormalizedEvent]) -> ErrorBreakdown:
    """Walk the transcript once, count only tool_results whose is_error
    is true, and bucket them (a) by BreakdownCategory (b) by the owning
    tool_use's tool name (Bash / Edit / Read / ...).

    Successful results are ignored: the 内訳 tab is about what failed,
    not about traffic volume. cli.py already exposes success counts
    elsewhere; duplicating them here would blur the signal.
    """
    tool_name_by_id: dict[str, str] = {}
    for event in events:
        for tool_use in event.tool_uses:
            tool_name_by_id[tool_use.id] = tool_use.name

    counts_by_category: dict[BreakdownCategory, int] = {cat: 0 for cat in BreakdownCategory}
    counts_by_tool: dict[str, int] = {}
    total = 0

    for event in events:
        for result in event.tool_results:
            if not result.is_error:
                continue
            total += 1
            category = classify_error_text(_stringify_result_content(result.content))
            counts_by_category[category] = counts_by_category.get(category, 0) + 1
            tool_name = tool_name_by_id.get(result.tool_use_id or "", "?")
            counts_by_tool[tool_name] = counts_by_tool.get(tool_name, 0) + 1

    return ErrorBreakdown(
        total_errors=total,
        counts_by_category=counts_by_category,
        counts_by_tool=counts_by_tool,
    )
