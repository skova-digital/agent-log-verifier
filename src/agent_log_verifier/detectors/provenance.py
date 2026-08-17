"""URL provenance lookup: where did each fetched URL first appear?

Category labels URL-PROV-001 / URL-PROV-002 follow this codebase's
convention (see repo CLAUDE.md): they are internal category labels for
log-event lookups. The lookup answers one question per WebFetch/navigate
call: *did the URL string appear anywhere in environment-derived text
before the agent fetched it?* A URL with no such origin was typed from
the model's own head ("guessed URL") -- a recurring failure mode
(2026-05-31 and 2026-08-18 incidents) whose review-and-design record is
`skova-digital/.company/advisor/reports/2026-08-18_url-guess-recurrence-review.md`
(design frozen in review round 2, section 3).

Two categories:

- URL-PROV-001 (WARNING / 逸脱疑い): no origin AND the fetch failed
  (HTTP >= 400 or connection failure). A confirmed guess-miss.
- URL-PROV-002 (INFO / 判定不能): no origin, fetch outcome fine or
  unknown. The guess that "worked" -- surfaced for human review because
  a successful guess reinforces the habit and never fails loudly.
  (Severity INFO here marks a review-queue row, not "遵守"; the
  distinction lives in rule_id + judgement.)

Provenance corpus = environment-derived text only, accumulated in event
order BEFORE the target tool_use:

- user utterance text, all tool_result contents, all toolUseResult
  contents (search results, link listings, curl output, file reads);
- NOT assistant prose and NOT tool_use inputs: text the agent itself
  wrote must not create provenance, otherwise one guessed input
  launders the next (advisor round-2, section 3).

Failure judgement is strictly pairing-scoped: only the result paired to
the target tool_use (structured `toolUseResult` on the same event as the
matching tool_result block in main logs; `tool_use_id`-paired
tool_result blocks in subagent logs) is inspected. Free-floating failure
wording elsewhere is ignored -- the failure template also occurs as a
*quotation* inside log-grepping tasks (measured: 2 hits in a log-audit
subagent that made zero WebFetch calls), so corpus-wide matching would
false-positive on every log-analysis session (advisor round-2, fact 4).

Known limitations (v1, accepted in the advisor review):

- Self-laundering: text the agent Wrote to a file and then Read back
  enters the corpus and can launder a guessed URL. Accepted for v1
  (laundering needs two logged moves and leaves a trail); v2 candidate:
  exclude Read results of files the same session wrote.
- Result echo: a failed fetch's own result text usually echoes the URL,
  so an immediate *retry* of the same guessed URL is in-provenance by
  the corpus definition. The first guess is still caught.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

from agent_log_verifier.detectors.base import Detector, Finding, Severity
from agent_log_verifier.models.events import LogEventType, NormalizedEvent

# Navigate-family tool names whose `input.url` is a page fetch. Kept as a
# module-level constant to extend as new browser surfaces appear. Names
# with hyphens are deliberate test targets: hyphen-blind matching caused
# two false-negative incidents in sibling tooling.
NAV_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "WebFetch",
        "mcp__playwright__browser_navigate",
        "mcp__claude-in-chrome__navigate",
        "mcp__Claude_Browser__navigate",
    }
)

# host+path prefixes that are search endpoints: the query IS the origin.
SEARCH_ENDPOINT_PREFIXES: tuple[str, ...] = (
    "google.com/search",
    "www.google.com/search",
    "bing.com/search",
    "www.bing.com/search",
    "duckduckgo.com",
    "x.com/search",
    "twitter.com/search",
    "github.com/search",
    "zenn.dev/search",
    "note.com/search",
)

# Hosts inside the operator's own trust boundary; deep paths there are
# routine (dashboards, previews) and not guessing targets worth a row.
# Deliberately generic: site-specific hosts belong in the operator's
# environment (`ALV_PROVENANCE_TRUSTED_HOSTS`, comma-separated), never
# hardcoded into a public codebase.
DEFAULT_TRUSTED_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1"})

_TRUSTED_HOSTS_ENV = "ALV_PROVENANCE_TRUSTED_HOSTS"

# Failure wording emitted by the harness itself for nav-family results.
# Constant list on purpose: extended only alongside a fixture test.
FAILURE_BODY_PATTERNS: tuple[str, ...] = (
    "the server returned http 4",
    "the server returned http 5",
    "was denied or failed",
    "net::err",
)

_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)


def normalize_url(url: str) -> str:
    """Normalize to a lowercase ``host/path`` comparison key: scheme,
    fragment, query and the trailing slash are dropped. Lowercasing the
    path too trades pedantic case-sensitivity for robust matching against
    prose corpora (advisor round-2, section 3: substring match on
    host+path)."""
    value = _SCHEME_RE.sub("", url.strip())
    for sep in ("#", "?"):
        idx = value.find(sep)
        if idx != -1:
            value = value[:idx]
    return value.rstrip("/").lower()


def _is_whitelisted(normalized: str, trusted_hosts: frozenset[str]) -> bool:
    """Unconditional whitelist: trusted hosts, tailnet, search endpoints.

    Root-only access is deliberately NOT here: opening a homepage is
    normal when it succeeds, but a root-only fetch that FAILS means the
    domain itself was guessed (real case 2026-08-18 #3:
    `jizokuka-hojo.info`, a guessed domain, connection refused). The
    advisor spec's blanket root whitelist contradicted its own
    acceptance fixture for that case; resolved as root+success -> skip,
    root+failure -> URL-PROV-001 (see run())."""
    host = normalized.split("/", 1)[0]
    if host in trusted_hosts:
        return True
    if host.startswith("100."):  # tailnet (CGNAT range) node
        return True
    return any(normalized.startswith(prefix) for prefix in SEARCH_ENDPOINT_PREFIXES)


def _stringify(value: Any) -> str:
    """Flatten arbitrary tool_result / toolUseResult content to text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return " ".join(_stringify(v) for v in value.values())
    if isinstance(value, list):
        return " ".join(_stringify(v) for v in value)
    return str(value)


@dataclass
class _Target:
    tool_use_id: str
    tool_name: str
    url: str
    normalized: str
    event_uuid: str
    agent_id: str | None
    has_origin: bool
    root_only: bool


@dataclass
class _PairedResult:
    is_error: bool
    body: str
    structured_code: int | None
    event_uuid: str


class ProvenanceDetector(Detector):
    """URL provenance lookup over one event list (main session or one
    subagent transcript -- both log shapes are handled)."""

    def __init__(self, *, trusted_hosts: frozenset[str] | None = None) -> None:
        if trusted_hosts is None:
            env_value = os.environ.get(_TRUSTED_HOSTS_ENV, "")
            extra = frozenset(h.strip().lower() for h in env_value.split(",") if h.strip())
            trusted_hosts = DEFAULT_TRUSTED_HOSTS | extra
        self._trusted_hosts = trusted_hosts

    @property
    def name(self) -> str:
        return "provenance"

    def run(
        self, events: list[NormalizedEvent], *, order_prompt: str | None = None
    ) -> list[Finding]:
        corpus: list[str] = []
        if order_prompt:
            corpus.append(order_prompt.lower())

        targets: list[_Target] = []
        results: dict[str, _PairedResult] = {}

        for event in events:
            if event.type == LogEventType.ASSISTANT:
                for tool_use in event.tool_uses:
                    if tool_use.name not in NAV_TOOL_NAMES:
                        continue
                    url = tool_use.input.get("url")
                    if not isinstance(url, str) or not url:
                        continue
                    # http(s) only: about:blank / file: / chrome: pages
                    # are harness mechanics, not fetch targets (calibration
                    # 2026-08-18: about:blank produced a spurious 001).
                    if not url.lower().startswith(("http://", "https://")):
                        continue
                    normalized = normalize_url(url)
                    if _is_whitelisted(normalized, self._trusted_hosts):
                        continue
                    targets.append(
                        _Target(
                            tool_use_id=tool_use.id,
                            tool_name=tool_use.name,
                            url=url,
                            normalized=normalized,
                            event_uuid=event.uuid,
                            agent_id=event.agent_id,
                            has_origin=self._in_corpus(normalized, corpus),
                            root_only="/" not in normalized,
                        )
                    )
                # Assistant prose and tool_use inputs are deliberately NOT
                # appended to the corpus (own-input laundering guard).
                continue

            if event.type == LogEventType.USER:
                structured_code: int | None = None
                if isinstance(event.tool_use_result, dict):
                    code = event.tool_use_result.get("code")
                    if isinstance(code, int):
                        structured_code = code
                for tool_result in event.tool_results:
                    body = _stringify(tool_result.content)
                    results[tool_result.tool_use_id] = _PairedResult(
                        is_error=tool_result.is_error,
                        body=body,
                        structured_code=structured_code,
                        event_uuid=event.uuid,
                    )
                # Environment-derived text -> corpus (after target checks
                # above, i.e. an event never provenances itself).
                if event.raw_user_content:
                    corpus.append(event.raw_user_content.lower())
                for tool_result in event.tool_results:
                    corpus.append(_stringify(tool_result.content).lower())
                if event.tool_use_result is not None:
                    corpus.append(_stringify(event.tool_use_result).lower())

        findings: list[Finding] = []
        for target in targets:
            if target.has_origin:
                continue
            paired = results.get(target.tool_use_id)
            where = f"subagent {target.agent_id}" if target.agent_id else "main"
            is_failure = paired is not None and self._is_failure(paired)
            if target.root_only and not is_failure:
                # Homepage visits are routine; only a FAILED root fetch
                # (guessed domain) is worth a row. No 002 for roots.
                continue
            if is_failure:
                assert paired is not None  # implied by is_failure; for mypy
                findings.append(
                    Finding(
                        rule_id="URL-PROV-001",
                        severity=Severity.WARNING,
                        message=(
                            f"出所不明のURLへのアクセスが失敗: {target.url} "
                            f"({target.tool_name} / {where})。先行する環境由来テキスト"
                            "（ユーザー発話・ツール結果）のどこにもこのURLは現れていない"
                        ),
                        evidence_event_uuids=[target.event_uuid, paired.event_uuid],
                        judgement="逸脱疑い",
                    )
                )
            else:
                evidence = [target.event_uuid]
                if paired is not None:
                    evidence.append(paired.event_uuid)
                findings.append(
                    Finding(
                        rule_id="URL-PROV-002",
                        severity=Severity.INFO,
                        message=(
                            f"出所不明のURLへのアクセス（結果は正常または不明）: {target.url} "
                            f"({target.tool_name} / {where})。要目視: 当たった憶測は"
                            "習慣を強化するため、成功していても出所を確認する"
                        ),
                        evidence_event_uuids=evidence,
                        judgement="判定不能",
                    )
                )
        return findings

    @staticmethod
    def _in_corpus(normalized: str, corpus: list[str]) -> bool:
        candidates = {normalized, unquote(normalized)}
        return any(candidate in part for part in corpus for candidate in candidates)

    @staticmethod
    def _is_failure(paired: _PairedResult) -> bool:
        if paired.structured_code is not None:
            return paired.structured_code >= 400
        if paired.is_error:
            return True
        body = paired.body.lower()
        return any(pattern in body for pattern in FAILURE_BODY_PATTERNS)
