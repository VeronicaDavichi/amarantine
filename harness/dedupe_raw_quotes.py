#!/usr/bin/env python3
"""重灌是否把 raw_quote 灌重复了？

## 现象

重灌后 `raw_quote` 从 11186 → 14049（+2863 ≈ 两群的条数）。
覆盖率里 `qq-718681618` 变成 `1443/2886`（50%）—— 分母翻倍，
说明同一条原文被插了两遍（dedupe_key 换了，唯一键不同）。

## 影响

- `raw_text` 通道按原文建 BM25 索引 → 重复会虚增词频
- `_attach_raw_quotes` 会把同一句给两遍
- 覆盖率/条数指标失真

## 要怎么修

按 `(namespace, quote_id)` 去重，每个 quote_id 只留一行
（保留最早那行，`created_at` 最小）。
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
uniq = con.execute("SELECT count(DISTINCT quote_id) FROM raw_quote "
                   "WHERE namespace=?", (NS,)).fetchone()[0]
print(f"  行数 {total}，不同 quote_id {uniq}，重复 {total - uniq}")

print("\n  重复示例：")
for row in con.execute(
        "SELECT quote_id, count(*) c, group_concat(DISTINCT source) "
        "FROM raw_quote WHERE namespace=? GROUP BY quote_id "
        "HAVING c > 1 ORDER BY c DESC LIMIT 5", (NS,)):
    print(f"    {row[0]} × {row[1]}  sources={row[2]}")

# 每个 quote_id 只留 rowid 最小的那行
print("\n== 去重 ==")
cur = con.execute("""
DELETE FROM raw_quote
WHERE namespace = ?
  AND rowid NOT IN (
      SELECT min(rowid) FROM raw_quote WHERE namespace = ? GROUP BY quote_id
  )
""", (NS, NS))
con.commit()
print(f"  删除 {cur.rowcount} 行")

print("\n== 去重后 ==")
total2 = con.execute("SELECT count(*) FROM raw_quote WHERE namespace=?",
                     (NS,)).fetchone()[0]
uniq2 = con.execute("SELECT count(DISTINCT quote_id) FROM raw_quote "
                    "WHERE namespace=?", (NS,)).fetchone()[0]
print(f"  行数 {total2}，不同 quote_id {uniq2}，重复 {total2 - uniq2}")
con.close()
