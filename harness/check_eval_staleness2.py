# -*- coding: utf-8 -*-
"""修评测集失效检查：`ContainsAny` 只能用于 text[]，event_id 是 text。

## 我的错误

上一版用 `{path:["event_id"], operator: ContainsAny}` 查存在的 id，
但 `event_id` 在 schema 里是 `text`（不是 `text[]`），该算子对单值属性
不生效 → 永远返回空 → 我错误地得出「60/60 全失效」。

## 正确做法

拉全量 `event_id`（1794 个）在内存里求交集。明确、无算子歧义。
"""
import os
import pathlib
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/harness")
sys.stdout.reconfigure(encoding="utf-8")

import json  # noqa: E402
import urllib.request  # noqa: E402

from eval_recall import load_pairs  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402

NS = os.environ.get("MEMORY_NAMESPACE") or "qq-10000000001-v2"
DB = pathlib.Path("/mnt/e/PycharmProjects/amarantine/back_end/data/memory.db")
s = load_settings_from_project()
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


# 1) 拉全量 event_id
alive: set[str] = set()
offset = 0
while True:
    q = ('{ Get { MemoryEvent'
         + f'(where: {{path:["namespace"], operator: Equal, '
           f'valueText: "{NS}"}}, limit: 500, offset: {offset}) '
         + "{ event_id } } }")
    d = gql(q)
    rows = ((d.get("data") or {}).get("Get") or {}).get("MemoryEvent") or []
    if not rows:
        break
    alive.update(str(r["event_id"]) for r in rows if r.get("event_id"))
    if len(rows) < 500:
        break
    offset += 500
print(f"域内实际卡片：{len(alive)}")

# 2) 评测集
pairs = load_pairs(DB, NS, 60, 7)
targets = {str(t) for p in pairs for t in p["targets"]}
print(f"评测样本 {len(pairs)} 条，不同 target {len(targets)}")
hit = targets & alive
print(f"仍存在的 target：{len(hit)}"
      f"（{len(hit)/max(1,len(targets)):.1%}）")

per = [len({str(t) for t in p["targets"]} & alive) for p in pairs]
zero = sum(1 for n in per if n == 0)
print(f"完全没有有效 target 的样本：{zero}/{len(pairs)}")

print("\n=== 判定 ===")
if zero == 0:
    print("  ✓ 评测集**有效** —— 上一版检查是算子用错，不是集失效")
elif zero / len(pairs) > 0.2:
    print(f"  ✗ 评测集失效 {zero/len(pairs):.0%}")
else:
    print(f"  部分失效 {zero/len(pairs):.1%}，可接受")
