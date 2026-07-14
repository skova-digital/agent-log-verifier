"""Tests for agent_log_verifier.server (`alv serve` live mode).

[Coordinator addition, 2026-07-11 live-mode request]: "serve のテストは
ハンドラ単体+スモーク1本で可". _ScanState is accessed directly here
(module-private, underscore-prefixed) as a same-package unit test of its
locking read/write contract, which is the piece serve_dashboard()'s
background scan thread and per-request handler threads both depend on for
correctness. The smoke test starts a real ThreadingHTTPServer on an
OS-assigned port (port=0, not the CLI's hardcoded default 8799, to avoid
port collisions across parallel test runs) and issues real HTTP requests
against all 3 endpoints -- this is the "実際にサーバーの動作を検証できる
最も確実な方法" for a stdlib http.server-based handler, whose request/
response cycle is otherwise awkward to unit-test without a real socket
(BaseHTTPRequestHandler reads from a socket-backed rfile/wfile).
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, UTC
from pathlib import Path

from agent_log_verifier.detectors.base import Finding, Severity
from agent_log_verifier.report.breakdown import ErrorBreakdown
from agent_log_verifier.server import ScanLoop, _make_handler, _ScanState
from http.server import ThreadingHTTPServer

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "synthetic_logs"


def test_scan_state_snapshot_reflects_latest_update():
    """_ScanState.update() followed by .snapshot() must return the just-
    written sessions/findings, and generated_at must be refreshed on
    every update() call (the live dashboard's "最終更新 N秒前" label
    depends on this timestamp actually advancing)."""
    state = _ScanState(scan_target="demo/")
    before_update = state.snapshot()[4]

    finding = Finding(rule_id="LIVENESS-001", severity=Severity.INFO, message="test", judgement="running")
    empty_breakdown = ErrorBreakdown(total_errors=0)
    state.update(
        sessions={"main": 1, "subagents": 2},
        findings={"liveness": [finding]},
        breakdown=empty_breakdown,
    )

    scan_target, sessions, findings, breakdown, generated_at = state.snapshot()

    assert scan_target == "demo/"
    assert sessions == {"main": 1, "subagents": 2}
    assert findings == {"liveness": [finding]}
    assert breakdown == empty_breakdown
    assert generated_at >= before_update


def test_scan_state_initial_snapshot_is_empty_but_well_formed():
    """Before any update() call, snapshot() must still return a usable
    (empty) tuple rather than raising or returning None -- serve_
    dashboard() calls ScanLoop._run_once() synchronously before the HTTP
    server starts accepting requests specifically so a request arriving
    before the first scan completes never sees an uninitialized state,
    but _ScanState's own default construction must be safe independent
    of that ordering guarantee."""
    state = _ScanState(scan_target="demo/")

    scan_target, sessions, findings, breakdown, generated_at = state.snapshot()

    assert scan_target == "demo/"
    assert sessions == {"main": 0, "subagents": 0}
    assert findings == {}
    assert breakdown.total_errors == 0
    assert isinstance(generated_at, datetime)
    assert generated_at.tzinfo is UTC


def test_scan_loop_survives_a_failing_cycle_and_records_the_error(monkeypatch):
    """A run_scan() exception must not kill the scan loop (live incident
    2026-07-15: one raise left the process with threads=1 and the
    dashboard serving 22-minute-stale state under a green banner). The
    failure is recorded into the state as scan_error and cleared again
    by the next successful cycle."""
    import agent_log_verifier.server as server_mod

    calls = {"n": 0}

    def flaky_run_scan(target, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise MemoryError("boom (simulated per-cycle failure)")
        return {"main": 1, "subagents": 0}, {}, ErrorBreakdown(total_errors=0)

    monkeypatch.setattr(server_mod, "run_scan", flaky_run_scan)
    state = _ScanState(scan_target="demo/")
    loop = ScanLoop(
        target=Path("demo"),
        state=state,
        poll_interval_seconds=999.0,
        stale_minutes=15.0,
        stopped_minutes=15.0,
        detector_filter=None,
        include_subagents=True,
    )

    loop._run_once_guarded()  # first cycle fails: must not raise
    error = state.scan_error()
    assert error is not None
    assert "MemoryError" in error

    loop._run_once_guarded()  # second cycle succeeds: error clears, data lands
    assert state.scan_error() is None
    assert state.snapshot()[1] == {"main": 1, "subagents": 0}


def test_scan_loop_thread_stays_alive_across_repeated_failures(monkeypatch):
    """The loop thread itself must keep running when every cycle fails --
    the pre-fix behavior (thread death on first raise) is exactly what
    the 2026-07-15 incident looked like from the outside."""
    import time

    import agent_log_verifier.server as server_mod

    def always_failing_run_scan(target, **kwargs):
        raise RuntimeError("persistent failure (simulated)")

    monkeypatch.setattr(server_mod, "run_scan", always_failing_run_scan)
    state = _ScanState(scan_target="demo/")
    loop = ScanLoop(
        target=Path("demo"),
        state=state,
        poll_interval_seconds=0.01,
        stale_minutes=15.0,
        stopped_minutes=15.0,
        detector_filter=None,
        include_subagents=True,
    )

    loop.start()
    try:
        time.sleep(0.08)  # several failing cycles' worth of wall clock
        assert loop._thread.is_alive()
        assert state.scan_error() is not None
    finally:
        loop.stop()


def test_serve_smoke_all_three_endpoints_respond(tmp_path):
    """Start a real ThreadingHTTPServer (OS-assigned port) wired up with
    _make_handler() over a _ScanState populated by one real ScanLoop
    scan of the normal_compliant fixture project directory, then issue
    real HTTP GET requests against /, /fragment.html, and /data.json:
    all 3 must return 200 with the expected content type, and an unknown
    path must return 404. This is the "実際にサーバーの動作を検証できる
    最も確実な方法" smoke test -- serve_dashboard() itself is not called
    directly since it blocks on serve_forever() and opens a browser;
    this test exercises the same _ScanState/_make_handler/ScanLoop
    building blocks serve_dashboard() wires together, without those two
    side effects.
    """
    # normal_compliant.jsonl's own directory root serves as a minimal
    # "project directory" scan target -- fine for a smoke test, since
    # only "the server responds correctly" is being verified here, not
    # any specific finding content (already covered by test_cli_
    # integration.py's dashboard tests and test_html_output.py).
    project_dir = FIXTURES_DIR

    state = _ScanState(scan_target=str(project_dir))
    loop = ScanLoop(
        target=project_dir,
        state=state,
        poll_interval_seconds=9999,  # long enough that the background thread never re-scans mid-test
        stale_minutes=5,
        stopped_minutes=15,
        detector_filter=None,
        include_subagents=True,
    )
    loop.start()

    handler_cls = _make_handler(state)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = httpd.server_address[1]
    server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    server_thread.start()

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
            assert resp.status == 200
            assert "text/html" in resp.headers["Content-Type"]
            shell_body = resp.read().decode("utf-8")
            assert shell_body.startswith("<!DOCTYPE html>")
            assert "fetch('/fragment.html'" in shell_body

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/fragment.html", timeout=5) as resp:
            assert resp.status == 200
            assert "text/html" in resp.headers["Content-Type"]
            fragment_body = resp.read().decode("utf-8")
            assert "<!DOCTYPE" not in fragment_body
            assert 'id="liveness-body"' in fragment_body

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/data.json", timeout=5) as resp:
            assert resp.status == 200
            assert "application/json" in resp.headers["Content-Type"]
            payload = json.loads(resp.read().decode("utf-8"))
            assert payload["scan_target"] == str(project_dir)
            assert "findings" in payload

        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/nonexistent", timeout=5)
            raise AssertionError("expected HTTPError for unknown path")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
    finally:
        loop.stop()
        httpd.shutdown()
        httpd.server_close()
