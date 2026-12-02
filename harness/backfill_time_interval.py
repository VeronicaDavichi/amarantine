#!/usr/bin/env python3
"""回填图节点的秒精度时间区间（spec 073）。

## 为什么必须回填

`EventCard.date_start: date` 只有日粒度 —— 实测 3964 张卡**全部单日**，
于是子项判据的 `a.when ⊆ b.when` 完全失效（同日事件全通过）。

而 `raw_quote.ts` 有秒精度。信息本来就在，是入库时丢的。

## 做法

对每个 Event 节点：
1. 找它的 `raw_quote_ids`（从 Weaviate 卡上取）
2. 从原文取 ts 的 min / max
3. 写回图的 `time_start` / `time_end`（Neo4j datetime）
"""
import base64
import json
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import RawQuoteStore, db_path_from_settings
from memory.services.weaviate_store import COLLECTION

# namespace 从环境/参数取，**不要硬编码**。
# 这个占位符已经坑了三次（spec 073 survey、spec 075 测试、本脚本）：
# 查询打到不存在的域 → 永远返回 0 → 看起来像「数据没写进去」。
# namespace **显式传参**，不从 `.env` 猜。
#
# 踩过：`.env` 的 MEMORY_NAMESPACE 是旧域 `qq-10000000001`，
# 而活动域是 `qq-10000000001-v2` —— 猜错就打错域，`times_for` 全空，
# 报「缺时间 N 张」，看起来像时间没入库。
import argparse as _ap

_parser = _ap.ArgumentParser()
_parser.add_argument("--namespace", default="qq-10000000001-v2")
_args, _ = _parser.parse_known_args()
NS = _args.namespace
s = load_settings_from_project()
base = str(s.WEAVIATE_URL).rstrip("/")
NEO = "http://127.0.0.1:7474/db/neo4j/tx/commit"
auth = "Basic " + base64.b64encode(
    f"{s.NEO4J_USER}:{s.NEO4J_PASSWORD}".encode()).decode()


def gql(q: str) -> dict:
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=600).read())


def cy_many(statements: list[dict]) -> dict:
    req = urllib.request.Request(
        NEO, data=json.dumps({"statements": statements}).encode(),
        headers={"Content-Type": "application/json", "Authorization": auth})
    return json.loads(urllib.request.urlopen(req, timeout=600).read())


print("=== 1) 拉卡的 raw_quote_ids ===")
cards: list[dict] = []
offset = 0
while True:
    q = ('{ Get { ' + COLLECTION
         + f'(where: {{path:["namespace"], operator: Equal, '
           f'valueText: "{NS}"}}, limit: 500, offset: {offset}) '
         + '{ event_id raw_quote_ids } } }')
    d = gql(q)
    rows = ((d.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
    if not rows:
        break
    cards.extend(rows)
    if len(rows) < 500:
        break
    offset += 500
print(f"  {len(cards)} 张卡")

print("=== 2) 从原文算时间区间 ===")
store = RawQuoteStore(db_path_from_settings(s))
t0 = time.monotonic()
updates: list[dict] = []
missing = 0
for c in cards:
    qids = [str(x) for x in (c.get("raw_quote_ids") or [])]
    if not qids:
        missing += 1
        continue
    stamps = store.times_for(NS, qids)
    if not stamps:
        missing += 1
        continue
    updates.append({
        "event_id": str(c["event_id"]),
        "ts": stamps[0].isoformat(),
        "te": stamps[-1].isoformat(),
    })
print(f"  算出区间：{len(updates)} 张，缺时间：{missing} 张"
      f"（{time.monotonic()-t0:.0f}s）")

if updates:
    sample = updates[0]
    print(f"  样例：{sample['event_id']} {sample['ts']} .. {sample['te']}")

print("=== 3) 写回图（分批 200）===")
CY = """
UNWIND $rows AS r
MATCH (e:Event {namespace: $ns, event_id: r.event_id})
SET e.time_start = datetime(r.ts), e.time_end = datetime(r.te)
RETURN count(*) AS n
"""
done = 0
BATCH = 200
for i in range(0, len(updates), BATCH):
    chunk = updates[i:i + BATCH]
    resp = cy_many([{"statement": CY,
                     "parameters": {"ns": NS, "rows": chunk}}])
    if resp.get("errors"):
        print(f"  ERR: {str(resp['errors'])[:200]}")
        break
    done += len(chunk)
    if done % 1000 == 0 or done >= len(updates):
        print(f"  {done}/{len(updates)}")

print(f"\n=== 完成：{done} 张卡已写时间区间 ===")

print("\n=== 4) 验证 ===")
resp = cy_many([{
    "statement": "MATCH (e:Event {namespace:$ns}) "
                 "RETURN sum(CASE WHEN e.time_start IS NOT NULL THEN 1 ELSE 0 END) AS with_time, "
                 "count(e) AS total, "
                 "sum(CASE WHEN e.time_start = e.time_end THEN 1 ELSE 0 END) AS point",
    "parameters": {"ns": NS}}])
row = resp["results"][0]["data"][0]["row"]
print(f"  有时间区间：{row[0]}/{row[1]}")
print(f"  起止相同（单条消息）：{row[2]}（{row[2]/max(1,row[1]):.1%}）")
