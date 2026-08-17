"""Normalized event models for Claude Code JSONL transcripts.

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 2-2. Field definitions are taken verbatim from the design doc's
pydantic sketch, with `Finding`'s pydantic import fixed per the design
doc's own implementation note (section 3-1 footnote).
"""

from __future__ import annotations

from datetime import datetime, UTC
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class LogEventType(StrEnum):
    """Claude Code JSONL の `type` フィールドに対応する既知の値。
    未知の値は UNKNOWN として受理し、解析を止めない。
    """

    USER = "user"
    ASSISTANT = "assistant"
    ATTACHMENT = "attachment"
    SYSTEM = "system"
    QUEUE_OPERATION = "queue-operation"
    MODE = "mode"
    LAST_PROMPT = "last-prompt"
    CUSTOM_TITLE = "custom-title"
    UNKNOWN = "unknown"  # モデル外の値を吸収するフォールバック

    @classmethod
    def _missing_(cls, value: object) -> LogEventType:
        """Unknown `type` values fall back to UNKNOWN instead of raising,
        per design doc 2-2 (a single unfamiliar type must not halt parsing).
        """
        return cls.UNKNOWN


class ToolUse(BaseModel):
    """assistant イベントの message.content 配列内の tool_use ブロック。"""

    model_config = ConfigDict(extra="allow")

    type: str = "tool_use"
    id: str  # toolu_... 形式。tool_result.tool_use_id と突合するキー
    name: str  # ツール名（Write / Edit / Read / Glob / Bash / Agent 等）
    input: dict[str, Any] = Field(default_factory=dict)
    caller: dict[str, Any] | None = None


class ToolResult(BaseModel):
    """user イベントの message.content 配列内の tool_result ブロック。"""

    model_config = ConfigDict(extra="allow")

    type: str = "tool_result"
    tool_use_id: str  # ToolUse.id と突合するキー
    content: Any = None  # 文字列 or 配列。両方実在するため Any で受理
    is_error: bool = False  # 実データで確認済み。エラー判定の一次ソース


class Usage(BaseModel):
    """assistant イベント内の usage フィールド（トークン使用量）。"""

    model_config = ConfigDict(extra="allow")

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0


class NormalizedEvent(BaseModel):
    """全イベント種別に共通する正規化フィールド。
    Claude Code JSONL の1行（1 JSON オブジェクト）に対応する。
    """

    model_config = ConfigDict(extra="allow")  # 未知フィールドを許容

    # 共通メタデータ
    type: LogEventType
    uuid: str
    parent_uuid: str | None = Field(default=None, alias="parentUuid")
    timestamp: datetime
    session_id: str = Field(alias="sessionId")
    cwd: str | None = None
    git_branch: str | None = Field(default=None, alias="gitBranch")
    version: str | None = None  # Claude Code バージョン（例: "2.1.170"）

    # subagent 判定用（agentId が存在すれば subagent 側イベント）
    agent_id: str | None = Field(default=None, alias="agentId")

    # user イベント固有（発話 or tool_result）
    raw_user_content: str | None = None
    tool_results: list[ToolResult] = Field(default_factory=list)
    # `toolUseResult` was a plain string in early logs but is a structured
    # dict for WebFetch-style results in current logs ({"code": 404,
    # "codeText": ..., "url": ..., "result": ...}). The old `str | None`
    # declaration made every such line fail validation and be dropped as a
    # ParseWarning (measured 2026-08-18: 116/727 lines of one real main
    # log, all with reason `toolUseResult: string_type`). Typed Any so no
    # future format shift can sink whole lines again (same policy as the
    # design doc 2-2 rule: one unfamiliar shape must not halt parsing).
    tool_use_result: Any = Field(default=None, alias="toolUseResult")

    @property
    def tool_use_result_text(self) -> str | None:
        """Backward-compatible view of the pre-fix field: the string form
        of `toolUseResult`, or None when absent / structured."""
        return self.tool_use_result if isinstance(self.tool_use_result, str) else None

    # assistant イベント固有（発話 or tool_use）
    tool_uses: list[ToolUse] = Field(default_factory=list)
    usage: Usage | None = None
    model: str | None = None  # message.model

    @field_validator("timestamp")
    @classmethod
    def _attach_utc_if_naive(cls, value: datetime) -> datetime:
        """Review-fix note (python-reviewer LOW, 2026-07-11): real Claude
        Code timestamps use a trailing 'Z' and pydantic already parses
        those as tz-aware UTC, but if a naive datetime string were ever
        encountered (no 'Z', no offset), leaving it naive would later
        raise TypeError the moment detectors/liveness.py subtracts it
        from an aware `now`. Attach UTC defensively rather than crash.
        """
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value


class SubagentMeta(BaseModel):
    """subagents/agent-<id>.meta.json の内容。workflow-subagent パターンは
    description/tool_use_id を持たないため Optional。
    """

    model_config = ConfigDict(extra="allow")

    agent_type: str = Field(alias="agentType")  # 必須
    description: str | None = None
    tool_use_id: str | None = Field(default=None, alias="toolUseId")
    spawn_depth: int | None = Field(default=None, alias="spawnDepth")


class ParseWarning(BaseModel):
    """型付きモデルへの変換に失敗した行の記録。処理は止めず、
    レポート出力時に "判定不能" イベントとして扱う根拠にする。
    """

    line_number: int
    raw_line_excerpt: str  # 先頭100文字程度（機密漏洩を避けるため全文は保持しない）
    reason: str
