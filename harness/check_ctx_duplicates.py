#!/usr/bin/env python3
"""查：上下文里为什么出现重复文本？"""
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

print("== 全库重复 (session,ts,text) ==")
rows = con.execute("""
    SELECT session_id, ts, substr(text,1,46) t, count(*) c,
           group_concat(quote_id, ',') qids
    FROM raw_quote WHERE namespace=?
    GROUP BY session_id, ts, text HAVING c > 1
    ORDER BY c DESC LIMIT 8
""", (NS,)).fetchall()
print(f"  重复组数：{len(rows)}")
for r in rows:
    print(f"    ×{r[3]}  {r[0]}  {str(r[1])[:19]}  {r[2]!r}")
    print(f"          qids={r[4]}")

total = con.execute("SELECT count(*) FROM raw_quote WHERE namespace=?",
                    (NS,)).fetchone()[0]
uniq = con.execute(
    "SELECT count(*) FROM (SELECT DISTINCT session_id, ts, text "
    "FROM raw_quote WHERE namespace=?)", (NS,)).fetchone()[0]
print(f"\n  总行 {total}，不同 (session,ts,text) {uniq}，重复 {total-uniq}")
con.close()
