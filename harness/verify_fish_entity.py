#!/usr/bin/env python3
"""【验证】鱼鱼子 / 🐟 / sleepy 到底在不在卡里？为什么卫星没建？

## 我上一轮的错误说法

> 这两个名字不出现在这个群的卡片实体里（它们是 bot 自己）

这是**概念错误**：独立运行的 bot 各自就是一个实体，
应该像人一样出现在实体里、参与关系。所以「0 条卫星」不能拿这个解释。

## 要查

1. attention 表里的名字
2. 卡片 entity_names 里到底有哪些相近的名字（鱼鱼子 / 🐟 / sleepy / 鱼鱼）
3. 图里 Person 节点有没有它们
4. 精确名字匹配为什么失败
"""
import os
import json
import sys
import urllib.request
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.entity_attention import AttentionStore, db_path_for
from memory.services.local_paths import load_settings_from_project
from memory.services.weaviate_store import COLLECTION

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


print("=" * 66)
print("1) attention 表")
print("=" * 66)
atts = AttentionStore(db_path_for(s)).list_all(NS)
for a in atts:
    print(f"  {a.name!r:<24}{a.attention}")

print()
print("=" * 66)
print("2) 卡片 entity_names 全量统计（找相近名字）")
print("=" * 66)
counter: Counter = Counter()
offset = 0
while True:
    q = ('{ Get { ' + COLLECTION
         + f'(where: {{path:["namespace"], operator: Equal, '
           f'valueText: "{NS}"}}, limit: 500, offset: {offset}) '
         + "{ event_id entity_names } } }")
    d = gql(q)
    rows = ((d.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
    if not rows:
        break
    for r in rows:
        for n in (r.get("entity_names") or []):
            counter[str(n)] += 1
    if len(rows) < 500:
        break
    offset += 500

print(f"  {len(counter)} 个不同实体名")
print("\n  含「鱼」的全部名字：")
for name, n in counter.most_common():
    if "鱼" in name:
        print(f"    {name!r:<28}{n} 张卡")

print("\n  含 sleepy / bot 的：")
for name, n in counter.most_common():
    low = name.lower()
    if "sleepy" in low or "bot" in low or "claude" in low or "克劳德" in name:
        print(f"    {name!r:<28}{n} 张卡")

print()
print("=" * 66)
print("3) 精确匹配检查")
print("=" * 66)
for probe in ("鱼鱼子", "鱼鱼子sleepy", "🐟"):
    print(f"  {probe!r:<20}卡片里出现 {counter.get(probe, 0)} 次")
