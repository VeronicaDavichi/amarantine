#!/usr/bin/env python3
"""评测集是否已失效？—— 重灌后 target event_id 可能指向不存在的卡。

## 为什么要查

`harness/eval_recall.py::load_pairs` 从 raw_quote 造 query，
target = 那些原文建出的卡。重灌后卡片全部重建，event_id 变了。

如果 target 大面积指向不存在的卡，hit@k 会被系统性压低 ——
我一直在引用的 0.867 / 1.000 也就不能直接比了。
"""
import os
import pathlib
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/harness")
sys.stdout.reconfigure(encoding="utf-8")

from eval_recall import load_pairs  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402

NS = os.environ.get("MEMORY_NAMESPACE") or "qq-10000000001-v2"
DB = pathlib.Path("/mnt/e/PycharmProjects/amarantine/back_end/data/memory.db")
s = load_settings_from_project()

pairs = load_pairs(DB, NS, 60, 7)
print(f"评测样本 {len(pairs)} 条")

# 收集所有 target
targets = {str(t) for p in pairs for t in p["targets"]}
print(f"不同 target event_id：{len(targets)}")

# 查这些 id 在 Weaviate 里存在吗
import json  # noqa: E402
import urllib.request  # noqa: E402

base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


ids = list(targets)
existing: set[str] = set()
for i in range(0, len(ids), 200):
    chunk = ids[i:i + 200]
    arr = ", ".join(f'"{x}"' for x in chunk)
    q = ('{ Get { MemoryEvent(where: {operator: And, operands: ['
         f'{{path:["namespace"], operator: Equal, valueText: "{NS}"}},'
         f'{{path:["event_id"], operator: ContainsAny, '
         f'valueTextArray: [{arr}]}}]}}, limit: 500) '
         '{ event_id } } }')
    d = gql(q)
    for r in (((d.get("data") or {}).get("Get") or {})
              .get("MemoryEvent") or []):
        existing.add(str(r["event_id"]))

print(f"其中仍存在的：{len(existing)}")
missing = targets - existing
print(f"**失效的 target：{len(missing)}**（{len(missing)/max(1,len(targets)):.1%}）")

# 每条样本还剩几个有效 target
alive_per = [len({str(t) for t in p["targets"]} & existing) for p in pairs]
zero = sum(1 for n in alive_per if n == 0)
print(f"\n完全没有有效 target 的样本：{zero}/{len(pairs)}"
      f"（{zero/len(pairs):.1%}）")
print(f"平均每样本有效 target：{sum(alive_per)/len(alive_per):.2f}")

print("\n=== 判定 ===")
if zero / len(pairs) > 0.2:
    print(f"  ✗ 评测集已失效 {zero/len(pairs):.0%} —— hit@k 被系统性压低，")
    print("    之前引用的 0.867/1.000 不能与现在比，必须重建评测集")
else:
    print(f"  基本有效（仅 {zero/len(pairs):.1%} 失效）")
