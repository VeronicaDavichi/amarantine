#!/usr/bin/env python3
"""卡片粒度：重灌前后每张卡挂多少条原文？

## 假设

重灌用了 `--window 120`（每批 ≤120 轮）。如果一张卡覆盖 120 轮聊天，
那「某一句原文 → 这张卡」的匹配就很弱 —— 摘要写的是整批的事，
不是那一句。这会让 hit@1 从 0.867 掉到 0.425。

## 对照

重灌前：raw_quote 9112 条 / 3964 张卡 ≈ 2.3 条/卡
现在：raw_quote 11186 条 / 1799 张卡 ≈ 6.2 条/卡
"""
import json
import os
import sys
import urllib.request
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project

NS = os.environ.get("MEMORY_NAMESPACE") or "qq-10000000001-v2"
s = load_settings_from_project()
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


counts: list[int] = []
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
        counts.append(len(r.get("raw_quote_ids") or []))
    if len(rows) < 500:
        break
    offset += 500

print(f"卡片 {len(counts)} 张")
print(f"每卡原文条数：min={min(counts)} max={max(counts)} "
      f"mean={sum(counts)/len(counts):.2f}")

dist = Counter(counts)
print("\n分布（前 10）：")
for n, c in sorted(dist.items())[:10]:
    print(f"  {n} 条原文 → {c} 张卡")
big = sum(1 for n in counts if n >= 20)
print(f"\n挂 ≥20 条原文的卡：{big}（{big/len(counts):.1%}）")
print(f"挂 ≥50 条：{sum(1 for n in counts if n >= 50)}"
      f"（{sum(1 for n in counts if n >= 50)/len(counts):.1%}）")

print("\n=== 判定 ===")
mean = sum(counts) / len(counts)
if mean >= 5:
    print(f"  ⚠ 平均 {mean:.1f} 条/卡 —— 卡片粒度过粗")
    print("    「某一句原文 → 这张卡」的匹配变弱，hit@1 因此下降")
    print("    对照重灌前 ≈2.3 条/卡")
else:
    print(f"  粒度正常（{mean:.1f} 条/卡）")
