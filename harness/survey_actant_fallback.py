#!/usr/bin/env python3
"""为什么 53.7% 的卡没有主宾格边？兜底能做到多少？

## 现象

```
Event 3964，有边 1837（46.3%），完全没边 2127（53.7%）
```
但样例卡的摘要里明明有「星落落」「璃家小鲸鱼」这种名字。

## 假设

`entity_names` 抽取覆盖率只有 46.3%（spec 057 的老问题）。
重建图用的是卡上的 `entity_names`，所以没抽到 = 图上没边。

## 要算

1. 2127 张空边卡里，摘要含已知人名（432 个）的有多少
2. 摘要含任意已知实体名（Person + Entity）的有多少
3. 兜底子串匹配能补上多少
"""
import os
import base64
import json
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project

# namespace 从环境/配置取（**不要硬编码占位符**）。
# `qq-10000000001-v2` 是脱敏假名，用它查询永远返回 0，
# 看起来像「数据没写进去」——这个坑犯过多次（见 spec 073/075 记录）。
NS = os.environ.get("MEMORY_NAMESPACE") or str(
    getattr(load_settings_from_project(), "MEMORY_NAMESPACE", "")) \
    or "qq-10000000001-v2"
s = load_settings_from_project()
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q: str) -> dict:
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=600).read())


# 已知名字表
with open(f"/mnt/e/PycharmProjects/amarantine/backups/persons-{NS}.json",
          encoding="utf-8") as f:
    person_doc = json.load(f)
persons = [p for p in person_doc["persons"] if len(p) >= 2]
entities = [e for e in person_doc["entities"] if len(e) >= 2]
print(f"已知：Person {len(persons)} 个 / Entity {len(entities)} 个")

# 拉所有卡
cards: list[dict] = []
offset = 0
while True:
    d = gql('{ Get { MemoryEvent(where: {path:["namespace"], operator: Equal, '
            'valueText: "' + NS + '"}, limit: 500, offset: ' + str(offset) + ') '
            '{ event_id summary entity_names } } }')
    rows = ((d.get("data") or {}).get("Get") or {}).get("MemoryEvent") or []
    if not rows:
        break
    cards.extend(rows)
    if len(rows) < 500:
        break
    offset += 500
print(f"卡片 {len(cards)} 张")

empty = [c for c in cards if not (c.get("entity_names") or [])]
print(f"entity_names 为空的卡：{len(empty)}"
      f"（{len(empty)/max(1,len(cards)):.1%}）")

# 兜底：摘要里子串匹配已知名字
def matched(text: str, names: list[str]) -> list[str]:
    t = str(text or "")
    return [n for n in names if n in t]

hit_person = hit_any = 0
samples: list[tuple[str, list[str]]] = []
for c in empty:
    sm = str(c.get("summary") or "")
    mp = matched(sm, persons)
    ma = matched(sm, entities)
    if mp:
        hit_person += 1
    if mp or ma:
        hit_any += 1
    if len(samples) < 6 and (mp or ma):
        samples.append((sm[:46], mp[:3] or ma[:3]))

print("\n=== 兜底能覆盖多少（在 2127 张空卡里）===")
print(f"  摘要含已知人名：{hit_person}"
      f"（{hit_person/max(1,len(empty)):.1%}）")
print(f"  摘要含人名或实体名：{hit_any}"
      f"（{hit_any/max(1,len(empty)):.1%}）")
print(f"  兜底后仍空：{len(empty) - hit_any}"
      f"（{(len(empty)-hit_any)/max(1,len(empty)):.1%}）")

print("\n=== 样例（摘要 → 子串匹配到的名字）===")
for sm, names in samples:
    print(f"  {sm:<48}→ {names}")

print("\n=== 结论 ===")
if hit_any / max(1, len(empty)) > 0.7:
    print(f"  ✓ 子串匹配能救 {hit_any/max(1,len(empty)):.0%} 的空卡 —— 值得做兜底")
else:
    print(f"  ⚠ 只能救 {hit_any/max(1,len(empty)):.0%} —— 主要问题在抽取质量")
    print("     需要先修抽取（spec 057 的延续）")
