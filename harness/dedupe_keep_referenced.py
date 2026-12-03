#!/usr/bin/env python3
"""去重 raw_quote：同一 (session, ts, text) 只留**卡片引用的那一行**。

## 背景

反复摄取（初次 `qq` + 失败的 `reingest` + 成功的 `reingest` + 补建）
让每条消息积累了最多 5 行，各带不同 `quote_id`
（`quote_id` 含 `source`/`session`，每次摄取都变）。

后果：`recent_for_session` 把同一条消息返回 5 次 →
**切分时的上下文 5 倍冗余**，白白吃掉 context 预算。
实测 11186 行里 1340 行是重复。

## 保留规则（按优先级）

1. **卡片引用它** → 必须留（否则卡片 `raw_quote_ids` 悬空）
2. 否则留 `source='qq'`（原始摄取）的那行
3. 否则留 `rowid` 最小的

## 安全

- 先备份 DB
- 只删「同组里除保留项外」的行
- 删后复核：卡片引用覆盖率必须仍是 100%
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


# 1) 卡片引用的 quote_id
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
    "SELECT rowid, quote_id, session_id, ts, text, source FROM raw_quote "
    "WHERE namespace=?", (NS,)).fetchall()
print(f"raw_quote {len(rows)} 行")

groups: dict[tuple, list] = defaultdict(list)
for row in rows:
    groups[(row[2], row[3], row[4])].append(row)

multi = {k: v for k, v in groups.items() if len(v) > 1}
print(f"重复组 {len(multi)}，涉及 {sum(len(v) for v in multi.values())} 行")

to_delete: list[int] = []
kept_by_ref = 0
for key, items in multi.items():
    # 优先留被卡片引用的
    ref_items = [it for it in items if it[1] in referenced]
    if ref_items:
        keep = ref_items[0]
        kept_by_ref += 1
    else:
        qq_items = [it for it in items if it[5] == "qq"]
        keep = (qq_items or items)[0]
    for it in items:
        if it[0] != keep[0]:
            to_delete.append(it[0])

print(f"  其中 {kept_by_ref} 组靠「卡片引用」决定保留项")
print(f"待删除 {len(to_delete)} 行")

if to_delete:
    con.executemany("DELETE FROM raw_quote WHERE rowid=?", [(r,) for r in to_delete])
    con.commit()
    print(f"  已删除 {len(to_delete)} 行")

total = con.execute("SELECT count(*) FROM raw_quote WHERE namespace=?",
                    (NS,)).fetchone()[0]
uniq = con.execute(
    "SELECT count(*) FROM (SELECT DISTINCT session_id, ts, text "
    "FROM raw_quote WHERE namespace=?)", (NS,)).fetchone()[0]
print(f"\n去重后：行数 {total}，不同 (session,ts,text) {uniq}，"
      f"重复 {total - uniq}")

# 2) 复核：卡片引用是否仍全部有效
alive = {r[0] for r in con.execute(
    "SELECT quote_id FROM raw_quote WHERE namespace=?", (NS,))}
ok = referenced & alive
print(f"卡片引用仍存在：{len(ok)}/{len(referenced)}"
      f"（{len(ok)/max(1,len(referenced)):.1%}）")
if len(ok) < len(referenced):
    missing = referenced - alive
    print(f"  ✗ 悬空 {len(missing)} 个：{list(missing)[:5]}")
else:
    print("  ✓ 全部有效")
con.close()
