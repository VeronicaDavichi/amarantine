#!/usr/bin/env python3
"""按 (session, ts, text) 查真正的重复原文，并去重。

## 上一版为什么没查到

`quote_id` 是摄取时生成的，重灌会生成**新的 id**，
所以「按 quote_id 去重」查不出任何重复（14049 全不同）。

同一句话真正的身份是 `(namespace, session_id, ts, text)`。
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
path = db_path_from_settings(s)
con = sqlite3.connect(path)

print("== 去重前 ==")
total = con.execute("SELECT count(*) FROM raw_quote WHERE namespace=?",
                    (NS,)).fetchone()[0]
uniq = con.execute(
    "SELECT count(*) FROM (SELECT DISTINCT session_id, ts, text "
    "FROM raw_quote WHERE namespace=?)", (NS,)).fetchone()[0]
print(f"  行数 {total}  不同 (session,ts,text) {uniq}  "
      f"**重复 {total - uniq}**")

print("\n  重复最多的 5 组：")
for row in con.execute("""
    SELECT session_id, ts, substr(text,1,40) t, count(*) c
    FROM raw_quote WHERE namespace=?
    GROUP BY session_id, ts, text HAVING c > 1
    ORDER BY c DESC LIMIT 5
""", (NS,)):
    print(f"    ×{row[3]}  {row[0]}  {str(row[1])[:19]}  {row[2]!r}")

# 每组保留 rowid 最小的一行
cur = con.execute("""
DELETE FROM raw_quote
WHERE namespace = ?
  AND rowid NOT IN (
      SELECT min(rowid) FROM raw_quote WHERE namespace = ?
      GROUP BY session_id, ts, text
  )
""", (NS, NS))
con.commit()
print(f"\n== 去重：删除 {cur.rowcount} 行 ==")

total2 = con.execute("SELECT count(*) FROM raw_quote WHERE namespace=?",
                     (NS,)).fetchone()[0]
print(f"  去重后行数 {total2}")

print("\n  按 session：")
for sid, n in con.execute(
        "SELECT session_id, count(*) FROM raw_quote WHERE namespace=? "
        "GROUP BY session_id ORDER BY count(*) DESC LIMIT 8", (NS,)):
    print(f"    {str(sid):<24}{n}")
con.close()
