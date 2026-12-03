#!/usr/bin/env python3
"""迁移前清查：session_id / quote_id / event_id 各存在哪里、谁引用谁。

## 为什么要先清查

用户要求把身份改成 `平台-群/人标记-号`（`qq-g-485490399` / `qq-p-10000000001`）。
但：

    session_id ──参与哈希──> quote_id ──作为 anchor──> event_id

所以改 session_id 会连带改 quote_id 和 event_id。必须知道每一环
落在哪些存储，才能判断迁移代价。
"""
import os
import sqlite3
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import db_path_from_settings

NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
s = load_settings_from_project()
con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)
con.row_factory = sqlite3.Row

print("=" * 66)
print("1) SQLite 里哪些表存了 event_id / quote_id / session_id")
print("=" * 66)
tables = [r[0] for r in con.execute(
    "SELECT name FROM sqlite_master WHERE type='table'")]
for t in tables:
    cols = [r[1] for r in con.execute(f"PRAGMA table_info({t})")]
    hit = [c for c in cols
           if "event_id" in c or "quote_id" in c or "session" in c]
    if hit:
        n = con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
        print(f"  {t:<22}{n:>7} 行  列：{hit}")

print()
print("=" * 66)
print("2) raw_quote 的 session_id 现状")
print("=" * 66)
rows = con.execute(
    "SELECT session_id, source, count(*) AS n FROM raw_quote "
    "WHERE namespace=? GROUP BY session_id, source ORDER BY n DESC", (NS,)).fetchall()
for r in rows:
    mark = ""
    sid = str(r["session_id"])
    if "#w" in sid:
        mark = "  ← 带窗口后缀"
    if sid.startswith("qq-") and len(sid.split("-")) == 2:
        mark += "  ← 无 g/p 标记"
    print(f"  {sid:<26}{r['source']:<10}{r['n']:>6}{mark}")

print()
print("=" * 66)
print("3) 会话的 g/p 属性怎么判断")
print("=" * 66)
print("  QQ 群号 vs QQ 号没有共同前缀区分。可用判据：")
print("  - 群聊的原文里通常有多人前缀（不同 speaker）")
print("  - 单聊只有两个说话人")
for sid in sorted({str(r["session_id"]) for r in rows}):
    base = sid.split("#")[0]
    n = con.execute(
        "SELECT count(*) FROM raw_quote WHERE namespace=? AND session_id=?",
        (NS, sid)).fetchone()[0]
    print(f"  {sid:<26}{n:>6} 条")

con.close()
