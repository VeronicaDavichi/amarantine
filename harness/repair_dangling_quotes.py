#!/usr/bin/env python3
"""修回：把被误删的、仍被卡片引用的 raw_quote 行从备份补回来。

## 我的错

`dedupe_keep_referenced.py` 假设「一组重复里只有一行被卡片引用」。
实际**多行都会被引用**（不同卡片指向不同副本）。
结果只留一行 → 1314 个卡片引用悬空。

## 修法（不替换正在使用的 DB 文件）

从备份库读出那些 quote_id 的行，`INSERT OR IGNORE` 回当前库。
不动文件，避免 admin 进程的 SQLite 连接出错。
"""
import os
import json
import sqlite3
import sys
import urllib.request
from glob import glob

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import db_path_from_settings

NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
BACKUP_DIR = "/mnt/e/PycharmProjects/amarantine/backups"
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

cur = sqlite3.connect(db_path_from_settings(s))
alive = {r[0] for r in cur.execute(
    "SELECT quote_id FROM raw_quote WHERE namespace=?", (NS,))}
missing = referenced - alive
print(f"卡片引用 {len(referenced)}，现存 {len(alive)}，悬空 {len(missing)}")
if not missing:
    print("无需修复")
    cur.close()
    sys.exit(0)

# 2) 找一个含这些行的备份
cands = sorted(glob(f"{BACKUP_DIR}/memory-before-dedupe2-*.db"))
if not cands:
    print("✗ 没有备份，无法修复")
    cur.close()
    sys.exit(1)
src_path = cands[-1]
print(f"从备份取：{src_path}")

src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
cols = "namespace, quote_id, text, role, ts, source, session_id, created_at"
added = 0
for qid in missing:
    row = src.execute(
        f"SELECT {cols} FROM raw_quote WHERE namespace=? AND quote_id=?",
        (NS, qid)).fetchone()
    if not row:
        continue
    cur.execute(
        f"INSERT OR IGNORE INTO raw_quote ({cols}) "
        "VALUES (?,?,?,?,?,?,?,?)", row)
    added += 1
cur.commit()
src.close()
print(f"补回 {added} 行")

# 3) 复核
alive2 = {r[0] for r in cur.execute(
    "SELECT quote_id FROM raw_quote WHERE namespace=?", (NS,))}
ok = referenced & alive2
print(f"卡片引用仍存在：{len(ok)}/{len(referenced)}"
      f"（{len(ok)/max(1,len(referenced)):.1%}）")

total = cur.execute("SELECT count(*) FROM raw_quote WHERE namespace=?",
                    (NS,)).fetchone()[0]
uniq = cur.execute(
    "SELECT count(*) FROM (SELECT DISTINCT session_id, ts, text "
    "FROM raw_quote WHERE namespace=?)", (NS,)).fetchone()[0]
print(f"行数 {total}，不同 (session,ts,text) {uniq}，重复 {total-uniq}")
cur.close()
