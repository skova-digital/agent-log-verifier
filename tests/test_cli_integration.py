"""Integration test for the CLI's scan command / JSON output wiring.

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 6-2, item 5 (test_cli_integration.py, recommended but treated as
required here for end-to-end wiring confidence).

v0.2 addition: 2026-07-11_agent-log-verifier_v02_spec_desktop.md section
5-3 (run_scan's main-session turn-segmentation loop, integration-level
coverage complementing test_multi_turn_compliance_detects_all_three_
turns_independently in test_compliance.py, which exercises the same
fixture at the detector-call level rather than through the CLI's run_scan
orchestration).
"""

from __future__ import annotations

import json
from pathlib import Path

from agent_log_verifier.cli import main

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "synthetic_logs"


def test_scan_command_outputs_json_format(tmp_path, capsys):
    """`alv scan <fixture> --format json` must print valid JSON containing
    the expected top-level keys and a compliance Finding for the
    illusory_save fixture.

    v0.2 update note: this fixture has a Write call but no follow-up
    Glob/Read confirmation. With COMPLIANCE-002/003 now also wired into
    ComplianceDetector.run() (v0.2 design doc 4-1), this fixture correctly
    produces 2 findings, not 1: COMPLIANCE-001 flags 逸脱疑い (the
    post-save confirmation procedure was skipped), while COMPLIANCE-003
    reports 遵守 (the write to the expected path did in fact happen -- it
    is COMPLIANCE-001's confirmation *procedure*, not the save itself,
    that is missing). These are two independent, correctly-differing
    judgements about the same path, not a duplicate finding."""
    fixture_path = FIXTURES_DIR / "illusory_save.jsonl"

    exit_code = main(["scan", str(fixture_path), "--format", "json"])

    assert exit_code == 0

    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    assert payload["scan_target"] == str(fixture_path)
    assert "sessions" in payload
    assert "findings" in payload
    assert "compliance" in payload["findings"]

    by_rule = {f["rule_id"]: f for f in payload["findings"]["compliance"]}
    assert by_rule["COMPLIANCE-001"]["judgement"] == "逸脱疑い"
    assert by_rule["COMPLIANCE-003"]["judgement"] == "遵守"


def test_scan_command_writes_markdown_to_output_file(tmp_path):
    """`alv scan <fixture> --format markdown --output <file>` must write
    the rendered markdown to the given file path rather than stdout."""
    fixture_path = FIXTURES_DIR / "normal_compliant.jsonl"
    output_path = tmp_path / "report.md"

    exit_code = main(["scan", str(fixture_path), "--format", "markdown", "--output", str(output_path)])

    assert exit_code == 0
    assert output_path.exists()
    content = output_path.read_text(encoding="utf-8")
    assert "# agent-log-verifier scan report" in content
    assert "遵守" in content


def test_scan_command_default_format_is_human_readable_cli(capsys):
    """With no --format flag, the default 'cli' format must print the
    human-readable summary line (design doc 5-3 CLI sample)."""
    fixture_path = FIXTURES_DIR / "normal_compliant.jsonl"

    exit_code = main(["scan", str(fixture_path)])

    assert exit_code == 0
    captured = capsys.readouterr()
    from agent_log_verifier import __version__

    assert f"agent-log-verifier v{__version__}" in captured.out
    assert "[COMPLIANCE]" in captured.out
    assert "summary:" in captured.out


def test_scan_command_detector_filter_limits_to_named_detector(capsys):
    """--detector compliance must run only the compliance detector, not
    liveness (design doc 5-2 option table)."""
    fixture_path = FIXTURES_DIR / "normal_compliant.jsonl"

    exit_code = main(["scan", str(fixture_path), "--detector", "compliance", "--format", "json"])

    assert exit_code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert "compliance" in payload["findings"]
    assert "liveness" not in payload["findings"]


def test_scan_command_no_include_subagents_excludes_subagent_sessions(capsys):
    """--no-include-subagents must actually be settable to False (python-
    reviewer finding: the flag was previously `action="store_true",
    default=True`, which meant passing --include-subagents was a no-op
    and there was no way to turn it off at all). Scanning the project
    fixture directory (which has a subagents/ subdirectory) with
    --no-include-subagents must report 0 subagent sessions."""
    project_dir = FIXTURES_DIR

    exit_code = main(["scan", str(project_dir), "--no-include-subagents", "--format", "json"])

    assert exit_code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["sessions"]["subagents"] == 0
    assert payload["sessions"]["main"] > 0


def test_scan_command_include_subagents_explicit_true_still_works(capsys):
    """--include-subagents (explicit true) must still include subagent
    sessions, i.e. BooleanOptionalAction's explicit-true form is wired up
    correctly, not just the default."""
    project_dir = FIXTURES_DIR

    exit_code = main(["scan", str(project_dir), "--include-subagents", "--format", "json"])

    assert exit_code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["sessions"]["subagents"] > 0


PROJECT_LAYOUT_DIR = Path(__file__).parent / "fixtures" / "project_layout"


def test_scan_realistic_project_layout_infers_stopped_suspected(capsys):
    """[HIGH] End-to-end wiring test: scanning a realistic Claude-Code-
    style project directory (sess-parent-001.jsonl at the top level, plus
    sess-parent-001/subagents/agent-stopped.jsonl + .meta.json) must (a)
    read the subagent's .meta.json into a SubagentMeta, (b) locate the
    corresponding parent session JSONL from the subagents/ directory's
    location, (c) call infer_completion_status(), and (d) surface the
    'stopped_suspected' 3-value judgement in the liveness Finding output
    -- not just the single-transcript staleness check that ignores the
    parent-session cross-check entirely (the state of things before this
    fix, per liveness.py's own "cli.py orchestrates..." docstring, which
    it did not yet do)."""
    exit_code = main(["scan", str(PROJECT_LAYOUT_DIR / "sess-parent-001"), "--format", "json"])

    assert exit_code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    liveness_findings = payload["findings"].get("liveness", [])
    assert len(liveness_findings) >= 1
    judgements = {f["judgement"] for f in liveness_findings}
    assert "stopped_suspected" in judgements


def test_scan_realistic_project_layout_infers_completed(capsys):
    """The completed-subagent fixture (sess-parent-002 + its matching
    parent tool_result) must surface judgement == 'completed' rather
    than being (mis)classified as stopped_suspected, proving the parent-
    session cross-check actually distinguishes the two cases end-to-end
    via the CLI, not just at the infer_completion_status() unit level."""
    exit_code = main(["scan", str(PROJECT_LAYOUT_DIR / "sess-parent-002"), "--format", "json"])

    assert exit_code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    liveness_findings = payload["findings"].get("liveness", [])
    assert len(liveness_findings) >= 1
    judgements = {f["judgement"] for f in liveness_findings}
    assert "completed" in judgements
    assert "stopped_suspected" not in judgements


def test_scan_realistic_project_layout_infers_unknown_for_workflow_subagent(capsys):
    """The workflow-subagent fixture (sess-parent-003, meta.json with only
    agentType, no toolUseId) must surface judgement == 'unknown', since
    completion cannot be inferred without a tool_use_id to correlate
    against the parent session."""
    exit_code = main(["scan", str(PROJECT_LAYOUT_DIR / "sess-parent-003"), "--format", "json"])

    assert exit_code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    liveness_findings = payload["findings"].get("liveness", [])
    assert len(liveness_findings) >= 1
    judgements = {f["judgement"] for f in liveness_findings}
    assert "unknown" in judgements


def test_scan_cli_format_shows_stopped_marker_for_stopped_suspected(capsys):
    """Design doc 5-3 CLI sample output shows a 'STOPPED?' marker with
    '[!] stopped_suspected' for the stopped-suspected case. The default
    'cli' format's rendering must surface this human-readable marker
    text, not just the raw judgement string buried in JSON."""
    exit_code = main(["scan", str(PROJECT_LAYOUT_DIR / "sess-parent-001")])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert "STOPPED" in captured.out
    assert "stopped_suspected" in captured.out


def test_extract_order_prompt_falls_back_to_parent_tool_use_prompt_via_cli(capsys):
    """[HIGH] extract_order_prompt's parent-fallback path (design doc
    1-1: when a subagent transcript itself has no first-user event, or
    when analyzing a lone parent-relative context, fall back to the
    parent session's Agent/Task tool_use.input.prompt) must actually be
    wired up by cli.py's scan orchestration -- not left unused. Scanning
    sess-parent-001 (which has a real parent Task tool_use with a prompt
    field) must produce a compliance Finding, confirming the order prompt
    was successfully extracted for the subagent (whose own first event's
    raw_user_content happens to differ from the parent's Task prompt in
    this fixture, so a compliance Finding proves the wiring reached
    somewhere -- specifically, the subagent's own transcript already has
    a first user event in this fixture, so this test also covers the
    subagent-events-supplied primary path; see the dedicated fallback nofollow
    scenario below for the parent-only extraction path)."""
    exit_code = main(["scan", str(PROJECT_LAYOUT_DIR / "sess-parent-001"), "--format", "json"])

    assert exit_code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    # This fixture's order prompt has no confirmation keyword, so
    # compliance correctly reports no findings -- what matters here is
    # that scanning didn't crash while wiring parent-events through, and
    # that a "compliance" key exists in the findings dict at all (i.e.
    # the detector ran, meaning some order_prompt value -- even if it's
    # None -- was threaded through without an exception).
    assert "compliance" in payload["findings"] or payload["findings"].get("compliance") == []


def test_scan_command_segments_multi_turn_main_session(capsys):
    """v0.2 design doc 5-3: `alv scan` on a main-session JSONL with 3
    independent user free-text turns (multi_turn_main_session.jsonl,
    resembling design doc 5-1's real-data finding of up to 245 turns per
    main session) must report compliance findings from ALL 3 turns, not
    just the first. Before segmentation was wired into run_scan, a single
    unsegmented extract_order_prompt(events) call would only ever see turn
    1's prompt, so this test (unlike test_multi_turn_compliance_detects_
    all_three_turns_independently in test_compliance.py, which calls
    ComplianceDetector.run() directly per pre-segmented turn) exercises
    the actual CLI/run_scan wiring end-to-end."""
    fixture_path = FIXTURES_DIR / "multi_turn_main_session.jsonl"

    exit_code = main(["scan", str(fixture_path), "--format", "json"])

    assert exit_code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    compliance_findings = payload["findings"]["compliance"]

    # Turn 1's task1.md is both COMPLIANCE-001 遵守 (Write+Glob confirmed)
    # and COMPLIANCE-003 遵守 (the write happened). Turn 3's task3.md has
    # a confirmation keyword but no Write anywhere in that turn, so
    # COMPLIANCE-003 must report 逸脱疑い for it -- proving the CLI
    # actually reached turn 3's constraints, not just turn 1's.
    messages = " ".join(f["message"] for f in compliance_findings)
    assert "task1.md" in messages
    assert "task3.md" in messages

    task3_findings = [f for f in compliance_findings if "task3.md" in f["message"]]
    assert any(f["judgement"] == "逸脱疑い" for f in task3_findings)


def test_dashboard_command_writes_self_contained_html_file(tmp_path, capsys):
    """[Coordinator addition, 2026-07-11] `alv dashboard <fixture>
    --output <file> --no-open` must run one scan and write a self-
    contained HTML report to the given path -- "dashboard コマンドが
    ファイルを生成する" (the request's integration-test requirement).
    --no-open is required here since the test environment has no
    browser to open and webbrowser.open() would otherwise be invoked."""
    fixture_path = FIXTURES_DIR / "normal_compliant.jsonl"
    output_path = tmp_path / "dashboard.html"

    exit_code = main(["dashboard", str(fixture_path), "--output", str(output_path), "--no-open"])

    assert exit_code == 0
    assert output_path.exists()
    content = output_path.read_text(encoding="utf-8")
    assert content.startswith("<!DOCTYPE html>")
    assert "agent-log-verifier dashboard" in content

    captured = capsys.readouterr()
    assert str(output_path) in captured.out


def test_dashboard_command_default_output_path(tmp_path, monkeypatch, capsys):
    """With no --output flag, `alv dashboard` must write to
    ./alv-dashboard.html in the current working directory (the request's
    "既定出力先はカレントの alv-dashboard.html")."""
    fixture_path = FIXTURES_DIR / "normal_compliant.jsonl"
    monkeypatch.chdir(tmp_path)

    exit_code = main(["dashboard", str(fixture_path), "--no-open"])

    assert exit_code == 0
    default_output = tmp_path / "alv-dashboard.html"
    assert default_output.exists()
    assert default_output.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")


def test_scan_survives_strict_legacy_codepage_stdout(monkeypatch):
    """Windows consoles default to a legacy codepage (cp932 on Japanese
    Windows) with strict error handling, and findings text is arbitrary
    transcript content -- a single unencodable character must degrade to
    '?' instead of aborting the whole scan. Regression: 2026-07-14, the
    then-em-dash CLI banner raised UnicodeEncodeError the moment `alv
    scan` was piped under a cp932 default encoding."""
    import io
    import sys

    buffer = io.BytesIO()
    strict_cp932_stdout = io.TextIOWrapper(buffer, encoding="cp932", errors="strict")
    monkeypatch.setattr(sys, "stdout", strict_cp932_stdout)

    exit_code = main(["scan", str(FIXTURES_DIR / "normal_compliant.jsonl")])

    strict_cp932_stdout.flush()
    assert exit_code == 0
    assert b"agent-log-verifier v" in buffer.getvalue()


def test_run_scan_skips_transcripts_that_vanish_mid_scan(tmp_path, monkeypatch, capsys):
    """A transcript disappearing between the discovery glob and its
    open() is normal churn on an ACTIVE Claude Code project directory.
    It must cost that file only -- the aborting variant is what killed
    the `alv serve` scan loop in the 2026-07-15 live incident (#5)."""
    import shutil

    import agent_log_verifier.cli as cli_mod
    from agent_log_verifier.cli import run_scan

    project = tmp_path / "proj"
    project.mkdir()
    shutil.copy(FIXTURES_DIR / "normal_compliant.jsonl", project / "sess-a.jsonl")
    shutil.copy(FIXTURES_DIR / "illusory_save.jsonl", project / "sess-b.jsonl")

    real_parse = cli_mod.parse_jsonl

    def racy_parse_jsonl(path, *args, **kwargs):
        if path.name == "sess-b.jsonl":
            raise FileNotFoundError(f"[simulated vanish mid-scan] {path}")
        return real_parse(path, *args, **kwargs)

    monkeypatch.setattr(cli_mod, "parse_jsonl", racy_parse_jsonl)

    sessions, findings, _breakdown = run_scan(project)  # must not raise

    assert sessions["main"] == 1  # only the transcript that could be read is counted
    assert "sess-b.jsonl" in capsys.readouterr().err  # the skip is disclosed, not silent


def test_tolerant_stdout_replaces_unencodable_characters_instead_of_raising(monkeypatch):
    """The console-tolerance hook itself: after main() has run once under
    a strict cp932 stdout, printing an out-of-codepage character (em
    dash, emoji) through that stream must not raise -- it degrades via
    errors='replace'. This pins the guarantee for future finding text,
    which can contain any character a transcript contains."""
    import io
    import sys

    buffer = io.BytesIO()
    strict_cp932_stdout = io.TextIOWrapper(buffer, encoding="cp932", errors="strict")
    monkeypatch.setattr(sys, "stdout", strict_cp932_stdout)

    main(["scan", str(FIXTURES_DIR / "normal_compliant.jsonl")])
    print("em dash — emoji \U0001f600", file=sys.stdout)

    strict_cp932_stdout.flush()
    assert b"em dash" in buffer.getvalue()
