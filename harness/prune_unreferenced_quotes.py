#!/usr/bin/env python3
"""删除没被任何卡引用的重复原文行（只在这两个群里）。

## 现状

两群每条消息现在有 2 行：
- `source='qq'`（原灌）—— **没有卡引用它**
- `source='reingest'`（重灌）—— 卡片引用的就是它

删掉前者即可去重，且不影响卡片引用。

## 安全边界

只删 `session_id IN (两群)` 且 **quote_id 不在任何卡的 raw_quote_ids 里**的行。
其它群不动（它们的卡还没重建，但那是用户明确要保留的原文）。
"""
import os
import json
import sqlite3
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import db_path_from_settings

NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
SESSIONS = ("qq-718681618", "qq-860617936")
s = load_settings_from_project()
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


# 1) 所有卡引用的 quote_id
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
print(f"卡片引用的 quote_id：{len(referenced)}")

# 2) 两群里未被引用的行
con = sqlite3.connect(db_path_from_settings(s))
rows = con.execute(
    "SELECT quote_id, source FROM raw_quote WHERE namespace=? "
    "AND session_id IN (?,?)", (NS, *SESSIONS)).fetchall()
unref = [(qid, src) for qid, src in rows if qid not in referenced]
print(f"两群行数 {len(rows)}，未被引用 {len(unref)}")

from collections import Counter  # noqa: E402
print("  按 source：", dict(Counter(src for _q, src in unref)))

if unref:
    con.executemany("DELETE FROM raw_quote WHERE namespace=? AND quote_id=?",
                    [(NS, qid) for qid, _ in unref])
    con.commit()
    print(f"  已删除 {len(unref)} 行")

total = con.execute("SELECT count(*) FROM raw_quote WHERE namespace=?",
                    (NS,)).fetchone()[0]
uniq = con.execute(
    "SELECT count(*) FROM (SELECT DISTINCT session_id, ts, text "
    "FROM raw_quote WHERE namespace=?)", (NS,)).fetchone()[0]
print(f"\n清理后：行数 {total}，不同 (session,ts,text) {uniq}，"
      f"重复 {total - uniq}")
con.close()
