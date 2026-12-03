#!/usr/bin/env python3
"""修复：把卡片引用、但被我误删的 `source='reingest'` 原文行重建出来。

## 事故链

1. 重灌用 `source="reingest"` → 同一条消息算出**新 quote_id**
   （`quote_id = sha256(namespace, source, session, ts, text)`，**source 参与哈希**）
2. 我给 `raw_quote` 去重时按 `(session, ts, text)` 保留 `min(rowid)`
   —— 保留了原灌的 `source='qq'` 行，**删掉了卡片引用的 `reingest` 行**
3. 结果：卡片 `raw_quote_ids` 全部悬空，覆盖率显示 0%

## 修法（不重跑 LLM）

被删的行内容还在（同 `(session,ts,text)` 的 `qq` 行），
按 `quote_id_for(...)` 原算法重算出 `reingest` 行的 id，
直接 INSERT 回来。纯 SQL，秒级。
"""
import os
import sqlite3
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import db_path_from_settings, quote_id_for

NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
SESSIONS = ("qq-718681618", "qq-860617936")
s = load_settings_from_project()
con = sqlite3.connect(db_path_from_settings(s))

print("== 当前按 source ==")
for row in con.execute("SELECT source, count(*) FROM raw_quote "
                       "WHERE namespace=? GROUP BY source", (NS,)):
    print(f"  {row[0]:<12}{row[1]}")

# 取这两群的现存行（应为 source='qq' 的那批）
rows = con.execute(
    "SELECT session_id, ts, text, role, created_at FROM raw_quote "
    "WHERE namespace=? AND session_id IN (?,?)",
    (NS, *SESSIONS)).fetchall()
print(f"\n两群现存原文：{len(rows)} 行")

# 已存在的 reingest id（避免重复插）
existing = {r[0] for r in con.execute(
    "SELECT quote_id FROM raw_quote WHERE namespace=?", (NS,))}

added = 0
for session_id, ts, text, role, created_at in rows:
    qid = quote_id_for(namespace=NS, source="reingest",
                       session_id=session_id, ts=ts, text=text)
    if qid in existing:
        continue
    con.execute(
        "INSERT OR IGNORE INTO raw_quote "
        "(namespace, quote_id, text, role, ts, source, session_id, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (NS, qid, text, role, ts, "reingest", session_id, created_at))
    existing.add(qid)
    added += 1
con.commit()
print(f"补建 reingest 行：{added}")

print("\n== 补建后按 source ==")
for row in con.execute("SELECT source, count(*) FROM raw_quote "
                       "WHERE namespace=? GROUP BY source", (NS,)):
    print(f"  {row[0]:<12}{row[1]}")
con.close()
