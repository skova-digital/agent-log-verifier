"""Tests for agent_log_verifier.report.breakdown (BACKLOG B-3).

Classifier keys are seeded from the 281-transcript mining pass documented
in the backlog entry. This test file locks the classifier to the shapes
that were actually observed, not to lore.
"""

from __future__ import annotations

from agent_log_verifier.report.breakdown import (
    BreakdownCategory,
    classify_error_text,
    tally_error_breakdown,
)
from agent_log_verifier.parser.claude_code import parse_line


def _parse(raws: list[dict]) -> list:
    events = []
    for i, raw in enumerate(raws, start=1):
        event, warning = parse_line(raw, line_number=i)
        assert warning is None
        events.append(event)
    return events


def _tool_use(uuid: str, tool_id: str, name: str, tool_input: dict | None = None) -> dict:
    return {
        "type": "assistant",
        "uuid": uuid,
        "timestamp": "2026-01-01T00:00:00Z",
        "sessionId": "s-breakdown",
        "message": {
            "model": "claude-sonnet",
            "content": [{"type": "tool_use", "id": tool_id, "name": name, "input": tool_input or {}}],
        },
    }


def _tool_result(uuid: str, tool_id: str, content: str, is_error: bool = True) -> dict:
    return {
        "type": "user",
        "uuid": uuid,
        "timestamp": "2026-01-01T00:00:05Z",
        "sessionId": "s-breakdown",
        "message": {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": tool_id, "content": content, "is_error": is_error}
            ],
        },
    }


# ---------------------------------------------------------------------------
# classify_error_text: each category must catch its observed real shape.
# ---------------------------------------------------------------------------


def test_classify_pre_read_edit():
    text = "<tool_use_error>File has not been read yet. Read it first before writing to it.</tool_use_error>"
    assert classify_error_text(text) == BreakdownCategory.PRE_READ_EDIT


def test_classify_path_not_found():
    text = "File does not exist. Note: your current working directory is F:\\dev\\skova-digital"
    assert classify_error_text(text) == BreakdownCategory.PATH_NOT_FOUND


def test_classify_infra_guard_hook_bash():
    text = "PreToolUse:Bash hook error: [bash F:/dev/skova-digital/.claude/hooks/infra-guard.sh]: policy violation"
    assert classify_error_text(text) == BreakdownCategory.INFRA_GUARD_HOOK


def test_classify_infra_guard_hook_edit_or_write():
    """Same infra-guard family, different PreToolUse:* entrypoint."""
    text = "PreToolUse:Edit hook error: [bash F:/dev/skova-digital/.claude/hooks/infra-guard.sh]"
    assert classify_error_text(text) == BreakdownCategory.INFRA_GUARD_HOOK


def test_classify_stale_edit_context():
    text = "<tool_use_error>File has been modified since read, either by the user or by a linter"
    assert classify_error_text(text) == BreakdownCategory.STALE_EDIT_CONTEXT


def test_classify_user_rejected_tool_use():
    text = "The user doesn't want to proceed with this tool use. The tool use was rejected"
    assert classify_error_text(text) == BreakdownCategory.USER_REJECTED


def test_classify_user_rejected_parallel_cancelled():
    text = "<tool_use_error>Cancelled: parallel tool call Bash(cd F:/dev/design-vault-repo)"
    assert classify_error_text(text) == BreakdownCategory.USER_REJECTED


def test_classify_shell_syntax():
    text = "Exit code 2\n/usr/bin/bash: eval: line 1: unexpected EOF while looking for matching quote"
    assert classify_error_text(text) == BreakdownCategory.SHELL_SYNTAX


def test_classify_auto_mode_denied():
    text = "Permission for this action was denied by the Claude Code auto mode classifier. Reason: [Git Rewrite]"
    assert classify_error_text(text) == BreakdownCategory.AUTO_MODE_DENIED


def test_classify_invalid_arguments_input_validation():
    text = "<tool_use_error>InputValidationError: Read was called with input that could not be parsed"
    assert classify_error_text(text) == BreakdownCategory.INVALID_ARGUMENTS


def test_classify_invalid_arguments_mcp():
    text = "MCP error -32602: Input validation error: Invalid arguments for tool javascript_tool"
    assert classify_error_text(text) == BreakdownCategory.INVALID_ARGUMENTS


def test_classify_old_string_mismatch():
    text = "<tool_use_error>String to replace not found in file.\nString: # Desktop"
    assert classify_error_text(text) == BreakdownCategory.OLD_STRING_MISMATCH


def test_classify_unknown_falls_to_other():
    text = "some unrelated new failure mode we have not seen before"
    assert classify_error_text(text) == BreakdownCategory.OTHER


# ---------------------------------------------------------------------------
# tally_error_breakdown: the aggregate view for the dashboard tab.
# ---------------------------------------------------------------------------


def test_tally_returns_zero_for_no_errors():
    events = _parse([
        _tool_use("u1", "t1", "Bash", {"command": "echo ok"}),
        _tool_result("u2", "t1", "ok", is_error=False),
    ])
    result = tally_error_breakdown(events)

    assert result.total_errors == 0
    assert all(count == 0 for count in result.counts_by_category.values())


def test_tally_counts_by_category_and_by_tool():
    """One error of each of three families, plus one success. Success
    must not enter the tally; each category should be exactly 1."""
    events = _parse([
        _tool_use("u1", "t1", "Edit", {"file_path": "/x/y.md"}),
        _tool_result("u2", "t1",
                     "<tool_use_error>File has not been read yet. Read it first before writing to it.</tool_use_error>"),
        _tool_use("u3", "t2", "Read", {"file_path": "/nope/no.md"}),
        _tool_result("u4", "t2", "File does not exist. Note: your current working directory is F:\\dev\\x"),
        _tool_use("u5", "t3", "Bash", {"command": "rm -rf /"}),
        _tool_result("u6", "t3",
                     "PreToolUse:Bash hook error: [bash F:/dev/skova-digital/.claude/hooks/infra-guard.sh]: policy"),
        _tool_use("u7", "t4", "Bash", {"command": "echo ok"}),
        _tool_result("u8", "t4", "ok", is_error=False),
    ])
    result = tally_error_breakdown(events)

    assert result.total_errors == 3
    assert result.counts_by_category[BreakdownCategory.PRE_READ_EDIT] == 1
    assert result.counts_by_category[BreakdownCategory.PATH_NOT_FOUND] == 1
    assert result.counts_by_category[BreakdownCategory.INFRA_GUARD_HOOK] == 1

    assert result.counts_by_tool.get("Edit", 0) == 1
    assert result.counts_by_tool.get("Read", 0) == 1
    assert result.counts_by_tool.get("Bash", 0) == 1


def test_tally_categories_cover_all_backlog_seed_shapes():
    """Every category the classifier defines must be reachable -- if a
    key exists in BreakdownCategory but the classifier can never assign
    it, that is dead surface area."""
    reached = set()
    samples = {
        BreakdownCategory.PRE_READ_EDIT: "<tool_use_error>File has not been read yet",
        BreakdownCategory.PATH_NOT_FOUND: "File does not exist. Note: your current working directory",
        BreakdownCategory.INFRA_GUARD_HOOK: "PreToolUse:Bash hook error: [bash /x/infra-guard.sh]",
        BreakdownCategory.STALE_EDIT_CONTEXT: "<tool_use_error>File has been modified since read",
        BreakdownCategory.USER_REJECTED: "The user doesn't want to proceed with this tool use",
        BreakdownCategory.SHELL_SYNTAX: "Exit code 2\n/usr/bin/bash: eval: line 1: unexpected EOF",
        BreakdownCategory.AUTO_MODE_DENIED: "Permission for this action was denied by the Claude Code auto mode",
        BreakdownCategory.INVALID_ARGUMENTS: "<tool_use_error>InputValidationError: Read was called with",
        BreakdownCategory.OLD_STRING_MISMATCH: "<tool_use_error>String to replace not found in file.",
        BreakdownCategory.OTHER: "totally unknown failure mode text",
    }
    for cat, text in samples.items():
        assert classify_error_text(text) == cat
        reached.add(cat)

    assert reached == set(BreakdownCategory), "every category must be reachable via classify_error_text"
