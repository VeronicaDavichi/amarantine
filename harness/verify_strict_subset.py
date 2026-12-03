#!/usr/bin/env python3
"""完整子项规则的最终边数（含「真子集」排除）。"""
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


print("=== 1) who 严格包含（A.who 真包含于 B.who）===")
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
// 严格：b 至少有 a 没有的一个 who
AND EXISTS {
  MATCH (b)-[:INVOLVES|MENTIONS]->(z)
  WHERE coalesce(z.name,'') <> '' AND NOT z.name IN $gen
    AND NOT EXISTS { MATCH (a)-[:INVOLVES|MENTIONS]->(z) }
}
RETURN count(*) AS n
""", {"ns": NS, "gen": GEN})
print(f"  {d[0]['row'][0] if d else 'ERR'} 对（{time.monotonic()-t0:.1f}s）")

print("\n=== 2) 严格 who 包含 + when 包含 ===")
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
AND EXISTS {
  MATCH (b)-[:INVOLVES|MENTIONS]->(z)
  WHERE coalesce(z.name,'') <> '' AND NOT z.name IN $gen
    AND NOT EXISTS { MATCH (a)-[:INVOLVES|MENTIONS]->(z) }
}
AND b.date_start <= a.date_start
AND (b.date_end IS NULL OR a.date_end IS NULL OR a.date_end <= b.date_end)
RETURN count(*) AS n
""", {"ns": NS, "gen": GEN})
print(f"  {d[0]['row'][0] if d else 'ERR'} 对（{time.monotonic()-t0:.1f}s）")

print("\n=== 3) 抽样：严格子集的对 ===")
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
AND EXISTS {
  MATCH (b)-[:INVOLVES|MENTIONS]->(z)
  WHERE coalesce(z.name,'') <> '' AND NOT z.name IN $gen
    AND NOT EXISTS { MATCH (a)-[:INVOLVES|MENTIONS]->(z) }
}
MATCH (a)-[:INVOLVES|MENTIONS]->(ya)
WHERE coalesce(ya.name,'') <> '' AND NOT ya.name IN $gen
MATCH (b)-[:INVOLVES|MENTIONS]->(yb)
WHERE coalesce(yb.name,'') <> '' AND NOT yb.name IN $gen
WITH a, b, collect(DISTINCT ya.name) AS a_who,
     collect(DISTINCT yb.name) AS b_who
RETURN a.summary AS a_sum, b.summary AS b_sum, a_who, b_who
LIMIT 5
""", {"ns": NS, "gen": GEN})
for r in d:
    a_sum, b_sum, a_who, b_who = r["row"]
    print(f"\n  子 A: {str(a_sum)[:40]}")
    print(f"       who={a_who}")
    print(f"  父 B: {str(b_sum)[:40]}")
    print(f"       who={b_who}")

print("\n=== 4) 事件的时间跨度分布（判断 when 包含是否可能）===")
d = cy("""
MATCH (e:Event {namespace:$ns})
WITH e, e.date_start AS ds, coalesce(e.date_end, e.date_start) AS de
RETURN sum(CASE WHEN ds = de THEN 1 ELSE 0 END) AS single_day,
       sum(CASE WHEN ds <> de THEN 1 ELSE 0 END) AS multi_day,
       count(e) AS total
""", {"ns": NS})
if d:
    sd, md, tot = d[0]["row"]
    print(f"  单日事件：{sd}（{sd/max(1,tot):.1%}）")
    print(f"  跨日事件：{md}（{md/max(1,tot):.1%}）")
    print(f"  → 单日事件之间「when 包含」只在同一天成立，区分度低")
