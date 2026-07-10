"""JSONL parser for Claude Code transcripts (first-party adapter).

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 2-3 (RawEvent -> NormalizedEvent two-stage parsing) and section
1-1/1-3 (message.content string-vs-array branching, tool_result shape).

A RawEvent is just the dict produced by json.loads() on one JSONL line
(design doc 2-3: "専用クラスは設けない"). This module converts each
RawEvent into a NormalizedEvent, routing message.content into
raw_user_content / tool_results / tool_uses depending on its shape.
A malformed line produces a ParseWarning and is skipped; it never raises,
so one bad line does not halt processing of the rest of the transcript.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from pydantic import ValidationError

from agent_log_verifier.models.events import (
    NormalizedEvent,
    ParseWarning,
    ToolResult,
    ToolUse,
)

RawEvent = dict[str, Any]

_EXCERPT_LEN = 100


def _extract_message_content(raw: RawEvent) -> tuple[Optional[str], list[dict], list[dict]]:
    """Split message.content into (raw_user_content, tool_result_dicts,
    tool_use_dicts) depending on whether it is a string or a list of
    content blocks (design doc 1-1, 1-3).

    Returns raw dicts (not yet validated) for tool_result/tool_use blocks;
    the caller constructs typed models from them.
    """
    message = raw.get("message")
    if not isinstance(message, dict):
        return None, [], []

    content = message.get("content")

    if isinstance(content, str):
        return content, [], []

    if isinstance(content, list):
        tool_results: list[dict] = []
        tool_uses: list[dict] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            block_type = block.get("type")
            if block_type == "tool_result":
                tool_results.append(block)
            elif block_type == "tool_use":
                tool_uses.append(block)
        return None, tool_results, tool_uses

    return None, [], []


def parse_line(raw: RawEvent, *, line_number: int) -> tuple[Optional[NormalizedEvent], Optional[ParseWarning]]:
    """Convert one RawEvent dict into a NormalizedEvent.

    Returns (event, None) on success, or (None, ParseWarning) if the line
    is missing a required field or otherwise fails validation. Never
    raises for malformed input (design doc 2-1, 2-3).
    """
    raw_user_content, tool_result_dicts, tool_use_dicts = _extract_message_content(raw)

    message = raw.get("message") if isinstance(raw.get("message"), dict) else {}

    payload: dict[str, Any] = dict(raw)
    payload["raw_user_content"] = raw_user_content
    payload["tool_results"] = tool_result_dicts
    payload["tool_uses"] = tool_use_dicts
    payload["model"] = message.get("model")
    if "usage" not in payload and "usage" in raw:
        payload["usage"] = raw["usage"]

    try:
        event = NormalizedEvent.model_validate(payload)
    except ValidationError as exc:
        excerpt = json.dumps(raw, ensure_ascii=False)[:_EXCERPT_LEN]
        warning = ParseWarning(
            line_number=line_number,
            raw_line_excerpt=excerpt,
            reason=str(exc),
        )
        return None, warning

    # tool_results / tool_uses were passed as raw dicts above so pydantic
    # could validate the rest of the event even if one block is malformed;
    # construct the typed lists now (design doc: one bad block should not
    # sink the whole line either, so we validate them independently and
    # skip individually-malformed blocks rather than failing the event).
    typed_tool_results: list[ToolResult] = []
    for block in tool_result_dicts:
        try:
            typed_tool_results.append(ToolResult.model_validate(block))
        except ValidationError:
            continue
    typed_tool_uses: list[ToolUse] = []
    for block in tool_use_dicts:
        try:
            typed_tool_uses.append(ToolUse.model_validate(block))
        except ValidationError:
            continue

    event = event.model_copy(update={"tool_results": typed_tool_results, "tool_uses": typed_tool_uses})

    return event, None


def parse_jsonl(path: Path | str) -> tuple[list[NormalizedEvent], list[ParseWarning]]:
    """Read a full JSONL transcript file, returning (events, warnings).

    Every line is attempted independently; a JSON decode failure or a
    NormalizedEvent validation failure produces a ParseWarning for that
    line only and processing continues (design doc 2-1, 2-3).
    """
    events: list[NormalizedEvent] = []
    warnings: list[ParseWarning] = []

    path = Path(path)
    with path.open("r", encoding="utf-8") as f:
        for line_number, line in enumerate(f, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                raw = json.loads(stripped)
            except json.JSONDecodeError as exc:
                warnings.append(
                    ParseWarning(
                        line_number=line_number,
                        raw_line_excerpt=stripped[:_EXCERPT_LEN],
                        reason=f"JSON decode error: {exc}",
                    )
                )
                continue

            event, warning = parse_line(raw, line_number=line_number)
            if warning is not None:
                warnings.append(warning)
            if event is not None:
                events.append(event)

    return events, warnings


def extract_order_prompt(
    subagent_events: list[NormalizedEvent],
    *,
    parent_events: Optional[list[NormalizedEvent]] = None,
    parent_tool_use_id: Optional[str] = None,
) -> Optional[str]:
    """Extract the order prompt text for a subagent transcript.

    Design doc 1-1: the first `type: "user"` event's message.content in the
    subagent's own JSONL holds the order prompt verbatim. If that cannot be
    found (e.g. analyzing a lone parent session), fall back to the parent
    session's corresponding Agent/Task tool_use.input.prompt field.
    """
    for event in subagent_events:
        if event.raw_user_content:
            return event.raw_user_content

    if parent_events is not None and parent_tool_use_id is not None:
        for event in parent_events:
            for tool_use in event.tool_uses:
                if tool_use.id == parent_tool_use_id:
                    prompt = tool_use.input.get("prompt")
                    if isinstance(prompt, str):
                        return prompt

    return None
