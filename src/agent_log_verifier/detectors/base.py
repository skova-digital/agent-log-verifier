"""Common detector interface (Detector / Finding / DetectorRegistry).

Design doc reference: 2026-07-11_agent-log-verifier_spec_desktop.md
section 3-1. The design doc's Finding class used an intentionally
simplified `BaseModel := __import__("pydantic").BaseModel` sketch and
explicitly notes (footnote after the code block) that real implementation
should just `from pydantic import BaseModel` normally -- done below.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from agent_log_verifier.models.events import NormalizedEvent


class Severity(str, Enum):
    INFO = "info"  # 遵守・正常（レポートのサマリー行のみに使う）
    WARNING = "warning"  # 逸脱疑い（3値のうち「逸脱疑い」に対応）
    CRITICAL = "critical"  # 逸脱確定に近い強い疑い（v0.1では未使用）


class Finding(BaseModel):
    """検出器が出力する1件の所見。全検出器で共通のフォーマット。"""

    model_config = ConfigDict(extra="allow")

    rule_id: str  # 例: "COMPLIANCE-001", "LIVENESS-001"
    severity: Severity
    message: str  # 人間可読な説明（日本語）
    evidence_event_uuids: list[str] = Field(default_factory=list)
    judgement: Optional[str] = None  # "遵守"/"逸脱疑い"/"判定不能"


class Detector(ABC):
    """全検出器（ComplianceDetector / LoopDetector / LivenessDetector）が
    実装する共通インターフェース。企画書4-1章「検出器プラグイン層」に対応。
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """検出器の識別名（例: "compliance", "liveness"）。
        CLI の --detector オプションに対応。
        """
        ...

    @abstractmethod
    def run(self, events: list[NormalizedEvent], *, order_prompt: Optional[str] = None) -> list[Finding]:
        """イベント列を受け取り、Finding のリストを返す。
        order_prompt: 発注文全文（指示遵守検証で使用。他の検出器は None のまま無視してよい）。
        副作用（ファイル書き込み等）を持たない純粋関数的な実装にする（テスト容易性のため）。
        """
        ...


class DetectorRegistry:
    """検出器の登録・実行フローを一元管理する。
    cli.py はこのレジストリ経由で検出器を呼び出し、個別 import を持たない。
    """

    def __init__(self) -> None:
        self._detectors: dict[str, Detector] = {}

    def register(self, detector: Detector) -> None:
        self._detectors[detector.name] = detector

    def run_all(
        self, events: list[NormalizedEvent], *, order_prompt: Optional[str] = None
    ) -> dict[str, list[Finding]]:
        """登録済み全検出器を実行し、検出器名をキーにした結果辞書を返す。"""
        return {name: d.run(events, order_prompt=order_prompt) for name, d in self._detectors.items()}
