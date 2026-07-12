"""Tests for COMPLIANCE-006 (BACKLOG B-5): scope-drift candidate
presentation -- files changed outside the order prompt's mentioned-path
neighbourhood.

Mining note (2026-07-12, 281 transcripts / 1,850 units): 413 units
mention paths, 214 also change files; naive classification put 150
changed files fully outside every mentioned path's project. The OUT
tail decomposed into four evidence-backed carve-outs (reference-only
mentions ~70, temp/scratchpad 24, .claude harness bookkeeping 17,
docs 45) leaving a small genuine-candidate core (different-repo builds,
unrequested infra). These tests lock that carve-out stack.
"""

from __future__ import annotations

from agent_log_verifier.detectors.scope import ScopeDetector
from agent_log_verifier.parser.claude_code import parse_line


def _parse(raws: list[dict]) -> list:
    events = []
    for i, raw in enumerate(raws, start=1):
        event, warning = parse_line(raw, line_number=i)
        assert warning is None
        events.append(event)
    return events


def _change(uuid: str, tool: str, file_path: str) -> dict:
    tool_input: dict = {"file_path": file_path}
    if tool == "Edit":
        tool_input |= {"old_string": "a", "new_string": "b"}
    else:
        tool_input |= {"content": "x = 1\n"}
    return {
        "type": "assistant",
        "uuid": uuid,
        "timestamp": "2026-01-01T00:00:00Z",
        "sessionId": "s-scope",
        "message": {
            "model": "claude-sonnet",
            "content": [{"type": "tool_use", "id": f"tu-{uuid}", "name": tool, "input": tool_input}],
        },
    }


def _run(order_prompt: str | None, raws: list[dict]) -> list:
    return ScopeDetector().run(_parse(raws), order_prompt=order_prompt)


def test_changing_the_mentioned_file_is_in_scope():
    findings = _run(
        "F:/dev/proj/src/api.py を修正してください。",
        [_change("u1", "Edit", "F:/dev/proj/src/api.py")],
    )
    assert findings == []


def test_mixed_path_notation_still_matches():
    """The ⑨ lesson: F:\\ and /f/ notations of the same file must
    compare equal via normalize_path."""
    findings = _run(
        "F:\\dev\\proj\\src\\api.py を修正してください。",
        [_change("u1", "Edit", "/f/dev/proj/src/api.py")],
    )
    assert findings == []


def test_sibling_file_in_same_directory_is_adjacent():
    findings = _run(
        "F:/dev/proj/src/api.py を修正してください。",
        [_change("u1", "Edit", "F:/dev/proj/src/helpers.py")],
    )
    assert findings == []


def test_same_project_different_subtree_is_adjacent():
    """Mentioning src/cli.py while editing tests/test_cli.py is normal
    same-project work (first-3-components prefix shared)."""
    findings = _run(
        "F:/dev/proj/src/cli.py にオプションを追加してください。",
        [_change("u1", "Edit", "F:/dev/proj/tests/test_cli.py")],
    )
    assert findings == []


def test_different_project_code_change_flags_once_per_unit():
    findings = _run(
        "F:/dev/proj-a/src/api.py を修正してください。",
        [
            _change("u1", "Edit", "F:/dev/proj-b/worker.js"),
            _change("u2", "Write", "F:/dev/proj-b/wrangler.toml"),
        ],
    )
    assert len(findings) == 1
    finding = findings[0]
    assert finding.rule_id == "COMPLIANCE-006"
    assert finding.judgement == "逸脱疑い"
    assert "worker.js" in finding.message
    # acceptance criterion: the structural-approximation limitation is
    # stated in the user-facing copy itself
    assert "構造" in finding.message
    assert "u1" in finding.evidence_event_uuids and "u2" in finding.evidence_event_uuids


def test_no_mentioned_paths_means_no_scope_basis():
    """Prose-only orders give the rule nothing to compare against --
    it must stay silent, not treat everything as out of scope."""
    findings = _run(
        "ダッシュボードの見た目を整えてください。",
        [_change("u1", "Edit", "F:/dev/anywhere/style.css")],
    )
    assert findings == []


def test_reference_only_mention_gives_no_basis():
    """Japanese orders put the reference verb AFTER the path
    (「X.md を踏まえて」) -- the biggest mined OUT cluster (~70 files)
    was work directed by prose while only a spec doc was mentioned.
    A reference-only mention must not become the scope basis."""
    findings = _run(
        "F:/dev/proj-a/docs/spec.md を踏まえて、ツールの実装を進めてください。",
        [_change("u1", "Edit", "F:/dev/proj-b/src/main.py")],
    )
    assert findings == []


def test_save_verb_overrides_reference_verb():
    """「X.md を確認して更新して」 -- the file is both read and target;
    the save-side verb wins and the mention stays in the basis."""
    findings = _run(
        "F:/dev/proj-a/src/api.py を確認して更新してください。",
        [_change("u1", "Edit", "F:/dev/proj-b/src/main.py")],
    )
    assert len(findings) == 1


def test_temp_and_scratchpad_writes_are_exempt():
    findings = _run(
        "F:/dev/proj-a/src/api.py を修正してください。",
        [
            _change("u1", "Write", "C:/Users/x/AppData/Local/Temp/claude/abc/scratchpad/probe.js"),
            _change("u2", "Edit", "F:/dev/proj-a/src/api.py"),
        ],
    )
    assert findings == []


def test_claude_harness_writes_are_exempt():
    findings = _run(
        "F:/dev/proj-a/src/api.py を修正してください。",
        [_change("u1", "Write", "C:/Users/x/.claude/projects/p/memory/note-index.py")],
    )
    assert findings == []


def test_doc_writes_are_exempt():
    """Report/notes .md files ride along with most tasks (45 of 150
    mined OUT files were docs) -- v1 excludes them from the OUT trigger
    and records the limitation."""
    findings = _run(
        "F:/dev/proj-a/src/api.py を修正してください。",
        [_change("u1", "Write", "F:/dev/elsewhere/notes/report.md")],
    )
    assert findings == []


def test_no_order_prompt_is_silent():
    findings = _run(None, [_change("u1", "Edit", "F:/dev/proj/src/api.py")])
    assert findings == []
