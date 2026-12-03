#!/usr/bin/env python3
"""原文覆盖率：有多少原文**没有**对应的卡？（这决定评测集是否代表真实语料）

## 背景

我把 `qq-10000000001-v2` 的卡片误删过（清空时用了错的 filter），
后来只重灌了 `qq-485490399` 一个群。其余 11 个群的原文仍在 SQLite，
但**卡片没重建**。

如果评测从全部原文里抽样，样本会大量落在「没有卡」的原文上 ——
虽然 `load_pairs` 会跳过它们，但**被评测的那部分不能代表整个域**。
"""
import json
import os
import sqlite3
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import db_path_from_settings

NS = os.environ.get("MEMORY_NAMESPACE") or "qq-10000000001-v2"
s = load_settings_from_project()
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


# 1) 卡片引用到的 quote_id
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

# 2) 库里全部 quote_id，按 session 分组
con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)
rows = con.execute(
    "SELECT session_id, quote_id FROM raw_quote WHERE namespace=?",
    (NS,)).fetchall()
con.close()

total = len(rows)
all_ids = {str(q) for _, q in rows}
covered = all_ids & referenced

print(f"原文总数：{total}")
print(f"被卡引用：{len(covered)}（{len(covered)/max(1,total):.1%}）")
print(f"**无卡**：{total - len(covered)}（{(total-len(covered))/max(1,total):.1%}）")

print("\n按 session 看覆盖：")
by_sess: dict[str, list[int]] = {}
for sid, qid in rows:
    b = by_sess.setdefault(str(sid), [0, 0])
    b[0] += 1
    if str(qid) in referenced:
        b[1] += 1
for sid, (tot, cov) in sorted(by_sess.items(), key=lambda kv: -kv[1][0])[:14]:
    flag = "✓" if cov else "✗ 全部无卡"
    print(f"  {sid:<26}{cov:>5}/{tot:<5}{cov/max(1,tot):>6.1%}  {flag}")
