#!/usr/bin/env python3
"""子集规则的正确定义：who 只算「真正的具体的人」。"""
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


print("=== 1) 那些「Person」节点的度数分布（看有多少是泛词冒充的）===")
d = cy("""
MATCH (p:Person {namespace:$ns})-[:INVOLVES]-(e:Event {namespace:$ns})
WITH p.name AS name, count(DISTINCT e) AS deg
RETURN min(deg) AS mn, max(deg) AS mx, avg(deg) AS av,
       sum(CASE WHEN deg >= 50 THEN 1 ELSE 0 END) AS ge50,
       sum(CASE WHEN deg < 50 THEN 1 ELSE 0 END) AS lt50,
       count(*) AS total
""", {"ns": NS})
if d:
    mn, mx, av, ge50, lt50, total = d[0]["row"]
    print(f"  Person 节点 {total} 个，度数 min={mn} max={mx} avg={av:.1f}")
    print(f"  度数 ≥50（可疑泛词）：{ge50} 个")
    print(f"  度数 <50（较可能是真人）：{lt50} 个")

print("\n=== 2) 度数 ≥50 的「Person」都是谁 ===")
d = cy("""
MATCH (p:Person {namespace:$ns})-[:INVOLVES]-(e:Event {namespace:$ns})
WITH p.name AS name, count(DISTINCT e) AS deg
WHERE deg >= 50
RETURN name, deg ORDER BY deg DESC LIMIT 15
""", {"ns": NS})
for r in d:
    print(f"  {str(r['row'][0]):<20}{r['row'][1]:>6}")

print("\n=== 3) 修正后的子集规则：who 只算「度数<50 的 Person」===")
d = cy("""
// 先标出哪些 Person 是「高辨识度」的（度数<50）
MATCH (p:Person {namespace:$ns})-[:INVOLVES]-(pe:Event {namespace:$ns})
WITH p, count(DISTINCT pe) AS deg
WHERE deg < 50
WITH collect(DISTINCT p) AS real_persons
// 候选：有共享「真人」的事件对
MATCH (a:Event {namespace:$ns})-[:INVOLVES]->(pa:Person)<-[:INVOLVES]-(b:Event {namespace:$ns})
WHERE a <> b AND a.event_id < b.event_id AND pa IN real_persons
WITH DISTINCT a, b, real_persons
// a 的所有真人都在 b 里
WHERE NOT EXISTS {
  MATCH (a)-[:INVOLVES]->(pa2:Person)
  WHERE pa2 IN real_persons
    AND NOT EXISTS { MATCH (b)-[:INVOLVES]->(pa2) }
}
// 时间区间包含
AND b.date_start <= a.date_start
AND (b.date_end IS NULL OR a.date_end IS NULL OR a.date_end <= b.date_end)
RETURN count(*) AS n
""", {"ns": NS})
n = d[0]["row"][0] if d else "ERR"
print(f"  修正后事件对：{n}")

print("\n=== 4) 抽样检查（应该都是真的包含关系）===")
d = cy("""
MATCH (p:Person {namespace:$ns})-[:INVOLVES]-(pe:Event {namespace:$ns})
WITH p, count(DISTINCT pe) AS deg
WHERE deg < 50
WITH collect(DISTINCT p) AS real_persons
MATCH (a:Event {namespace:$ns})-[:INVOLVES]->(pa:Person)<-[:INVOLVES]-(b:Event {namespace:$ns})
WHERE a <> b AND a.event_id < b.event_id AND pa IN real_persons
WITH DISTINCT a, b, real_persons
WHERE NOT EXISTS {
  MATCH (a)-[:INVOLVES]->(pa2:Person)
  WHERE pa2 IN real_persons
    AND NOT EXISTS { MATCH (b)-[:INVOLVES]->(pa2) }
}
AND b.date_start <= a.date_start
AND (b.date_end IS NULL OR a.date_end IS NULL OR a.date_end <= b.date_end)
MATCH (a)-[:INVOLVES]->(pa3:Person)
WHERE pa3 IN real_persons
MATCH (b)-[:INVOLVES]->(pb3:Person)
WHERE pb3 IN real_persons
WITH a, b, collect(DISTINCT pa3.name) AS a_who,
     collect(DISTINCT pb3.name) AS b_who
RETURN a.summary AS a_sum, b.summary AS b_sum, a_who, b_who
LIMIT 3
""", {"ns": NS})
for r in d:
    a_sum, b_sum, a_who, b_who = r["row"]
    print(f"\n  A: {str(a_sum)[:36]}")
    print(f"     who={a_who}")
    print(f"  B: {str(b_sum)[:36]}")
    print(f"     who={b_who}")
