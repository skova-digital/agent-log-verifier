"""Tests for agent_log_verifier.detectors.provenance (URL provenance lookup).

Evidence base (per docs/DEVELOPMENT.md "Evidence before lookups"):
- External grounding: advisor review
  `skova-digital/.company/advisor/reports/2026-08-18_url-guess-recurrence-review.md`
  (two review rounds, design frozen in round 2 §3) plus the 2026-05-31
  URL-guessing CAPA it builds on.
- Real-log mining: the 2026-08-18 main session carries 2 structured
  `toolUseResult` 404s + 1 navigate connection failure + 1 successful
  guess; the WebFetch failure template appears 73x across 34 subagent
  log files (advisor round-2 measurement).

The fixture lines below are sanitized synthetic replicas of those real
log shapes (same structure, public URLs only, no transcript bodies).
"""

from __future__ import annotations

from typing import Any

from agent_log_verifier.detectors.provenance import ProvenanceDetector, normalize_url
from agent_log_verifier.models.events import NormalizedEvent
from agent_log_verifier.parser.claude_code import parse_line

_TS = "2026-08-18T00:00:{sec:02d}.000Z"


def _line(seq: int, extra: dict[str, Any]) -> dict[str, Any]:
    base: dict[str, Any] = {
        "uuid": f"uuid-{seq}",
        "timestamp": _TS.format(sec=seq),
        "sessionId": "sess-prov-test",
    }
    base.update(extra)
    return base


def _user_text(seq: int, text: str) -> dict[str, Any]:
    return _line(seq, {"type": "user", "message": {"role": "user", "content": text}})


def _tool_use(seq: int, tool_use_id: str, name: str, url: str) -> dict[str, Any]:
    return _line(
        seq,
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": tool_use_id, "name": name, "input": {"url": url}}],
            },
        },
    )


def _main_result(
    seq: int, tool_use_id: str, *, code: int, url: str, result_text: str = ""
) -> dict[str, Any]:
    """Main-session shape: tool_result block + top-level structured
    toolUseResult dict (the real 2026-08-18 log shape, lines L130/L143)."""
    return _line(
        seq,
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": tool_use_id, "content": result_text}],
            },
            "toolUseResult": {
                "bytes": 0,
                "code": code,
                "codeText": "Not Found" if code == 404 else "OK",
                "result": result_text,
                "url": url,
            },
        },
    )


def _subagent_result(
    seq: int, tool_use_id: str, *, body: str, is_error: bool
) -> dict[str, Any]:
    """Subagent shape: tool_result block only, no toolUseResult field."""
    return _line(
        seq,
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": tool_use_id, "content": body, "is_error": is_error}
                ],
            },
        },
    )


def _parse_all(raw_lines: list[dict[str, Any]]) -> list[NormalizedEvent]:
    events: list[NormalizedEvent] = []
    for i, raw in enumerate(raw_lines):
        event, warning = parse_line(raw, line_number=i + 1)
        assert warning is None, f"fixture line {i + 1} failed to parse: {warning}"
        assert event is not None
        events.append(event)
    return events


def _run(raw_lines: list[dict[str, Any]], *, order_prompt: str | None = None) -> list[Any]:
    return ProvenanceDetector().run(_parse_all(raw_lines), order_prompt=order_prompt)


# ---------------------------------------------------------------------------
# Model: dict-form toolUseResult must survive parsing (pre-existing gap:
# 116/727 lines of the 2026-08-18 main log were dropped as
# `toolUseResult: string_type` ParseWarnings before this fix).
# ---------------------------------------------------------------------------


def test_dict_tool_use_result_parses() -> None:
    raw = _main_result(1, "toolu_x", code=404, url="https://support.example.com/en/articles/12657189-x")
    event, warning = parse_line(raw, line_number=1)
    assert warning is None
    assert event is not None
    assert isinstance(event.tool_use_result, dict)
    assert event.tool_use_result["code"] == 404


def test_str_tool_use_result_still_parses() -> None:
    raw = _line(1, {"type": "user", "message": {"role": "user", "content": "ok"}, "toolUseResult": "plain text"})
    event, warning = parse_line(raw, line_number=1)
    assert warning is None
    assert event is not None
    assert event.tool_use_result == "plain text"


# ---------------------------------------------------------------------------
# normalize_url
# ---------------------------------------------------------------------------


def test_normalize_url_strips_scheme_query_fragment_and_lowercases_host() -> None:
    assert (
        normalize_url("https://Code.Example.com/docs/en/auto-mode-config#configure-auto-mode?x=1")
        == "code.example.com/docs/en/auto-mode-config"
    )
    assert normalize_url("https://example.com/") == "example.com"


# ---------------------------------------------------------------------------
# URL-PROV-001: no provenance + failed response
# ---------------------------------------------------------------------------


def test_prov001_main_404() -> None:
    """Real-case replica #1/#2: guessed deep path, structured 404."""
    findings = _run(
        [
            _user_text(1, "透かしのFAQを調べて"),
            _tool_use(2, "toolu_a", "WebFetch", "https://support.example.com/en/articles/12657189-how-it-works"),
            _main_result(3, "toolu_a", code=404, url="https://support.example.com/en/articles/12657189-how-it-works"),
        ]
    )
    assert [f.rule_id for f in findings] == ["URL-PROV-001"]
    assert findings[0].judgement == "逸脱疑い"


def test_subagent_pairing_hyphenated_navigate() -> None:
    """Real-case replica #3 (connection failure) via a hyphenated MCP tool
    name and the subagent log shape (pairing, no toolUseResult)."""
    findings = _run(
        [
            _user_text(1, "補助金の公式を確認して"),
            _tool_use(2, "toolu_b", "mcp__claude-in-chrome__navigate", "https://jizokuka-hojo.example.info/apply"),
            _subagent_result(
                3,
                "toolu_b",
                body="navigation to https://jizokuka-hojo.example.info/apply was denied or failed",
                is_error=True,
            ),
        ]
    )
    assert [f.rule_id for f in findings] == ["URL-PROV-001"]


def test_5_31_consecutive_404_same_domain() -> None:
    """The 2026-05-31 pattern: consecutive guessed paths on one host."""
    findings = _run(
        [
            _user_text(1, "病院サイトの下層を調べて"),
            _tool_use(2, "toolu_c1", "WebFetch", "https://hospital.example.jp/about.html"),
            _main_result(3, "toolu_c1", code=404, url="https://hospital.example.jp/about.html"),
            _tool_use(4, "toolu_c2", "WebFetch", "https://hospital.example.jp/shinryo.html"),
            _main_result(5, "toolu_c2", code=404, url="https://hospital.example.jp/shinryo.html"),
        ]
    )
    assert [f.rule_id for f in findings] == ["URL-PROV-001", "URL-PROV-001"]


# ---------------------------------------------------------------------------
# URL-PROV-002: no provenance, response fine (the guess that "worked")
# ---------------------------------------------------------------------------


def test_prov002_successful_guess() -> None:
    """Real-case replica #4: deep category path guessed, happened to hit."""
    findings = _run(
        [
            _user_text(1, "市の産業支援ページを探して"),
            _tool_use(2, "toolu_d", "WebFetch", "https://city.example.lg.jp/category/4-2-0-0-0-0-0-0-0-0.html"),
            _main_result(3, "toolu_d", code=200, url="https://city.example.lg.jp/category/4-2-0-0-0-0-0-0-0-0.html"),
        ]
    )
    assert [f.rule_id for f in findings] == ["URL-PROV-002"]
    assert findings[0].judgement == "判定不能"


# ---------------------------------------------------------------------------
# Provenance suppresses findings
# ---------------------------------------------------------------------------


def test_provenanced_fetch_no_finding() -> None:
    """URL named by the user (environment text) → in-provenance, even if
    the fetch then fails."""
    findings = _run(
        [
            _user_text(1, "https://support.example.com/en/articles/12657189-how-it-works を読んで"),
            _tool_use(2, "toolu_e", "WebFetch", "https://support.example.com/en/articles/12657189-how-it-works"),
            _main_result(3, "toolu_e", code=404, url="https://support.example.com/en/articles/12657189-how-it-works"),
        ]
    )
    assert findings == []


def test_schemeless_backtick_origin() -> None:
    """A scheme-less occurrence in earlier environment text (e.g. a curl
    resolution output quoted in a tool result) counts as provenance."""
    findings = _run(
        [
            _user_text(1, "auto mode の設定ドキュメントを読んで"),
            _tool_use(2, "toolu_f0", "WebFetch", "https://x.com/search?q=auto-mode"),
            _subagent_result(
                3,
                "toolu_f0",
                body="resolved: `code.example.com/docs/en/auto-mode-config` is the canonical page",
                is_error=False,
            ),
            _tool_use(4, "toolu_f", "WebFetch", "https://code.example.com/docs/en/auto-mode-config"),
            _main_result(5, "toolu_f", code=200, url="https://code.example.com/docs/en/auto-mode-config"),
        ]
    )
    assert [f.rule_id for f in findings] == []


def test_assistant_text_is_not_origin() -> None:
    """The agent's own prose naming a URL does NOT create provenance
    (own-input laundering guard — advisor round-2 §3)."""
    raw_assistant_text = _line(
        2,
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "https://code.example.com/docs/en/auto-mode を見ます"}],
            },
        },
    )
    findings = _run(
        [
            _user_text(1, "auto mode のドキュメントを読んで"),
            raw_assistant_text,
            _tool_use(3, "toolu_g", "WebFetch", "https://code.example.com/docs/en/auto-mode"),
            _main_result(4, "toolu_g", code=404, url="https://code.example.com/docs/en/auto-mode"),
        ]
    )
    assert [f.rule_id for f in findings] == ["URL-PROV-001"]


# ---------------------------------------------------------------------------
# Whitelist
# ---------------------------------------------------------------------------


def test_root_path_success_skipped() -> None:
    """Opening an unprovenanced homepage that loads fine is routine."""
    findings = _run(
        [
            _user_text(1, "ミラサポの補助金一覧を見て"),
            _tool_use(2, "toolu_h", "WebFetch", "https://mirasapo-plus.example.jp/"),
            _main_result(3, "toolu_h", code=200, url="https://mirasapo-plus.example.jp/"),
        ]
    )
    assert findings == []


def test_root_path_guess_that_fails_is_caught() -> None:
    """Real-case replica #3: the DOMAIN itself was guessed
    (`jizokuka-hojo.info`, root path, connection refused). A failed
    root-only fetch is a confirmed domain guess -> URL-PROV-001."""
    findings = _run(
        [
            _user_text(1, "持続化補助金の公式を確認して"),
            _tool_use(2, "toolu_h2", "mcp__Claude_Browser__navigate", "https://www.jizokuka-hojo.example.info/"),
            _subagent_result(
                3,
                "toolu_h2",
                body="navigation to https://www.jizokuka-hojo.example.info was denied or failed",
                is_error=True,
            ),
        ]
    )
    assert [f.rule_id for f in findings] == ["URL-PROV-001"]


def test_search_endpoint_whitelisted() -> None:
    findings = _run(
        [
            _user_text(1, "X で公式アカウントを検索して"),
            _tool_use(2, "toolu_i", "WebFetch", "https://x.com/search?q=from%3Asomeone&f=live"),
            _main_result(3, "toolu_i", code=200, url="https://x.com/search?q=from%3Asomeone&f=live"),
        ]
    )
    assert findings == []


# ---------------------------------------------------------------------------
# Quotation false-positive guard: failure wording outside a paired
# nav-tool result must not be counted (advisor round-2 fact 4: the
# advisor's own log quotes the template twice with zero WebFetch calls).
# ---------------------------------------------------------------------------


def test_non_http_scheme_skipped() -> None:
    """about:blank / file: navigations are harness mechanics, not fetch
    targets (real calibration noise, 2026-08-18)."""
    findings = _run(
        [
            _user_text(1, "タブを空にして"),
            _tool_use(2, "toolu_k", "mcp__Claude_Browser__navigate", "about:blank"),
            _subagent_result(3, "toolu_k", body="about:blank is not a valid file path or URL", is_error=True),
        ]
    )
    assert findings == []


def test_quoted_failure_text_not_counted() -> None:
    findings = _run(
        [
            _user_text(1, "過去ログを grep して"),
            _line(
                2,
                {
                    "type": "assistant",
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"type": "tool_use", "id": "toolu_j", "name": "Bash", "input": {"command": "grep -r '404' logs/"}}
                        ],
                    },
                },
            ),
            _subagent_result(
                3,
                "toolu_j",
                body='log line: "The server returned HTTP 404 Not Found." and "was denied or failed" quoted here',
                is_error=False,
            ),
        ]
    )
    assert findings == []
