# -*- coding: utf-8 -*-
"""实体屏蔽（spec 062）：让某人不再出现在**召回结果**里。

## 语义：检索时过滤，不是删历史

用户要的是「别再拿他的事来烦我」，不是「把他说过的话抹掉」。

| | `forget` | **屏蔽（本模块）** |
|---|---|---|
| 事实层 | 软删，不再可用 | **完整保留** |
| 检索 | 不再出现 | 过滤掉 |
| 可逆 | 可以 revive | **解除后立刻回来** |
| 粒度 | 单条 `event_id` | 整个实体 |

历史是事实，不该删。用户不想看到，只是**不要出现在结果里**。

## 为什么不能复用 `entity_suppress`

那个的语义是「这不是一个独立实体」（分词碎片，spec 044），
与「用户不想看到这个人」是两件事。混用会让 `auto_entity_repair`
的判定链被污染 —— 它会以为被屏蔽的名字是「碎片」，然后尝试合并到某个 Person。

## 与 `attention` 的区别

`attention=0` 只是默认档（低档摘要），**照样被召回**。
想让人消失必须显式屏蔽。
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from memory.services.raw_quote import db_path_from_settings

logger = logging.getLogger("memory.entity_block")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entity_block (
    namespace   TEXT NOT NULL,
    name        TEXT NOT NULL,
    reason      TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    PRIMARY KEY (namespace, name)
);
CREATE INDEX IF NOT EXISTS idx_entity_block_ns ON entity_block (namespace);
"""


@dataclass(frozen=True)
class Blocked:
    name: str
    reason: str = ""
    created_at: str = ""


class BlockStore:
    """屏蔽名单（SQLite，按 namespace 隔离）。"""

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

    def add(self, namespace: str, name: str, *, reason: str = "",
            now: datetime | None = None) -> Blocked:
        clean = (name or "").strip()
        if not clean:
            raise ValueError("name 不能为空")
        moment = _now_iso(now)
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO entity_block (namespace, name, reason, created_at)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT(namespace, name) DO UPDATE SET"
                "   reason=excluded.reason",
                (namespace, clean, reason or "", moment),
            )
            row = conn.execute(
                "SELECT * FROM entity_block WHERE namespace=? AND name=?",
                (namespace, clean),
            ).fetchone()
        return _to_blocked(row)

    def remove(self, namespace: str, name: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM entity_block WHERE namespace=? AND name=?",
                (namespace, (name or "").strip()),
            )
            return cur.rowcount > 0

    def list_all(self, namespace: str) -> list[Blocked]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM entity_block WHERE namespace=? ORDER BY name",
                (namespace,),
            ).fetchall()
        return [_to_blocked(r) for r in rows]

    def names(self, namespace: str) -> set[str]:
        """被屏蔽的名字集合。失败返回空集 —— 绝不阻断召回。"""
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT name FROM entity_block WHERE namespace=?",
                    (namespace,),
                ).fetchall()
            return {str(r["name"]) for r in rows}
        except Exception as exc:  # noqa: BLE001 - 屏蔽是增强，不能拖垮召回
            logger.warning("读屏蔽表失败（忽略）: %s", exc)
            return set()


def _to_blocked(row: sqlite3.Row) -> Blocked:
    return Blocked(name=row["name"], reason=row["reason"] or "",
                   created_at=row["created_at"])


def _now_iso(now: datetime | None = None) -> str:
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def store_for(settings) -> BlockStore:
    return BlockStore(db_path_from_settings(settings))


def blocked_names(namespace: str, settings) -> set[str]:
    """便捷入口：拿被屏蔽的名字集合（**任何失败都返回空集**）。

    `store_for()` 自己也可能抛（建表失败、路径算不出来），
    所以保护要包住整个链路 —— 只包 `names()` 会漏掉前者。
    屏蔽是增强项，不能因为读不到屏蔽表就让召回整体失败。
    """
    try:
        return store_for(settings).names(namespace)
    except Exception as exc:  # noqa: BLE001 - 增强项，绝不阻断召回
        logger.warning("取屏蔽名单失败（按未屏蔽处理）: %s", exc)
        return set()
