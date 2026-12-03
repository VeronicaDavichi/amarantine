"""别名证据的持久化累积（spec 080）。

## 为什么必须有这张表

用户的设计是「**反复触发才拉高置信度**」。而 harness 原来每次从零扫语料，
同一个触发在下次运行里又变成「第 1 次」——**证据永远累不起来**。

所以要把每一次触发落盘，按 `(namespace, alias, canonical, msg_id)` 去重：

- 重跑同一批语料 → 行数不变（同一条消息只算一次）
- 以后新摄取的消息带同样模式 → 计数 +1
- 计数到 2 → 才够 `uncertain`；到 5 → `probable`

## 为什么用 `msg_id` 做去重键

「触发次数」的语义是**不同的消息**，不是「跑了几次脚本」。
用 msg_id 才能保证：

```
今天跑一次 → 乌角鲨 1 次
明天重跑   → 还是 1 次（同一条消息）
下个月新消息里又被叫 → 2 次 → 升 uncertain
```

## 为什么不直接写图边

`append_alias_edges` 也会累加 `evidence_count`，但它只接受
`AliasClaim`（label 必须是 exact/probable/uncertain）。
而第 1 次触发时置信度 0.25 **低于** uncertain 的 0.4 ——
硬写进图就是把「候选」伪装成「不确定的别名」，违反用户的低置信度要求。

所以：候选留在表里，够格了才升进图。
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from memory.core.alias_from_reply import ReplyEvidence
from memory.services.sqlite_conn import open_db
from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import db_path_from_settings

logger = logging.getLogger("memory.alias_reply_store")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS alias_reply_evidence (
    namespace  TEXT NOT NULL,
    alias      TEXT NOT NULL,
    canonical  TEXT NOT NULL,
    msg_id     TEXT NOT NULL,
    ts         TEXT,
    caller     TEXT,
    quoted     TEXT,
    source     TEXT NOT NULL DEFAULT 'reply',
    created_at TEXT NOT NULL,
    PRIMARY KEY (namespace, alias, canonical, msg_id)
);
CREATE INDEX IF NOT EXISTS idx_alias_reply_pair
    ON alias_reply_evidence(namespace, alias, canonical);
"""


@dataclass(frozen=True)
class AccumulatedPair:
    """一组累积后的（别名, 本名）及其次数。"""

    alias: str
    canonical: str
    count: int


class AliasReplyStore:
    """「称呼 → 引用回应」证据的累积表。只增不改。"""

    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)
        self._ensure_schema()

    @classmethod
    def from_settings(cls):
        return cls(db_path_from_settings(load_settings_from_project()))

    def _connect(self) -> sqlite3.Connection:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = open_db(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
            # **旧表迁移**：`CREATE TABLE IF NOT EXISTS` 不会给已存在的表
            # 补新列，所以老库要单独 ALTER。
            cols = {r[1] for r in conn.execute(
                "PRAGMA table_info(alias_reply_evidence)")}
            if "source" not in cols:
                conn.execute(
                    "ALTER TABLE alias_reply_evidence"
                    " ADD COLUMN source TEXT NOT NULL DEFAULT 'reply'")

    def record(self, namespace: str, evidence: list[ReplyEvidence],
               *, now: datetime | None = None) -> int:
        """记录一批证据，返回**新增**行数。

        同一条消息（同 msg_id + 同 pair）重复记录不会增加计数 ——
        这是「反复触发」语义的基础。
        """
        if not evidence:
            return 0
        moment = (now or datetime.now(timezone.utc)).isoformat()
        added = 0
        with self._connect() as conn:
            for e in evidence:
                mid = e.msg_id or ""
                if not mid:
                    # 没有 msg_id 就无法去重 —— 宁可不记，也不要虚增计数
                    logger.debug("证据缺 msg_id，跳过: %s→%s",
                                 e.alias, e.canonical)
                    continue
                cur = conn.execute(
                    "INSERT OR IGNORE INTO alias_reply_evidence"
                    " (namespace, alias, canonical, msg_id, ts, caller,"
                    "  quoted, source, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (namespace, e.alias, e.canonical, mid, e.ts,
                     e.caller, e.quoted_text[:200],
                     getattr(e, "source", "reply"), moment),
                )
                added += cur.rowcount
        return added

    def pairs(self, namespace: str) -> list[AccumulatedPair]:
        """按次数倒序列出全部 (alias, canonical)。"""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT alias, canonical, count(*) AS n"
                " FROM alias_reply_evidence WHERE namespace=?"
                " GROUP BY alias, canonical ORDER BY n DESC",
                (namespace,)).fetchall()
        return [AccumulatedPair(r["alias"], r["canonical"], r["n"])
                for r in rows]

    def evidence_for(self, namespace: str, alias: str,
                     canonical: str) -> list[ReplyEvidence]:
        """取某一对的历史证据（用于重建 claim 与展示样本）。"""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT alias, canonical, msg_id, ts, caller, quoted, source"
                " FROM alias_reply_evidence"
                " WHERE namespace=? AND alias=? AND canonical=?"
                " ORDER BY ts",
                (namespace, alias, canonical)).fetchall()
        return [
            ReplyEvidence(
                alias=r["alias"],
                canonical=r["canonical"],
                caller=r["caller"] or "",
                quoted_text=r["quoted"] or "",
                ts=r["ts"] or "",
                source=r["source"] or "reply",
                msg_id=r["msg_id"],
            )
            for r in rows
        ]

    def total(self, namespace: str) -> int:
        with self._connect() as conn:
            return int(conn.execute(
                "SELECT count(*) FROM alias_reply_evidence WHERE namespace=?",
                (namespace,)).fetchone()[0])
