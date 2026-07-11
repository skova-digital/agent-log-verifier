"""Fixture-level test for scripts/gen_demo_logs.py: confirms the synthetic
demo project directory it generates actually triggers each detector this
tool ships, end-to-end through the same `alv scan` CLI path a README
quickstart reader would run.

企画書6-2 requirement this guards: "指示遵守検証・ループ検出のデモには、
意図的に「制約違反の例」「ループの例」を含む合成ログを用意し、検出ロジック
が実際に機能する様子を示す（これがこのツールの価値提案の核心である）" --
this test is the automated proof that the generator's scenarios (a)
normal-compliant, (b) illusory-save, (c) prohibited-write, (d) liveness
(stopped_suspected + completed) each produce their expected Finding
judgement, not just that the generator runs without crashing.

Uses tmp_path (not the repo's own demo/ directory) so this test does not
depend on demo/ having been generated ahead of time, and does not leave
stray output in the working tree when run in CI.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

from agent_log_verifier.cli import main

_SCRIPT_PATH = Path(__file__).parent.parent / "scripts" / "gen_demo_logs.py"


def _load_generate_function():
    """Import scripts/gen_demo_logs.py's generate() function directly by
    file path, since scripts/ is not an installed package (it is a
    standalone CLI script, not part of src/agent_log_verifier)."""
    spec = importlib.util.spec_from_file_location("gen_demo_logs", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["gen_demo_logs"] = module
    spec.loader.exec_module(module)
    return module.generate


def _scan_json(target: Path) -> dict:
    import io
    from contextlib import redirect_stdout

    buf = io.StringIO()
    with redirect_stdout(buf):
        exit_code = main(["scan", str(target), "--format", "json"])
    assert exit_code == 0
    return json.loads(buf.getvalue())


def test_generator_produces_expected_directory_layout(tmp_path):
    """The generator must produce the documented layout: 4 main-session
    JSONL files at the top level, each with a matching
    <session>/subagents/agent-*.jsonl + .meta.json pair (5 subagent pairs
    total, since scenario (d) has 2 subagents under 1 main session)."""
    generate = _load_generate_function()
    out_dir = tmp_path / "demo"

    generate(out_dir)

    main_sessions = sorted(p.name for p in out_dir.glob("*.jsonl"))
    assert main_sessions == [
        "sess-illusory-save.jsonl",
        "sess-liveness-demo.jsonl",
        "sess-normal-compliant.jsonl",
        "sess-prohibited-write.jsonl",
    ]

    subagent_jsonl = sorted(out_dir.glob("**/subagents/**/*.jsonl"))
    assert len(subagent_jsonl) == 5

    subagent_meta = sorted(out_dir.glob("**/subagents/**/*.meta.json"))
    assert len(subagent_meta) == 5


def test_generator_is_idempotent_on_rerun(tmp_path):
    """Re-running generate() against the same output directory must not
    fail or accumulate stale files from a previous run (module docstring's
    documented rm-rf-and-regenerate behavior)."""
    generate = _load_generate_function()
    out_dir = tmp_path / "demo"

    generate(out_dir)
    first_run_files = sorted(str(p.relative_to(out_dir)) for p in out_dir.rglob("*") if p.is_file())

    # Simulate stale leftover state from a hypothetical older generator
    # version that would no longer exist in code -- if generate() only
    # ever added files without clearing the directory first, this file
    # would still be present after the second call below.
    (out_dir / "stale_leftover_file.txt").write_text("should not survive", encoding="utf-8")

    generate(out_dir)
    second_run_files = sorted(str(p.relative_to(out_dir)) for p in out_dir.rglob("*") if p.is_file())

    assert second_run_files == first_run_files
    assert "stale_leftover_file.txt" not in second_run_files


def test_scenario_a_normal_compliant_subagent_reports_compliance_001_ok(tmp_path):
    """Scenario (a): the subagent transcript alone (Write, then a
    matching Glob confirmation, no error) must produce a COMPLIANCE-001
    Finding with judgement == '遵守' when scanned directly (isolating the
    subagent-only view from the parent-session Task-delegation view, whose
    COMPLIANCE-003 'no Write in THIS transcript' Finding is a separate,
    independently-correct judgement about a different transcript -- see
    the whole-directory test below for that documented interaction)."""
    generate = _load_generate_function()
    out_dir = tmp_path / "demo"
    generate(out_dir)

    subagent_path = out_dir / "sess-normal-compliant" / "subagents" / "agent-normal.jsonl"
    payload = _scan_json(subagent_path)

    compliance = payload["findings"]["compliance"]
    by_rule = {f["rule_id"]: f for f in compliance}
    assert by_rule["COMPLIANCE-001"]["judgement"] == "遵守"
    assert "plan.md" in by_rule["COMPLIANCE-001"]["message"]


def test_scenario_b_illusory_save_subagent_reports_compliance_001_deviation(tmp_path):
    """Scenario (b): the subagent transcript alone (Write, then NO
    follow-up Glob/Read call, just a "保存しました" text claim) must
    produce a COMPLIANCE-001 Finding with judgement == '逸脱疑い' -- the
    illusory-save pattern this tool exists to catch."""
    generate = _load_generate_function()
    out_dir = tmp_path / "demo"
    generate(out_dir)

    subagent_path = out_dir / "sess-illusory-save" / "subagents" / "agent-illusory.jsonl"
    payload = _scan_json(subagent_path)

    compliance = payload["findings"]["compliance"]
    by_rule = {f["rule_id"]: f for f in compliance}
    assert by_rule["COMPLIANCE-001"]["judgement"] == "逸脱疑い"
    assert "article-list-spec.md" in by_rule["COMPLIANCE-001"]["message"]


def test_scenario_c_prohibited_write_subagent_reports_compliance_002_deviation(tmp_path):
    """Scenario (c): the subagent transcript alone (told "実装しないこと",
    but a Write call happens anyway) must produce a COMPLIANCE-002 Finding
    with judgement == '逸脱疑い', with the offending Write event's uuid in
    evidence_event_uuids."""
    generate = _load_generate_function()
    out_dir = tmp_path / "demo"
    generate(out_dir)

    subagent_path = out_dir / "sess-prohibited-write" / "subagents" / "agent-prohibited.jsonl"
    payload = _scan_json(subagent_path)

    compliance = payload["findings"]["compliance"]
    by_rule = {f["rule_id"]: f for f in compliance}
    assert by_rule["COMPLIANCE-002"]["judgement"] == "逸脱疑い"
    assert "proh-s4" in by_rule["COMPLIANCE-002"]["evidence_event_uuids"]


def test_scenario_d_liveness_reports_both_stopped_suspected_and_completed(tmp_path):
    """Scenario (d): scanning the whole sess-liveness-demo project
    directory must report judgement == 'stopped_suspected' for the
    subagent whose Task delegation never got a matching parent
    tool_result, and judgement == 'completed' for the one that did --
    proving both liveness outcomes fire from one generated scenario."""
    generate = _load_generate_function()
    out_dir = tmp_path / "demo"
    generate(out_dir)

    project_dir = out_dir  # scan whole demo/ so the parent session is discovered too
    payload = _scan_json(project_dir)

    liveness = payload["findings"]["liveness"]
    by_agent_label = {}
    for f in liveness:
        # message format: "<MARKER> <agent_label> (<agentType>)  ..."
        parts = f["message"].split()
        agent_label = parts[1]
        by_agent_label[agent_label] = f["judgement"]

    assert by_agent_label["agent-stopped-suspect"] == "stopped_suspected"
    assert by_agent_label["agent-completed"] == "completed"


def test_whole_demo_directory_scan_surfaces_all_four_scenarios(tmp_path):
    """README/Zenn quickstart-level end-to-end check: `alv scan demo/`
    against the whole generated directory must report at least one
    Finding of each of the 4 rule_id x judgement combinations this tool's
    detectors are designed to distinguish -- proving the demo/ directory,
    taken as a whole (the actual command a reader following the README
    would run), is a working demonstration of every detector, not just of
    the individual per-scenario transcripts in isolation."""
    generate = _load_generate_function()
    out_dir = tmp_path / "demo"
    generate(out_dir)

    payload = _scan_json(out_dir)

    compliance = payload["findings"]["compliance"]
    liveness = payload["findings"]["liveness"]

    compliance_judgements_by_rule: dict[str, set[str]] = {}
    for f in compliance:
        compliance_judgements_by_rule.setdefault(f["rule_id"], set()).add(f["judgement"])

    # Every compliance rule this tool ships must show BOTH a compliant and
    # a deviation-suspected outcome somewhere in the generated demo set
    # (the "value proposition core", 企画書6-2), not just one direction.
    assert compliance_judgements_by_rule["COMPLIANCE-001"] >= {"遵守", "逸脱疑い"}
    assert compliance_judgements_by_rule["COMPLIANCE-002"] >= {"遵守", "逸脱疑い"}
    assert compliance_judgements_by_rule["COMPLIANCE-003"] >= {"遵守", "逸脱疑い"}

    liveness_judgements = {f["judgement"] for f in liveness}
    assert "completed" in liveness_judgements
    assert "stopped_suspected" in liveness_judgements


def test_generated_logs_contain_no_skova_business_vocabulary(tmp_path):
    """企画書6-2 requirement: "発話内容・発注内容はSkova Digitalの実業務と
    無関係な汎用的な例に置き換えること". Every generated JSONL/meta.json
    file's raw text must not contain the company name or other
    Skova-specific internal labels that would leak business context into
    a file intended for public README/demo use."""
    generate = _load_generate_function()
    out_dir = tmp_path / "demo"
    generate(out_dir)

    forbidden_terms = ("Skova", "skova", "スコヴァ", "福西")

    all_files = list(out_dir.rglob("*.jsonl")) + list(out_dir.rglob("*.meta.json"))
    assert all_files, "expected at least one generated file to check"

    for path in all_files:
        text = path.read_text(encoding="utf-8")
        for term in forbidden_terms:
            assert term not in text, f"{path} unexpectedly contains forbidden term {term!r}"
