"""Integration test for the CLI's scan command / JSON output wiring.

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 6-2, item 5 (test_cli_integration.py, recommended but treated as
required here for end-to-end wiring confidence).
"""

from __future__ import annotations

import json
from pathlib import Path

from agent_log_verifier.cli import main

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "synthetic_logs"


def test_scan_command_outputs_json_format(tmp_path, capsys):
    """`alv scan <fixture> --format json` must print valid JSON containing
    the expected top-level keys and at least one compliance Finding for
    the illusory_save fixture (which should trigger a '逸脱疑い' Finding)."""
    fixture_path = FIXTURES_DIR / "illusory_save.jsonl"

    exit_code = main(["scan", str(fixture_path), "--format", "json"])

    assert exit_code == 0

    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    assert payload["scan_target"] == str(fixture_path)
    assert "sessions" in payload
    assert "findings" in payload
    assert "compliance" in payload["findings"]
    assert len(payload["findings"]["compliance"]) == 1
    assert payload["findings"]["compliance"][0]["judgement"] == "逸脱疑い"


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
    assert "agent-log-verifier v0.1" in captured.out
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
