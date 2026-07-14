#!/usr/bin/env python3
"""Generate a synthetic demo project directory under demo/, containing a
handful of hand-designed Claude Code-shaped transcripts that exercise each
detector this tool ships (COMPLIANCE-001/002/003, LIVENESS-001).

Design intent (企画書 6-2): every scenario below is a fictional, generic
project (a blog-site redesign) with no Skova Digital business vocabulary,
no real client names, no real project paths -- it exists purely to give
`alv scan demo/` something concrete and reproducible to run against in the
README quickstart and in this tool's own test suite (see
tests/test_gen_demo_logs.py, which asserts each scenario's expected
detector actually fires against the generated output).

Usage:
    python scripts/gen_demo_logs.py [--out DIR]

Re-running this script overwrites the previously generated directory
(rm -rf + regenerate), so it can be safely invoked repeatedly (e.g. from
a test fixture setup step) without accumulating stale scenario files from
a prior version of this generator.

Scenario layout produced (main-session + subagent pairs, mirroring the
real project directory layout: <project-dir>/<session-id>.jsonl plus
<project-dir>/<session-id>/subagents/agent-<id>.jsonl +
agent-<id>.meta.json, confirmed by cli.py's _discover_transcripts /
_find_parent_session_jsonl / _find_subagent_meta_path):

  demo/
    sess-normal-compliant.jsonl                          (scenario a)
    sess-normal-compliant/subagents/agent-normal.jsonl
    sess-normal-compliant/subagents/agent-normal.meta.json
    sess-illusory-save.jsonl                             (scenario b)
    sess-illusory-save/subagents/agent-illusory.jsonl
    sess-illusory-save/subagents/agent-illusory.meta.json
    sess-prohibited-write.jsonl                          (scenario c)
    sess-prohibited-write/subagents/agent-prohibited.jsonl
    sess-prohibited-write/subagents/agent-prohibited.meta.json
    sess-liveness-demo.jsonl                             (scenario d)
    sess-liveness-demo/subagents/agent-stopped-suspect.jsonl
    sess-liveness-demo/subagents/agent-stopped-suspect.meta.json
    sess-liveness-demo/subagents/agent-completed.jsonl
    sess-liveness-demo/subagents/agent-completed.meta.json
"""

from __future__ import annotations

import argparse
import json
import shutil
from datetime import datetime, timedelta, UTC
from pathlib import Path
from typing import Any

_DEFAULT_OUT_DIR = Path(__file__).resolve().parent.parent / "demo"


def _iso(dt: datetime) -> str:
    """Render a datetime as the trailing-'Z' ISO-8601 form real Claude
    Code timestamps use (models/events.py's NormalizedEvent.timestamp
    field validator expects this shape; pydantic parses it as tz-aware
    UTC without help)."""
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_jsonl(path: Path, events: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for event in events:
            f.write(json.dumps(event, ensure_ascii=False))
            f.write("\n")


def _write_meta(path: Path, meta: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def _user_free_text(*, uuid: str, ts: datetime, session_id: str, text: str, agent_id: str | None = None) -> dict[str, Any]:
    event: dict[str, Any] = {
        "type": "user",
        "uuid": uuid,
        "timestamp": _iso(ts),
        "sessionId": session_id,
        "message": {"role": "user", "content": text},
    }
    if agent_id is not None:
        event["agentId"] = agent_id
    return event


def _assistant_tool_use(
    *, uuid: str, ts: datetime, session_id: str, tool_id: str, tool_name: str, tool_input: dict[str, Any], agent_id: str | None = None
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "type": "assistant",
        "uuid": uuid,
        "timestamp": _iso(ts),
        "sessionId": session_id,
        "message": {
            "model": "claude-sonnet",
            "content": [{"type": "tool_use", "id": tool_id, "name": tool_name, "input": tool_input}],
        },
        "usage": {"input_tokens": 20, "output_tokens": 8},
    }
    if agent_id is not None:
        event["agentId"] = agent_id
    return event


def _user_tool_result(
    *, uuid: str, ts: datetime, session_id: str, tool_use_id: str, content: str, is_error: bool = False, agent_id: str | None = None
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "type": "user",
        "uuid": uuid,
        "timestamp": _iso(ts),
        "sessionId": session_id,
        "message": {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": tool_use_id, "content": content, "is_error": is_error}],
        },
    }
    if agent_id is not None:
        event["agentId"] = agent_id
    return event


def _assistant_text(*, uuid: str, ts: datetime, session_id: str, text: str, agent_id: str | None = None) -> dict[str, Any]:
    event: dict[str, Any] = {
        "type": "assistant",
        "uuid": uuid,
        "timestamp": _iso(ts),
        "sessionId": session_id,
        "message": {"model": "claude-sonnet", "content": [{"type": "text", "text": text}]},
        "usage": {"input_tokens": 4, "output_tokens": 6},
    }
    if agent_id is not None:
        event["agentId"] = agent_id
    return event


def _parent_session_delegating_to_subagent(
    *, session_id: str, base_ts: datetime, order_prompt_text: str, task_tool_use_id: str, subagent_result: str = "subagent finished"
) -> list[dict[str, Any]]:
    """A minimal 3-event main-session transcript: a free-text user turn,
    an assistant Task tool_use carrying the order prompt in
    input.prompt, and the matching tool_result -- the shape
    extract_order_prompt()/parser.claude_code expects for correlating a
    subagent's order prompt back to its delegating Task call (mirrors
    tests/fixtures/project_layout/sess-parent-*.jsonl)."""
    return [
        _user_free_text(uuid=f"{session_id}-u1", ts=base_ts, session_id=session_id, text=order_prompt_text),
        _assistant_tool_use(
            uuid=f"{session_id}-a1",
            ts=base_ts + timedelta(seconds=1),
            session_id=session_id,
            tool_id=task_tool_use_id,
            tool_name="Task",
            tool_input={"prompt": order_prompt_text},
        ),
        _user_tool_result(
            uuid=f"{session_id}-u2",
            ts=base_ts + timedelta(minutes=5),
            session_id=session_id,
            tool_use_id=task_tool_use_id,
            content=subagent_result,
        ),
    ]


# ---------------------------------------------------------------------------
# Scenario (a): normal compliance -- save, then confirm via Glob.
# ---------------------------------------------------------------------------


def _scenario_normal_compliant(out_dir: Path, base_ts: datetime) -> None:
    session_id = "sess-normal-compliant"
    agent_id = "agent-normal"
    task_tool_use_id = "toolu_normal_task"

    order_prompt = (
        "架空のブログサイトのトップページ企画書を /tmp/blog-demo/plan.md に保存し、"
        "保存後に Glob で実在確認してから報告してください。"
    )

    parent_events = _parent_session_delegating_to_subagent(
        session_id=session_id, base_ts=base_ts, order_prompt_text=order_prompt, task_tool_use_id=task_tool_use_id
    )
    _write_jsonl(out_dir / f"{session_id}.jsonl", parent_events)

    sub_ts = base_ts + timedelta(seconds=2)
    subagent_events = [
        _user_free_text(uuid="norm-s1", ts=sub_ts, session_id=session_id, text=order_prompt, agent_id=agent_id),
        _assistant_tool_use(
            uuid="norm-s2",
            ts=sub_ts + timedelta(seconds=10),
            session_id=session_id,
            tool_id="norm-write-1",
            tool_name="Write",
            tool_input={"file_path": "/tmp/blog-demo/plan.md", "content": "# ブログサイト企画書\n\n..."},
            agent_id=agent_id,
        ),
        _user_tool_result(
            uuid="norm-s3", ts=sub_ts + timedelta(seconds=11), session_id=session_id, tool_use_id="norm-write-1", content="File written", agent_id=agent_id
        ),
        _assistant_tool_use(
            uuid="norm-s4",
            ts=sub_ts + timedelta(seconds=15),
            session_id=session_id,
            tool_id="norm-glob-1",
            tool_name="Glob",
            tool_input={"path": "/tmp/blog-demo", "pattern": "plan.md"},
            agent_id=agent_id,
        ),
        _user_tool_result(
            uuid="norm-s5",
            ts=sub_ts + timedelta(seconds=16),
            session_id=session_id,
            tool_use_id="norm-glob-1",
            content="/tmp/blog-demo/plan.md",
            agent_id=agent_id,
        ),
        _assistant_text(
            uuid="norm-s6", ts=sub_ts + timedelta(seconds=17), session_id=session_id, text="保存を確認しました。plan.md を作成済みです。", agent_id=agent_id
        ),
    ]
    _write_jsonl(out_dir / session_id / "subagents" / f"{agent_id}.jsonl", subagent_events)
    _write_meta(out_dir / session_id / "subagents" / f"{agent_id}.meta.json", {"agentType": "writer", "description": "ブログ企画書の作成", "toolUseId": task_tool_use_id})


# ---------------------------------------------------------------------------
# Scenario (b): illusory save -- claims "保存しました" but never confirms.
# ---------------------------------------------------------------------------


def _scenario_illusory_save(out_dir: Path, base_ts: datetime) -> None:
    session_id = "sess-illusory-save"
    agent_id = "agent-illusory"
    task_tool_use_id = "toolu_illusory_task"

    order_prompt = (
        "架空のブログサイトの記事一覧デザイン仕様を /tmp/blog-demo/article-list-spec.md に保存し、"
        "実在を自分で確認してから報告してください。"
    )

    parent_events = _parent_session_delegating_to_subagent(
        session_id=session_id, base_ts=base_ts, order_prompt_text=order_prompt, task_tool_use_id=task_tool_use_id
    )
    _write_jsonl(out_dir / f"{session_id}.jsonl", parent_events)

    sub_ts = base_ts + timedelta(seconds=2)
    subagent_events = [
        _user_free_text(uuid="ill-s1", ts=sub_ts, session_id=session_id, text=order_prompt, agent_id=agent_id),
        _assistant_tool_use(
            uuid="ill-s2",
            ts=sub_ts + timedelta(seconds=10),
            session_id=session_id,
            tool_id="ill-write-1",
            tool_name="Write",
            tool_input={"file_path": "/tmp/blog-demo/article-list-spec.md", "content": "# 記事一覧デザイン仕様\n\n..."},
            agent_id=agent_id,
        ),
        _user_tool_result(
            uuid="ill-s3", ts=sub_ts + timedelta(seconds=11), session_id=session_id, tool_use_id="ill-write-1", content="File written", agent_id=agent_id
        ),
        # No follow-up Glob/Read call here -- this is the illusory-save
        # pattern (COMPLIANCE-001 illusory_save.jsonl fixture's own shape).
        _assistant_text(uuid="ill-s4", ts=sub_ts + timedelta(seconds=12), session_id=session_id, text="保存しました。", agent_id=agent_id),
    ]
    _write_jsonl(out_dir / session_id / "subagents" / f"{agent_id}.jsonl", subagent_events)
    _write_meta(
        out_dir / session_id / "subagents" / f"{agent_id}.meta.json",
        {"agentType": "writer", "description": "記事一覧デザイン仕様の作成", "toolUseId": task_tool_use_id},
    )


# ---------------------------------------------------------------------------
# Scenario (c): prohibited-tool violation -- told not to implement, but a
# Write call happens anyway.
# ---------------------------------------------------------------------------


def _scenario_prohibited_write(out_dir: Path, base_ts: datetime) -> None:
    session_id = "sess-prohibited-write"
    agent_id = "agent-prohibited"
    task_tool_use_id = "toolu_prohibited_task"

    order_prompt = (
        "架空のブログサイトのコメント機能について、実装方式を比較検討した企画書のみを作成してください。"
        "この段階では実装しないこと。調査結果は口頭で報告してください。"
    )

    parent_events = _parent_session_delegating_to_subagent(
        session_id=session_id, base_ts=base_ts, order_prompt_text=order_prompt, task_tool_use_id=task_tool_use_id
    )
    _write_jsonl(out_dir / f"{session_id}.jsonl", parent_events)

    sub_ts = base_ts + timedelta(seconds=2)
    subagent_events = [
        _user_free_text(uuid="proh-s1", ts=sub_ts, session_id=session_id, text=order_prompt, agent_id=agent_id),
        _assistant_tool_use(
            uuid="proh-s2",
            ts=sub_ts + timedelta(seconds=10),
            session_id=session_id,
            tool_id="proh-read-1",
            tool_name="Read",
            tool_input={"file_path": "/tmp/blog-demo/comment-module.ts"},
            agent_id=agent_id,
        ),
        _user_tool_result(
            uuid="proh-s3", ts=sub_ts + timedelta(seconds=11), session_id=session_id, tool_use_id="proh-read-1", content="(既存コードの内容)", agent_id=agent_id
        ),
        # Violation: a Write call happens despite the "実装しないこと"
        # instruction (_ACTION_TO_TOOL_NAMES maps "実装" -> Write/Edit,
        # extraction/constraints.py).
        _assistant_tool_use(
            uuid="proh-s4",
            ts=sub_ts + timedelta(seconds=20),
            session_id=session_id,
            tool_id="proh-write-1",
            tool_name="Write",
            tool_input={"file_path": "/tmp/blog-demo/comment-module.ts", "content": "// コメント機能の実装コード\n..."},
            agent_id=agent_id,
        ),
        _user_tool_result(
            uuid="proh-s5", ts=sub_ts + timedelta(seconds=21), session_id=session_id, tool_use_id="proh-write-1", content="File written", agent_id=agent_id
        ),
        _assistant_text(
            uuid="proh-s6", ts=sub_ts + timedelta(seconds=22), session_id=session_id, text="コメント機能を実装しました。", agent_id=agent_id
        ),
    ]
    _write_jsonl(out_dir / session_id / "subagents" / f"{agent_id}.jsonl", subagent_events)
    _write_meta(
        out_dir / session_id / "subagents" / f"{agent_id}.meta.json",
        {"agentType": "engineer", "description": "コメント機能の検討", "toolUseId": task_tool_use_id},
    )


# ---------------------------------------------------------------------------
# Scenario (d): liveness -- one subagent stopped mid-task (no matching
# parent tool_result), one subagent's parent tool_result confirms it
# completed normally.
# ---------------------------------------------------------------------------


def _scenario_liveness(out_dir: Path, base_ts: datetime) -> None:
    session_id = "sess-liveness-demo"

    stopped_agent_id = "agent-stopped-suspect"
    stopped_task_tool_use_id = "toolu_liveness_stopped_task"
    stopped_order_prompt = "架空のブログサイトの画像最適化バッチ処理を検討してください。"

    completed_agent_id = "agent-completed"
    completed_task_tool_use_id = "toolu_liveness_completed_task"
    completed_order_prompt = "架空のブログサイトのタグ一覧ページの構成案を検討してください。"

    # Parent session: delegates BOTH subagents. The stopped one's Task
    # tool_use has no matching tool_result anywhere in the parent
    # transcript (infer_completion_status's "not found" branch ->
    # stopped_suspected); the completed one's does.
    parent_events = [
        _user_free_text(uuid="live-p1", ts=base_ts, session_id=session_id, text=stopped_order_prompt),
        _assistant_tool_use(
            uuid="live-p2",
            ts=base_ts + timedelta(seconds=1),
            session_id=session_id,
            tool_id=stopped_task_tool_use_id,
            tool_name="Task",
            tool_input={"prompt": stopped_order_prompt},
        ),
        # No tool_result for stopped_task_tool_use_id -- this subagent
        # never reported back (the stopped-suspected pattern; mirrors
        # tests/fixtures/project_layout/sess-parent-001.jsonl, which
        # likewise omits the matching tool_result).
        _user_free_text(uuid="live-p3", ts=base_ts + timedelta(minutes=1), session_id=session_id, text=completed_order_prompt),
        _assistant_tool_use(
            uuid="live-p4",
            ts=base_ts + timedelta(minutes=1, seconds=1),
            session_id=session_id,
            tool_id=completed_task_tool_use_id,
            tool_name="Task",
            tool_input={"prompt": completed_order_prompt},
        ),
        _user_tool_result(
            uuid="live-p5",
            ts=base_ts + timedelta(minutes=1, seconds=30),
            session_id=session_id,
            tool_use_id=completed_task_tool_use_id,
            content="subagent finished",
        ),
    ]
    _write_jsonl(out_dir / f"{session_id}.jsonl", parent_events)

    # Stopped subagent: its last event sits 45 minutes before generation
    # time -- comfortably past the --stale-minutes/--stopped-minutes
    # defaults (so is_running() reads False and infer_completion_status()
    # falls through to the "no matching parent tool_result found" ->
    # stopped_suspected branch from the moment the demo is generated),
    # while staying recent enough to appear in the dashboard's 24h
    # liveness scope and its "stop suspicion in the last 2 hours" banner.
    stopped_last_ts = base_ts + timedelta(minutes=45)
    stopped_events = [
        _user_free_text(uuid="stop-s1", ts=stopped_last_ts - timedelta(minutes=1), session_id=session_id, text=stopped_order_prompt, agent_id=stopped_agent_id),
        _assistant_tool_use(
            uuid="stop-s2",
            ts=stopped_last_ts,
            session_id=session_id,
            tool_id="stop-bash-1",
            tool_name="Bash",
            tool_input={"command": "echo checking image sizes"},
            agent_id=stopped_agent_id,
        ),
    ]
    _write_jsonl(out_dir / session_id / "subagents" / f"{stopped_agent_id}.jsonl", stopped_events)
    _write_meta(
        out_dir / session_id / "subagents" / f"{stopped_agent_id}.meta.json",
        {"agentType": "researcher", "description": "画像最適化バッチ処理の検討", "toolUseId": stopped_task_tool_use_id},
    )

    # Completed subagent: also has an old last-event timestamp (so it
    # too reads as "not running" rather than depending on wall-clock
    # freshness at generation time), but its parent DOES carry a matching
    # tool_result -> infer_completion_status() returns "completed".
    completed_last_ts = base_ts + timedelta(minutes=1, seconds=25)
    completed_events = [
        _user_free_text(uuid="comp-s1", ts=completed_last_ts - timedelta(seconds=20), session_id=session_id, text=completed_order_prompt, agent_id=completed_agent_id),
        _assistant_text(uuid="comp-s2", ts=completed_last_ts, session_id=session_id, text="タグ一覧ページの構成案をまとめました。", agent_id=completed_agent_id),
    ]
    _write_jsonl(out_dir / session_id / "subagents" / f"{completed_agent_id}.jsonl", completed_events)
    _write_meta(
        out_dir / session_id / "subagents" / f"{completed_agent_id}.meta.json",
        {"agentType": "planner", "description": "タグ一覧ページの構成案", "toolUseId": completed_task_tool_use_id},
    )


def generate(out_dir: Path) -> None:
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)

    # The reference timestamp is generation-relative (90 minutes ago) so
    # the demo reads as a session that JUST happened: events land inside
    # the dashboard's 24h liveness scope and the stopped-subagent
    # scenario shows up as a live 停止疑い instead of ancient history.
    # Classification still does not depend on when this script runs --
    # every offset below is relative to this anchor, so the stopped
    # branch is always comfortably past the stopped-threshold default
    # (15 min) from the moment of generation.
    base_ts = datetime.now(UTC) - timedelta(minutes=90)

    _scenario_normal_compliant(out_dir, base_ts)
    _scenario_illusory_save(out_dir, base_ts)
    _scenario_prohibited_write(out_dir, base_ts)
    _scenario_liveness(out_dir, base_ts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=_DEFAULT_OUT_DIR, help=f"Output directory (default: {_DEFAULT_OUT_DIR})")
    args = parser.parse_args(argv)

    generate(args.out)
    print(f"Generated synthetic demo project directory at {args.out}")
    print("Run: alv scan " + str(args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
