# -*- coding: utf-8 -*-
"""实体情感卷入强度（spec 053 第①层）：`attention` 0–1 决定「这个人/事记得多细」。

## 它是什么：情感卷入，不是亲密度

**情感激烈的都算高，不分正负** —— 极度喜欢、极度在意、极度恐慌、极度厌恶，
都该给高值。

你极度厌恶的人，你会记得他做过的每件小事；你极度恐慌的时刻，每个细节都刻着。
人类记忆的强度主要由**情绪唤醒度（arousal）**驱动，而不是效价（好/坏）。
「亲密度」只是其中偏正面的那部分，不是全部。

这条语义直接影响 `memory_attention` / `memory_remember(attention=)` 的
工具描述 —— 那些地方必须写清楚「不分正负」，否则 LLM 只会在
「用户喜欢某人」时才填，漏掉恐惧与厌恶这两类同样强的记忆信号。

## 与 `importance` 的区别（别混）

| | `importance` | `attention` |
|---|---|---|
| 挂在 | **单条记忆** | **实体**（人/事物） |
| 影响 | 排序、遗忘 | 摘要详略、遗忘保护 |
| 来源 | 打标算出来 | **人给的意愿**（或 LLM 转达用户原话） |

「小张换了工作」这件事只发生一次，但我对小张的关注是长期的 ——
所以两者不能合并（spec 053 Overview 有完整论证）。

## 为什么不存图上

图是派生层、可整张重建（ADR D2）。关注度是**人给的意愿**，
重建图不该把它丢掉。与 `entity_suppress` 同思路（也是 SQLite），
但那个模块是分词碎片的自动修复（spec 044），不是「用户屏蔽某人」的入口。

## 为什么有 `since`

它让「为什么 2026-03 的卡这么短」有据可查 —— 那时 attention 还是 0.1。
**不建完整变更历史表**：只需要「当前值 + 起始时间」就足以解释记忆分层，
完整历史是元数据管理需求，等真有人问再加。
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from memory.services.raw_quote import db_path_from_settings

logger = logging.getLogger("memory.entity_attention")

#: 三档边界（spec 053 Design）。**初始值，不是算出来的**：
#: 依据只是「默认档要让绝大多数实体落在低档」。按真实使用反馈再调。
TIER_LOW = 0.3
TIER_HIGH = 0.7

#: 三档对应的「要不要保护不被遗忘」的阈值。
#: 比 TIER_HIGH 低一点：只要明确表达了关注，就该拦一下自动清理。
PROTECT_ATTENTION = 0.5

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entity_attention (
    namespace   TEXT NOT NULL,
    name        TEXT NOT NULL,
    attention   REAL NOT NULL,
    since       TEXT NOT NULL,
    note        TEXT NOT NULL DEFAULT '',
    decided_by  TEXT NOT NULL DEFAULT 'manual',
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (namespace, name)
);
CREATE INDEX IF NOT EXISTS idx_entity_attention_ns
    ON entity_attention (namespace);
"""


@dataclass(frozen=True)
class Attention:
    """一条关注度记录。"""

    name: str
    attention: float
    since: str
    note: str = ""
    decided_by: str = "manual"


def detail_level(attention: float) -> str:
    """`attention` → 摘要详略档位。

    Returns:
        `"brief"`（一句话，现状）/ `"normal"`（两三句）/ `"rich"`（完整段落）。
    """
    try:
        v = float(attention)
    except (TypeError, ValueError):
        return "brief"
    if v >= TIER_HIGH:
        return "rich"
    if v >= TIER_LOW:
        return "normal"
    return "brief"


def db_path_for(settings) -> Path:
    return db_path_from_settings(settings)


class AttentionStore:
    """关注度存储（SQLite）。"""

    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    # ---------------------------------------------------------------- 读

    def get(self, namespace: str, name: str) -> Attention | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM entity_attention WHERE namespace=? AND name=?",
                (namespace, name),
            ).fetchone()
        return _row_to_attention(row) if row else None

    def list_all(self, namespace: str) -> list[Attention]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM entity_attention WHERE namespace=? "
                "ORDER BY attention DESC, name",
                (namespace,),
            ).fetchall()
        return [_row_to_attention(r) for r in rows]

    def max_attention(self, namespace: str, names: list[str]) -> float:
        """这些实体里最高的关注度；一个都没有时返回 0.0。

        **为什么取 max 不取平均**：只要有一个高关注对象，这条记忆就值得记细。
        副作用是「顺带提到也会写长」，spec 053 已论证接受（判断谁是主角不可靠）。

        **一次查询，不是 N 次** —— 调用方在 ingest 热路径上。
        """
        picked = [n for n in dict.fromkeys(names) if n]
        if not picked:
            return 0.0
        placeholders = ",".join("?" * len(picked))
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT MAX(attention) AS m FROM entity_attention"
                f" WHERE namespace=? AND name IN ({placeholders})",
                [namespace, *picked],
            ).fetchone()
        return float(row["m"]) if row and row["m"] is not None else 0.0

    def tier_for_names(self, namespace: str, names: list[str]) -> str:
        """这些实体整体该用哪一档（取最高关注度对应的档）。"""
        return detail_level(self.max_attention(namespace, names))

    # ---------------------------------------------------------------- 写

    def set(
        self,
        namespace: str,
        name: str,
        attention: float,
        *,
        note: str = "",
        decided_by: str = "manual",
        now: datetime | None = None,
    ) -> Attention:
        """写一条关注度（覆盖）。

        `since` 只在**值真的变了**时更新 —— 反复设同一个值是「再确认一次」，
        不该把「从何时开始关注」往前推。
        """
        v = float(attention)
        if not 0.0 <= v <= 1.0:
            raise ValueError(f"attention 必须在 [0,1]：{v}")
        clean = (name or "").strip()
        if not clean:
            raise ValueError("name 不能为空")
        moment = _now_iso(now)

        with self._connect() as conn:
            old = conn.execute(
                "SELECT attention, since FROM entity_attention"
                " WHERE namespace=? AND name=?",
                (namespace, clean),
            ).fetchone()
            since = old["since"] if (old and float(old["attention"]) == v) else moment
            conn.execute(
                "INSERT INTO entity_attention"
                " (namespace, name, attention, since, note, decided_by, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(namespace, name) DO UPDATE SET"
                "   attention=excluded.attention,"
                "   since=excluded.since,"
                "   note=excluded.note,"
                "   decided_by=excluded.decided_by,"
                "   updated_at=excluded.updated_at",
                (namespace, clean, v, since, note or "", decided_by, moment),
            )
        return Attention(name=clean, attention=v, since=since,
                         note=note or "", decided_by=decided_by)

    def delete(self, namespace: str, name: str) -> bool:
        """取消关注度（回到默认档）。返回是否真的删掉了。"""
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM entity_attention WHERE namespace=? AND name=?",
                (namespace, (name or "").strip()),
            )
            return cur.rowcount > 0


def _row_to_attention(row: sqlite3.Row) -> Attention:
    return Attention(
        name=row["name"],
        attention=float(row["attention"]),
        since=row["since"],
        note=row["note"] or "",
        decided_by=row["decided_by"] or "manual",
    )


def _now_iso(now: datetime | None = None) -> str:
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")
