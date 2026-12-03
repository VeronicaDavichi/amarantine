"""spec 079 修正：会话类型**用源数据的权威标记**，不靠启发式猜。

## 用户的指正

> 我有问题，mcp-qq 上没有群和人的区别么？snowluma 是有的

**有。** 三层来源：
1. 能力层：`query_messages(chat="group" | "c2c")`
2. 消息层：群消息带 `groupQq`
3. 库层：`group_info.db` 的 `group_list`（106 个群，离线可读）

我原来用「发言人数 ≥3 或群特征词」推断 —— **实测错了一个**：
`758463179` 是群（在 group_list 里），1 个发言人、无群特征，被我判成单聊。

根因：导出管线 `toCorpus()` 只写 `cid/title/messages/_roster`，**类型丢了**。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "harness"))

from classify_session_kind import (  # noqa: E402
    GROUP_CODE_COLUMN,
    authoritative_group_codes,
    kind_of,
)


# ---------------------------------------------------------------- 权威优先


def test_authoritative_wins_over_heuristic() -> None:
    """**核心**：在群列表里就是群 —— 哪怕发言人数只有 1、没有群特征。

    这正是我判错的那个（758463179）。
    """
    kind, why = kind_of("758463179", group_codes={"758463179"},
                        speakers=1, has_group_marker=False)
    assert kind == "g"
    assert why == "权威群列表"


def test_not_in_list_with_heuristic() -> None:
    """不在群列表、但有 3+ 发言人 → 仍判群（群列表可能不全）。"""
    kind, why = kind_of("999", group_codes=set(), speakers=5)
    assert kind == "g"
    assert "启发式" in why


def test_not_in_list_no_evidence_private() -> None:
    kind, why = kind_of("999", group_codes=set(), speakers=1,
                        has_group_marker=False)
    assert kind == "p"
    assert "启发式" in why


def test_group_marker_counts() -> None:
    kind, _ = kind_of("999", group_codes=set(), speakers=1,
                      has_group_marker=True)
    assert kind == "g"


def test_empty_authoritative_falls_back() -> None:
    """读不到权威列表时不能报错，退回启发式。"""
    kind, why = kind_of("1", group_codes=set(), speakers=1,
                        has_group_marker=True)
    assert kind == "g"
    assert "启发式" in why


# ---------------------------------------------------------------- 读库


def test_group_code_column_is_numeric_string() -> None:
    """NTQQ 里群号列名是数字 `60001`，查询必须加引号。

    `SELECT 60001` 会被当数值字面量，返回一列 60001 而不是群号（踩过）。
    """
    assert GROUP_CODE_COLUMN == "60001"
    assert GROUP_CODE_COLUMN.isdigit()


def test_authoritative_returns_set_or_empty() -> None:
    """读不到时返回空集合（不抛异常）—— 调用方自己决定要不要回退。"""
    got = authoritative_group_codes("/nonexistent/path")
    assert isinstance(got, set)
    assert got == set()


# ---------------------------------------------------------------- 导出管线


def test_export_records_chat_kind() -> None:
    """`toCorpus` 必须把 chat 类型写进产物。"""
    p = Path(__file__).resolve().parents[2] / "harness" / "export_qq.mjs"
    src = p.read_text(encoding="utf-8")
    assert "function toCorpus(messages, { cid, title, chat })" in src
    assert "chat: chat ?? null" in src


def test_all_tocorpus_calls_pass_chat() -> None:
    """所有 `toCorpus(...)` 调用都要传 chat（含 c2c 分支）。"""
    p = Path(__file__).resolve().parents[2] / "harness" / "export_qq.mjs"
    src = p.read_text(encoding="utf-8")
    # 三个数据调用点（定义处不含 "toCorpus(messages, {" 形式）
    assert src.count('chat: "group"') >= 2
    assert 'chat: args.c2c ? "c2c" : "group"' in src


def test_seed_qq_uses_authoritative() -> None:
    """`seed_qq` 必须优先用「语料 chat 字段 / 权威群列表」，而不是纯启发式。"""
    p = Path(__file__).resolve().parents[2] / "harness" / "seed_qq.py"
    src = p.read_text(encoding="utf-8")
    assert "authoritative_group_codes" in src
    assert "session_identity(" in src
    assert 'data.get("chat")' in src
    # 回退启发式时必须告警，不能静默猜
    assert "无 chat 字段、也不在群列表" in src
