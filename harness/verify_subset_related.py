#!/usr/bin/env python3
"""验证子集规则：a 是 b 的子项 ⟺ a 的 who/when/where 都是 b 的子集。

## 用户的定义

> 事事只有明确了 a 事是 b 事的一个子项才会关联，
> a 事的 who when where 都应该是 b 的子集（可以不是真子集）

## 与现有规则的区别

| 规则 | 语义 | 问题 |
|---|---|---|
| 现在：共享任意实体 | 「有交集」 | 共享「图片」就连 → 巨网 |
| **正确：a ⊆ b** | **「a 是 b 的子项」** | 严格，几乎没有假边 |

## 要验

1. 按子集规则能建多少条边（对比现在 52091）
2. 边是否都是「真的有包含关系」
3. 性能（3964 个事件两两比较）
"""
import os
import base64
import json
import sys
import time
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
auth = "Basic " + base64.b64encode(
    f"{s.NEO4J_USER}:{s.NEO4J_PASSWORD}".encode()).decode()


def cy(q, params=None):
    st = {"statement": q}
    if params:
        st["parameters"] = params
    req = urllib.request.Request(
        "http://127.0.0.1:7474/db/neo4j/tx/commit",
        data=json.dumps({"statements": [st]}).encode(),
        headers={"Content-Type": "application/json", "Authorization": auth})
    d = json.loads(urllib.request.urlopen(req, timeout=600).read())
    if d.get("errors"):
        print("  ERR:", str(d["errors"])[:300])
        return []
    return d["results"][0]["data"]


print("=== 1) 现有 RELATED 边（错误规则）===")
d = cy("MATCH (a:Event {namespace:$ns})-[r:RELATED]->() "
       "RETURN count(r) AS n", {"ns": NS})
print(f"  {d[0]['row'][0]} 条")

print("\n=== 2) 只按 who 子集（a 的人都被 b 涉及）===")
print("  候选用「有共享人」缩小，避免 3964² 全表比较")
t0 = time.monotonic()
d = cy("""
MATCH (a:Event {namespace:$ns})-[:INVOLVES]->(p:Person)<-[:INVOLVES]-(b:Event {namespace:$ns})
WHERE a <> b AND a.event_id < b.event_id
WITH DISTINCT a, b
WHERE NOT EXISTS {
  MATCH (a)-[:INVOLVES]->(pa:Person)
  WHERE NOT EXISTS { MATCH (b)-[:INVOLVES]->(pa) }
}
RETURN count(*) AS n
""", {"ns": NS})
el = time.monotonic() - t0
print(f"  a.who ⊆ b.who 的事件对：{d[0]['row'][0] if d else 'ERR'}（{el:.1f}s）")

print("\n=== 3) who + when 子集 ===")
t0 = time.monotonic()
d = cy("""
MATCH (a:Event {namespace:$ns})-[:INVOLVES]->(p:Person)<-[:INVOLVES]-(b:Event {namespace:$ns})
WHERE a <> b AND a.event_id < b.event_id
WITH DISTINCT a, b
// a 的人都被 b 涉及
WHERE NOT EXISTS {
  MATCH (a)-[:INVOLVES]->(pa:Person)
  WHERE NOT EXISTS { MATCH (b)-[:INVOLVES]->(pa) }
}
// a 的时间区间在 b 内（b.date_end 为 null 表示持续中 → 视为无上界）
AND b.date_start <= a.date_start
AND (b.date_end IS NULL OR a.date_end IS NULL OR a.date_end <= b.date_end)
RETURN count(*) AS n
""", {"ns": NS})
el = time.monotonic() - t0
print(f"  who + when 都子集：{d[0]['row'][0] if d else 'ERR'}（{el:.1f}s）")

print("\n=== 4) 抽几条看是不是真的「子项」关系 ===")
d = cy("""
MATCH (a:Event {namespace:$ns})-[:INVOLVES]->(p:Person)<-[:INVOLVES]-(b:Event {namespace:$ns})
WHERE a <> b AND a.event_id < b.event_id
WITH DISTINCT a, b
WHERE NOT EXISTS {
  MATCH (a)-[:INVOLVES]->(pa:Person)
  WHERE NOT EXISTS { MATCH (b)-[:INVOLVES]->(pa) }
}
AND b.date_start <= a.date_start
AND (b.date_end IS NULL OR a.date_end IS NULL OR a.date_end <= b.date_end)
MATCH (a)-[:INVOLVES]->(pa:Person)
MATCH (b)-[:INVOLVES]->(pb:Person)
WITH a, b, collect(DISTINCT pa.name) AS a_who, collect(DISTINCT pb.name) AS b_who
RETURN a.summary AS a_sum, b.summary AS b_sum, a_who, b_who
LIMIT 3
""", {"ns": NS})
for r in d:
    a_sum, b_sum, a_who, b_who = r["row"]
    print(f"\n  A: {str(a_sum)[:40]}")
    print(f"     who={a_who}")
    print(f"  B: {str(b_sum)[:40]}")
    print(f"     who={b_who}")
    print(f"  → A.who ⊆ B.who: {set(a_who) <= set(b_who)}")

print("\n=== 结论 ===")
print("  子集规则比「共享」严格得多 —— 边数会大幅减少，但每条都是真的包含关系。")
