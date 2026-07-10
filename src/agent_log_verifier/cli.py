"""CLI entrypoint: scan / watch / report subcommands.

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 5 (CLI spec) and section 3-2 (registration/execution flow):

  cli.py
    -> parser.parse_jsonl(path) -> list[NormalizedEvent]
    -> registry.run_all(events, order_prompt=extracted_prompt)
    -> report.render(findings_dict, format=cli_output|json|markdown)

argparse is used per design doc 7-1 ("標準ライブラリの argparse で
scan/watch/report のサブコマンドを賄えるため、追加依存を避けたい場合は
argparse を優先してよい") -- chosen here to avoid an extra dependency.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from agent_log_verifier.detectors.base import DetectorRegistry
from agent_log_verifier.detectors.compliance import ComplianceDetector
from agent_log_verifier.detectors.liveness import (
    STALE_THRESHOLD_MINUTES_DEFAULT,
    STOPPED_THRESHOLD_MINUTES_DEFAULT,
    LivenessDetector,
)
from agent_log_verifier.models.events import NormalizedEvent
from agent_log_verifier.parser.claude_code import extract_order_prompt, parse_jsonl
from agent_log_verifier.report.cli_output import render_cli
from agent_log_verifier.report.json_output import render_json
from agent_log_verifier.report.markdown_output import render_markdown

_DEFAULT_POLL_INTERVAL_SECONDS = 10


def _discover_transcripts(target: Path) -> tuple[list[Path], list[Path]]:
    """Given a Claude Code project directory (or a single .jsonl file),
    return (main_session_paths, subagent_paths).

    This directory-walking scheme is not specified at the pseudocode
    level by the design doc (5-1/5-2 describe the CLI surface, not the
    filesystem discovery algorithm); implemented per the real project
    layout confirmed in design doc section 1 and section 10 (top-level
    session JSONL files, with a `subagents/` subdirectory per session
    containing `agent-*.jsonl` and `agent-*.meta.json`, including nested
    `subagents/workflows/wf_<id>/agent-*.meta.json` for workflow-subagent
    patterns).
    """
    if target.is_file():
        return [target], []

    main_sessions: list[Path] = []
    subagent_sessions: list[Path] = []

    for jsonl_path in sorted(target.glob("**/*.jsonl")):
        if "subagents" in jsonl_path.parts:
            subagent_sessions.append(jsonl_path)
        else:
            main_sessions.append(jsonl_path)

    return main_sessions, subagent_sessions


def _scan_transcript(
    path: Path,
    *,
    registry: DetectorRegistry,
) -> tuple[list[NormalizedEvent], dict[str, list]]:
    events, warnings = parse_jsonl(path)
    if warnings:
        # Design doc 2-1: a ParseWarning must not halt processing; here we
        # simply continue with whatever events did parse successfully.
        pass
    order_prompt = extract_order_prompt(events)
    findings = registry.run_all(events, order_prompt=order_prompt)
    return events, findings


def _merge_findings(target: dict[str, list], source: dict[str, list]) -> None:
    for detector_name, detector_findings in source.items():
        target.setdefault(detector_name, [])
        target[detector_name].extend(detector_findings)


def _build_registry(*, stale_minutes: float, stopped_minutes: float, detector_filter: Optional[list[str]]) -> DetectorRegistry:
    registry = DetectorRegistry()
    all_detectors = {
        "compliance": ComplianceDetector(),
        "liveness": LivenessDetector(
            stale_threshold_minutes=stale_minutes,
            stopped_threshold_minutes=stopped_minutes,
        ),
    }
    names_to_register = detector_filter if detector_filter else list(all_detectors.keys())
    for name in names_to_register:
        if name in all_detectors:
            registry.register(all_detectors[name])
    return registry


def run_scan(
    target: Path,
    *,
    stale_minutes: float = STALE_THRESHOLD_MINUTES_DEFAULT,
    stopped_minutes: float = STOPPED_THRESHOLD_MINUTES_DEFAULT,
    detector_filter: Optional[list[str]] = None,
    include_subagents: bool = True,
) -> tuple[dict[str, int], dict[str, list]]:
    """Design doc 5-1: scan a project directory or single .jsonl file.
    Returns (sessions_summary, findings_by_detector).
    """
    registry = _build_registry(
        stale_minutes=stale_minutes,
        stopped_minutes=stopped_minutes,
        detector_filter=detector_filter,
    )

    main_sessions, subagent_sessions = _discover_transcripts(target)
    if not include_subagents:
        subagent_sessions = []

    all_findings: dict[str, list] = {}

    for path in main_sessions:
        _, findings = _scan_transcript(path, registry=registry)
        _merge_findings(all_findings, findings)

    for path in subagent_sessions:
        _, findings = _scan_transcript(path, registry=registry)
        _merge_findings(all_findings, findings)

    sessions = {"main": len(main_sessions), "subagents": len(subagent_sessions)}
    return sessions, all_findings


def _render(
    *,
    fmt: str,
    scan_target: str,
    sessions: dict[str, int],
    findings: dict[str, list],
) -> str:
    if fmt == "json":
        return render_json(scan_target=scan_target, sessions=sessions, findings=findings)
    if fmt == "markdown":
        return render_markdown(scan_target=scan_target, sessions=sessions, findings=findings)
    return render_cli(scan_target=scan_target, sessions=sessions, findings=findings)


def _write_output(rendered: str, output_path: Optional[str]) -> None:
    if output_path:
        Path(output_path).write_text(rendered, encoding="utf-8")
    else:
        print(rendered)


def _cmd_scan(args: argparse.Namespace) -> int:
    target = Path(args.path)
    detector_filter = args.detector.split(",") if args.detector else None

    sessions, findings = run_scan(
        target,
        stale_minutes=args.stale_minutes,
        stopped_minutes=args.stopped_minutes,
        detector_filter=detector_filter,
        include_subagents=args.include_subagents,
    )
    rendered = _render(fmt=args.format, scan_target=str(target), sessions=sessions, findings=findings)
    _write_output(rendered, args.output)
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    # Design doc 5-1: report is scan's alias, output-to-file oriented.
    return _cmd_scan(args)


def _cmd_watch(args: argparse.Namespace) -> int:
    """Design doc 5-1: watch polls scan on an interval and re-renders on
    each tick. A simple sleep-based polling loop (no inotify/watchdog),
    per design doc 4-3/5-1 ("標準ライブラリ中心" / "time.sleepベースの
    ポーリングに留める").
    """
    target = Path(args.path)
    try:
        while True:
            sessions, findings = run_scan(
                target,
                stale_minutes=args.stale_minutes,
                stopped_minutes=args.stopped_minutes,
                detector_filter=["liveness"],
                include_subagents=True,
            )
            rendered = _render(fmt="cli", scan_target=str(target), sessions=sessions, findings=findings)
            print(f"\n--- {datetime.now(timezone.utc).isoformat()} ---")
            print(rendered)
            time.sleep(args.poll_interval)
    except KeyboardInterrupt:
        return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="alv", description="agent-log-verifier: post-hoc, read-only transcript verification")
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_common_scan_options(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("path", help="Claude Code project directory or a single .jsonl file")
        sp.add_argument("--format", choices=["cli", "json", "markdown"], default="cli")
        sp.add_argument("--output", default=None, help="Output file path (default: stdout)")
        sp.add_argument("--detector", default=None, help="Comma-separated detector names (default: all)")
        sp.add_argument("--stale-minutes", type=float, default=STALE_THRESHOLD_MINUTES_DEFAULT)
        sp.add_argument("--stopped-minutes", type=float, default=STOPPED_THRESHOLD_MINUTES_DEFAULT)
        # Review-fix note (python-reviewer [small], 2026-07-11): the
        # previous `action="store_true", default=True` meant
        # --include-subagents was a permanent no-op and there was no way
        # to set it to False at all. BooleanOptionalAction provides both
        # --include-subagents (explicit true, matching the design doc 5-2
        # option table's flag name) and --no-include-subagents.
        sp.add_argument("--include-subagents", action=argparse.BooleanOptionalAction, default=True)

    scan_parser = subparsers.add_parser("scan", help="Analyze a project directory or JSONL file once")
    add_common_scan_options(scan_parser)
    scan_parser.set_defaults(func=_cmd_scan)

    report_parser = subparsers.add_parser("report", help="Alias for scan, output-to-file oriented")
    add_common_scan_options(report_parser)
    report_parser.set_defaults(func=_cmd_report)

    watch_parser = subparsers.add_parser("watch", help="Continuously poll and display liveness status")
    watch_parser.add_argument("path", help="Claude Code project directory")
    watch_parser.add_argument("--stale-minutes", type=float, default=STALE_THRESHOLD_MINUTES_DEFAULT)
    watch_parser.add_argument("--stopped-minutes", type=float, default=STOPPED_THRESHOLD_MINUTES_DEFAULT)
    watch_parser.add_argument("--poll-interval", type=float, default=_DEFAULT_POLL_INTERVAL_SECONDS)
    watch_parser.set_defaults(func=_cmd_watch)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
