#!/usr/bin/env python3
"""正确的去重：**只删「没被任何卡引用」的行**。

## 上一版错在哪

`dedupe_keep_referenced.py` 假设「一组重复里只有一行被引用」，
只保留一行 → 其余被引用行的卡片引用悬空（1314 个）。

## 正确规则

同一个 `(session, ts, text)` 组内：
- **被卡片引用的行：全部保留**（删了卡片就悬空）
- 没被引用的行：删掉

代价：如果一组里有 2 行都被引用，上下文里该消息会出现 2 次。
这是**保数据结构完整性**的选择 —— 先别动卡片，重复留一点比悬空好。

## 另外：备份必须用 sqlite3 的 backup API

`cp memory.db` 会漏掉 WAL 里的未 checkpoint 改动，
拿到的可能是**旧版本**（这次就踩了：备份里 session 还是旧格式）。
"""
import os
import json
import sqlite3
import sys
import urllib.request
from collections import defaultdict

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import db_path_from_settings

NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
s = load_settings_from_project()
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


# 1) 卡片引用
referenced: set[str] = set()
offset = 0
while True:
    q = ('{ Get { MemoryEvent'
         + f'(where: {{path:["namespace"], operator: Equal, '
           f'valueText: "{NS}"}}, limit: 500, offset: {offset}) '
         + "{ event_id raw_quote_ids } } }")
    d = gql(q)
    rows = ((d.get("data") or {}).get("Get") or {}).get("MemoryEvent") or []
    if not rows:
        break
    for r in rows:
        referenced.update(str(x) for x in (r.get("raw_quote_ids") or []))
    if len(rows) < 500:
        break
    offset += 500
print(f"卡片引用 {len(referenced)} 个 quote_id")

con = sqlite3.connect(db_path_from_settings(s))
rows = con.execute(
    "SELECT rowid, quote_id, session_id, ts, text FROM raw_quote "
    "WHERE namespace=?", (NS,)).fetchall()

groups: dict[tuple, list] = defaultdict(list)
for row in rows:
    groups[(row[2], row[3], row[4])].append(row)

to_delete: list[int] = []
kept_multi = 0
for key, items in groups.items():
    if len(items) < 2:
        continue
    ref_items = [it for it in items if it[1] in referenced]
    if len(ref_items) > 1:
        kept_multi += 1
    keep_ids = {it[1] for it in ref_items}
    if not keep_ids:
        # 一个都没被引用 → 留 rowid 最小的
        keep_ids = {items[0][1]}
    for it in items:
        if it[1] not in keep_ids:
            to_delete.append(it[0])

print(f"重复组 {sum(1 for v in groups.values() if len(v) > 1)}，"
      f"其中「多行都被引用」的 {kept_multi} 组")
print(f"待删除（未被引用）{len(to_delete)} 行")

if to_delete:
    con.executemany("DELETE FROM raw_quote WHERE rowid=?",
                    [(r,) for r in to_delete])
    con.commit()
    print(f"  已删除 {len(to_delete)} 行")

# 2) 复核：引用完整 + 重复情况
alive = {r[0] for r in con.execute(
    "SELECT quote_id FROM raw_quote WHERE namespace=?", (NS,))}
ok = referenced & alive
print(f"\n卡片引用仍存在：{len(ok)}/{len(referenced)}"
      f"（{len(ok)/max(1,len(referenced)):.1%}）")

total = con.execute("SELECT count(*) FROM raw_quote WHERE namespace=?",
                    (NS,)).fetchone()[0]
uniq = con.execute(
    "SELECT count(*) FROM (SELECT DISTINCT session_id, ts, text "
    "FROM raw_quote WHERE namespace=?)", (NS,)).fetchone()[0]
print(f"行数 {total}，不同 (session,ts,text) {uniq}，"
      f"残余重复 {total-uniq}")
con.close()
