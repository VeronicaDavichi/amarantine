#!/usr/bin/env python3
"""用秒精度时间区间重测子项规则。"""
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


# 时间区间统计
print("=== 0) 时间粒度对比 ===")
d = cy("""
MATCH (e:Event {namespace:$ns})
RETURN sum(CASE WHEN e.time_start IS NOT NULL THEN 1 ELSE 0 END) AS with_time,
       sum(CASE WHEN e.time_start = e.time_end THEN 1 ELSE 0 END) AS point,
       sum(CASE WHEN e.time_start < e.time_end THEN 1 ELSE 0 END) AS span
""", {"ns": NS})
wt, pt, sp = d[0]["row"]
print(f"  有时间区间 {wt} / 单点 {pt} / 跨消息 {sp}")

print("\n=== 1) who 严格子集 + when(秒) 包含 ===")
t0 = time.monotonic()
d = cy("""
MATCH (a:Event {namespace:$ns})-[:INVOLVES|MENTIONS]->(x)<-[:INVOLVES|MENTIONS]-(b:Event {namespace:$ns})
WHERE a <> b AND a.event_id < b.event_id
  AND coalesce(x.name,'') <> '' AND NOT x.name IN $gen
  AND a.time_start IS NOT NULL AND b.time_start IS NOT NULL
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
AND b.time_start <= a.time_start
AND coalesce(b.time_end, b.time_start) >= coalesce(a.time_end, a.time_start)
RETURN count(*) AS n
""", {"ns": NS, "gen": GEN})
print(f"  {d[0]['row'][0] if d else 'ERR'} 对（{time.monotonic()-t0:.1f}s）")

print("\n=== 2) 抽样 ===")
d = cy("""
MATCH (a:Event {namespace:$ns})-[:INVOLVES|MENTIONS]->(x)<-[:INVOLVES|MENTIONS]-(b:Event {namespace:$ns})
WHERE a <> b AND a.event_id < b.event_id
  AND coalesce(x.name,'') <> '' AND NOT x.name IN $gen
  AND a.time_start IS NOT NULL AND b.time_start IS NOT NULL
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
AND b.time_start <= a.time_start
AND coalesce(b.time_end, b.time_start) >= coalesce(a.time_end, a.time_start)
MATCH (a)-[:INVOLVES|MENTIONS]->(ya)
WHERE coalesce(ya.name,'') <> '' AND NOT ya.name IN $gen
MATCH (b)-[:INVOLVES|MENTIONS]->(yb)
WHERE coalesce(yb.name,'') <> '' AND NOT yb.name IN $gen
WITH a, b, collect(DISTINCT ya.name) AS a_who,
     collect(DISTINCT yb.name) AS b_who
RETURN a.summary AS a_sum, a.time_start AS a_t, a.time_end AS a_te,
       b.summary AS b_sum, b.time_start AS b_t, b.time_end AS b_te,
       a_who, b_who
LIMIT 5
""", {"ns": NS, "gen": GEN})
for r in d:
    (a_sum, a_t, a_te, b_sum, b_t, b_te, a_who, b_who) = r["row"]
    print(f"\n  子 A: {str(a_sum)[:36]}")
    print(f"        who={a_who}  [{a_t} .. {a_te}]")
    print(f"  父 B: {str(b_sum)[:36]}")
    print(f"        who={b_who}  [{b_t} .. {b_te}]")
