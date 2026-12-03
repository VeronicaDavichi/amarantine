#!/usr/bin/env python3
"""验证新的子项规则：能建多少边、边是否真的是父子关系。

## 新旧对比

旧：共享任意实体 → 52091 条（图被连成大网）
新：e.who ⊆ other.who ∧ e.when ⊆ other.when ∧ 真子集 ∧ who 排除泛词
"""
import os
import base64
import json
import sys
import time
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.generic_terms import generic_terms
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
GEN = sorted(generic_terms(s))
print(f"泛词 {len(GEN)} 个：{GEN}\n")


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


print("=== 1) 现有 RELATED（旧规则产物）===")
d = cy("MATCH (:Event {namespace:$ns})-[r:RELATED]->() RETURN count(r) AS n",
       {"ns": NS})
print(f"  {d[0]['row'][0] if d else 'ERR'} 条")

print("\n=== 2) 新规则：候选对（共享非泛词节点）===")
t0 = time.monotonic()
d = cy("""
MATCH (a:Event {namespace:$ns})-[:INVOLVES|MENTIONS]->(x)<-[:INVOLVES|MENTIONS]-(b:Event {namespace:$ns})
WHERE a <> b AND a.event_id < b.event_id
  AND coalesce(x.name,'') <> '' AND NOT x.name IN $gen
RETURN count(DISTINCT [a.event_id, b.event_id]) AS n
""", {"ns": NS, "gen": GEN})
print(f"  {d[0]['row'][0] if d else 'ERR'} 对（{time.monotonic()-t0:.1f}s）")

print("\n=== 3) 新规则：加上 who 子集 ===")
t0 = time.monotonic()
d = cy("""
MATCH (a:Event {namespace:$ns})-[:INVOLVES|MENTIONS]->(x)<-[:INVOLVES|MENTIONS]-(b:Event {namespace:$ns})
WHERE a <> b AND a.event_id < b.event_id
  AND coalesce(x.name,'') <> '' AND NOT x.name IN $gen
WITH DISTINCT a, b
WHERE NOT EXISTS {
  MATCH (a)-[:INVOLVES|MENTIONS]->(y)
  WHERE coalesce(y.name,'') <> '' AND NOT y.name IN $gen
    AND NOT EXISTS { MATCH (b)-[:INVOLVES|MENTIONS]->(y) }
}
RETURN count(*) AS n
""", {"ns": NS, "gen": GEN})
print(f"  {d[0]['row'][0] if d else 'ERR'} 对（{time.monotonic()-t0:.1f}s）")

print("\n=== 4) 新规则：who + when 子集 ===")
t0 = time.monotonic()
d = cy("""
MATCH (a:Event {namespace:$ns})-[:INVOLVES|MENTIONS]->(x)<-[:INVOLVES|MENTIONS]-(b:Event {namespace:$ns})
WHERE a <> b AND a.event_id < b.event_id
  AND coalesce(x.name,'') <> '' AND NOT x.name IN $gen
WITH DISTINCT a, b
WHERE NOT EXISTS {
  MATCH (a)-[:INVOLVES|MENTIONS]->(y)
  WHERE coalesce(y.name,'') <> '' AND NOT y.name IN $gen
    AND NOT EXISTS { MATCH (b)-[:INVOLVES|MENTIONS]->(y) }
}
AND b.date_start <= a.date_start
AND (b.date_end IS NULL OR a.date_end IS NULL OR a.date_end <= b.date_end)
RETURN count(*) AS n
""", {"ns": NS, "gen": GEN})
print(f"  {d[0]['row'][0] if d else 'ERR'} 对（{time.monotonic()-t0:.1f}s）")

print("\n=== 5) 抽样：这些对真的是父子关系吗 ===")
d = cy("""
MATCH (a:Event {namespace:$ns})-[:INVOLVES|MENTIONS]->(x)<-[:INVOLVES|MENTIONS]-(b:Event {namespace:$ns})
WHERE a <> b AND a.event_id < b.event_id
  AND coalesce(x.name,'') <> '' AND NOT x.name IN $gen
WITH DISTINCT a, b
WHERE NOT EXISTS {
  MATCH (a)-[:INVOLVES|MENTIONS]->(y)
  WHERE coalesce(y.name,'') <> '' AND NOT y.name IN $gen
    AND NOT EXISTS { MATCH (b)-[:INVOLVES|MENTIONS]->(y) }
}
AND b.date_start <= a.date_start
AND (b.date_end IS NULL OR a.date_end IS NULL OR a.date_end <= b.date_end)
MATCH (a)-[:INVOLVES|MENTIONS]->(ya)
WHERE coalesce(ya.name,'') <> '' AND NOT ya.name IN $gen
MATCH (b)-[:INVOLVES|MENTIONS]->(yb)
WHERE coalesce(yb.name,'') <> '' AND NOT yb.name IN $gen
WITH a, b, collect(DISTINCT ya.name) AS a_who,
     collect(DISTINCT yb.name) AS b_who
RETURN a.summary AS a_sum, b.summary AS b_sum, a_who, b_who
LIMIT 4
""", {"ns": NS, "gen": GEN})
for r in d:
    a_sum, b_sum, a_who, b_who = r["row"]
    print(f"\n  子 A: {str(a_sum)[:38]}")
    print(f"       who={a_who}")
    print(f"  父 B: {str(b_sum)[:38]}")
    print(f"       who={b_who}")
    print(f"       A.who ⊆ B.who: {set(a_who) <= set(b_who)}")
