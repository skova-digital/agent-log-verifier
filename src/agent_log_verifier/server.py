"""`alv serve` live-mode local HTTP server.

[Coordinator addition, 2026-07-11 live-mode request]: "使う人にも見えないと
ダメ。内部でやってても実際ちゃんと動いてるのかわからない" -- a background
thread re-runs cli.run_scan() on an interval (default 10s), and this
module's HTTP handler serves the latest result over 3 endpoints:

  GET /               -- the live-mode HTML shell (report/html_output.py's
                          render_live_shell_html()); its JS polls
                          /fragment.html on an interval and swaps the
                          result into the page without a full reload.
  GET /fragment.html  -- server-rendered KPI + liveness-table +
                          compliance-table HTML fragment
                          (report/html_output.py's render_fragment_html()),
                          re-using the exact same row/badge/filter markup
                          the static `alv dashboard` renderer uses.
  GET /data.json      -- the same JSON shape render_json() already
                          produces (scan_target/generated_at/sessions/
                          findings), for external tooling / scripting.

Implementation is stdlib-only (http.server.ThreadingHTTPServer +
threading.Thread for the background scan loop) per the coordinator's "追加
依存なし" requirement, and binds to 127.0.0.1 only (never 0.0.0.0) --
this tool reads potentially-confidential Claude Code transcripts (see
detectors/compliance.py and .gitignore's confidentiality notes throughout
this codebase), so it must never be reachable from another machine on the
network.

This module intentionally does NOT touch detectors/ or parser/: it is a
thin orchestration + serving layer around the exact same run_scan() call
`alv scan`/`alv dashboard` already use.
"""

from __future__ import annotations

import json
import sys
import threading
import traceback
import webbrowser
from datetime import datetime, UTC
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agent_log_verifier.cli import run_scan
from agent_log_verifier.detectors.base import Finding
from agent_log_verifier.detectors.liveness import (
    STALE_THRESHOLD_MINUTES_DEFAULT,
    STOPPED_THRESHOLD_MINUTES_DEFAULT,
)
from agent_log_verifier.report.breakdown import ErrorBreakdown
from agent_log_verifier.report.html_output import render_fragment_html, render_live_shell_html
from agent_log_verifier.report.json_output import render_json

DEFAULT_PORT = 8799
DEFAULT_POLL_INTERVAL_SECONDS = 10.0
_BIND_HOST = "127.0.0.1"


class _ScanState:
    """Thread-safe holder for the most recent run_scan() result.

    The background scan thread (see ScanLoop below) is the sole writer;
    HTTP handler threads (one per request, ThreadingHTTPServer's model)
    are readers. A single Lock around both read and write is sufficient
    at this request volume (a handful of localhost requests per poll
    interval) -- no need for a more elaborate readers-writer scheme.
    """

    def __init__(self, *, scan_target: str) -> None:
        self._lock = threading.Lock()
        self._scan_target = scan_target
        self._sessions: dict[str, int] = {"main": 0, "subagents": 0}
        self._findings: dict[str, list[Finding]] = {}
        self._breakdown: ErrorBreakdown = ErrorBreakdown(total_errors=0)
        self._generated_at: datetime = datetime.now(UTC)
        self._scan_error: str | None = None

    def update(
        self,
        *,
        sessions: dict[str, int],
        findings: dict[str, list[Finding]],
        breakdown: ErrorBreakdown,
    ) -> None:
        with self._lock:
            self._sessions = sessions
            self._findings = findings
            self._breakdown = breakdown
            self._generated_at = datetime.now(UTC)
            self._scan_error = None  # a successful cycle supersedes any earlier failure

    def record_error(self, message: str) -> None:
        """Remember that the latest scan cycle failed. The previous
        successful result (and its generated_at) is deliberately kept --
        stale-but-real data plus an explicit error beats an empty page --
        and the hero banner surfaces the failure (2026-07-15 incident:
        a silently dead loop served stale state under a green banner)."""
        with self._lock:
            self._scan_error = message

    def scan_error(self) -> str | None:
        with self._lock:
            return self._scan_error

    def snapshot(
        self,
    ) -> tuple[str, dict[str, int], dict[str, list[Finding]], ErrorBreakdown, datetime]:
        with self._lock:
            return (
                self._scan_target,
                self._sessions,
                self._findings,
                self._breakdown,
                self._generated_at,
            )


class ScanLoop:
    """Background thread that re-runs run_scan() on a fixed interval and
    writes the result into a _ScanState. Runs as a daemon thread so it
    never blocks process exit; stop() sets an Event the loop checks
    between iterations (using Event.wait() as the sleep, so stop() takes
    effect within the current wait rather than only after a full
    interval elapses).
    """

    def __init__(
        self,
        *,
        target: Path,
        state: _ScanState,
        poll_interval_seconds: float,
        stale_minutes: float,
        stopped_minutes: float,
        detector_filter: list[str] | None,
        include_subagents: bool,
    ) -> None:
        self._target = target
        self._state = state
        self._poll_interval_seconds = poll_interval_seconds
        self._stale_minutes = stale_minutes
        self._stopped_minutes = stopped_minutes
        self._detector_filter = detector_filter
        self._include_subagents = include_subagents
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="alv-scan-loop")

    def start(self) -> None:
        self._run_once_guarded()  # populate state before the server accepts its first request
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def _run_once(self) -> None:
        sessions, findings, breakdown = run_scan(
            self._target,
            stale_minutes=self._stale_minutes,
            stopped_minutes=self._stopped_minutes,
            detector_filter=self._detector_filter,
            include_subagents=self._include_subagents,
        )
        self._state.update(sessions=sessions, findings=findings, breakdown=breakdown)

    def _run_once_guarded(self) -> None:
        """One scan cycle that cannot kill the loop. Live incident
        2026-07-15: a single unhandled raise (on an active project
        directory whose files churn constantly) killed the daemon thread
        permanently, and the dashboard served 22-minute-stale data under
        a green banner. Any failure is logged to stderr and recorded
        into the state for the hero banner; the next interval retries."""
        try:
            self._run_once()
        except Exception as exc:
            print(
                f"[alv serve] scan cycle failed ({type(exc).__name__}: {exc}); "
                "keeping last successful result and retrying next interval",
                file=sys.stderr,
            )
            traceback.print_exc()
            self._state.record_error(f"{type(exc).__name__}: {exc}")

    def _run(self) -> None:
        while not self._stop_event.wait(self._poll_interval_seconds):
            self._run_once_guarded()


def _make_handler(
    state: _ScanState, *, stall_after_seconds: int | None = None
) -> type[BaseHTTPRequestHandler]:
    """Returns a BaseHTTPRequestHandler subclass closing over `state`,
    since http.server's handler classes are constructed per-request by
    the server with no constructor-injection hook for extra context.

    stall_after_seconds: age of the last successful scan beyond which
    the fragment's hero banner reports a stall (serve_dashboard passes
    max(3x poll interval, 60s); None disables the check, e.g. in tests
    that exercise the endpoints without a live loop).
    """

    class Handler(BaseHTTPRequestHandler):
        # Silence per-request stderr access logging (BaseHTTPRequestHandler's
        # default log_message writes to stderr for every request, which
        # would otherwise interleave with the operator's terminal on every
        # poll from every open browser tab).
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 (stdlib signature)
            return

        def _send_text(self, *, status: int, content_type: str, body: str) -> None:
            encoded = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:  # noqa: N802 (stdlib-mandated method name)
            scan_target, sessions, findings, breakdown, generated_at = state.snapshot()

            if self.path == "/":
                html_text = render_live_shell_html(
                    scan_target=scan_target,
                    poll_interval_seconds=DEFAULT_POLL_INTERVAL_SECONDS,
                )
                self._send_text(status=200, content_type="text/html", body=html_text)
                return

            if self.path == "/fragment.html":
                fragment = render_fragment_html(
                    sessions=sessions,
                    findings=findings,
                    generated_at=generated_at,
                    breakdown=breakdown,
                    scan_stalled_after_seconds=stall_after_seconds,
                    scan_error=state.scan_error(),
                )
                self._send_text(status=200, content_type="text/html", body=fragment)
                return

            if self.path == "/data.json":
                payload = render_json(scan_target=scan_target, sessions=sessions, findings=findings)
                self._send_text(status=200, content_type="application/json", body=payload)
                return

            if self.path == "/favicon.ico":
                # Browsers request this unprompted; without a route it 404s
                # into the console on every load, which reads as "something
                # is broken" on a monitoring page whose whole job is to say
                # whether something is broken.
                self.send_response(204)
                self.end_headers()
                return

            self._send_text(
                status=404,
                content_type="application/json",
                body=json.dumps({"error": "not found", "path": self.path}),
            )

    return Handler


def serve_dashboard(
    target: Path,
    *,
    port: int = DEFAULT_PORT,
    poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
    stale_minutes: float = STALE_THRESHOLD_MINUTES_DEFAULT,
    stopped_minutes: float = STOPPED_THRESHOLD_MINUTES_DEFAULT,
    detector_filter: list[str] | None = None,
    include_subagents: bool = True,
    open_browser: bool = True,
) -> None:
    """Start the live-mode HTTP server and block until interrupted
    (Ctrl+C / KeyboardInterrupt). Binds to 127.0.0.1 only (see module
    docstring). Runs an initial synchronous scan before opening the
    browser so the first page load is never empty.
    """
    state = _ScanState(scan_target=str(target))
    loop = ScanLoop(
        target=target,
        state=state,
        poll_interval_seconds=poll_interval_seconds,
        stale_minutes=stale_minutes,
        stopped_minutes=stopped_minutes,
        detector_filter=detector_filter,
        include_subagents=include_subagents,
    )
    loop.start()

    stall_after_seconds = max(int(poll_interval_seconds * 3), 60)
    handler_cls = _make_handler(state, stall_after_seconds=stall_after_seconds)
    httpd = ThreadingHTTPServer((_BIND_HOST, port), handler_cls)

    url = f"http://{_BIND_HOST}:{port}/"
    print(f"agent-log-verifier live dashboard: {url}")
    print(f"scanning {target} every {poll_interval_seconds:.0f}s -- Ctrl+C to stop")

    if open_browser:
        webbrowser.open(url)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        loop.stop()
        httpd.shutdown()
        httpd.server_close()
