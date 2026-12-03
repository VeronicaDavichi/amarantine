#!/usr/bin/env python3
"""为什么 RELATED 全连上了？—— 查它按什么实体连的。"""
import os
import base64
import json
import sys
import urllib.request
from collections import Counter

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
    d = json.loads(urllib.request.urlopen(req, timeout=300).read())
    if d.get("errors"):
        print("  ERR:", str(d["errors"])[:200])
        return []
    return d["results"][0]["data"]


print("=== 1) RELATED 边总数 ===")
d = cy("MATCH (a:Event {namespace:$ns})-[r:RELATED]->() "
       "RETURN count(r) AS n", {"ns": NS})
print(f"  {d[0]['row'][0]} 条")

print("\n=== 2) 每个事件连出多少条 RELATED ===")
d = cy("""
MATCH (e:Event {namespace:$ns})
OPTIONAL MATCH (e)-[r:RELATED]->()
WITH e, count(r) AS out_n
RETURN min(out_n) AS mn, max(out_n) AS mx,
       avg(out_n) AS av, sum(CASE WHEN out_n > 0 THEN 1 ELSE 0 END) AS with_rel,
       count(e) AS total
""", {"ns": NS})
if d:
    mn, mx, av, with_rel, total = d[0]["row"]
    print(f"  出度：min={mn} max={mx} avg={av:.1f}")
    print(f"  有 RELATED 的事件：{with_rel}/{total}")

print("\n=== 3) 这些边是通过哪些实体连的（关键）===")
print("  注：RELATED 边上只记 kind='shared_node'，没记是哪个实体。")
print("  所以要用「两事件共同涉及的实体」反推。")
d = cy("""
MATCH (a:Event {namespace:$ns})-[r:RELATED]->(b:Event)
MATCH (a)-[:INVOLVES|MENTIONS]->(shared)<-[:INVOLVES|MENTIONS]-(b)
RETURN shared.name AS name, count(*) AS n
ORDER BY n DESC LIMIT 20
""", {"ns": NS})
print(f"  {'共享实体':<20}{'边数':>8}")
for r in d:
    print(f"  {str(r['row'][0]):<20}{r['row'][1]:>8}")

print("\n=== 4) 共享「泛实体」vs「具体实体」===")
print("  泛实体 = 出现在 >50 个事件里的名字（AI/东西/QQ 这种）")
d = cy("""
MATCH (n)-[:INVOLVES|MENTIONS]-(e:Event {namespace:$ns})
WITH n, count(DISTINCT e) AS degree
WHERE n.name IS NOT NULL
RETURN sum(CASE WHEN degree > 50 THEN 1 ELSE 0 END) AS generic,
       sum(CASE WHEN degree <= 50 THEN 1 ELSE 0 END) AS specific,
       max(degree) AS max_deg
""", {"ns": NS})
if d:
    generic, specific, max_deg = d[0]["row"]
    print(f"  泛实体（>50 事件）：{generic} 个")
    print(f"  具体实体（≤50）：{specific} 个")
    print(f"  最高度数：{max_deg}")

print("\n=== 5) 度数最高的实体（这些是「连接器」）===")
d = cy("""
MATCH (n)-[:INVOLVES|MENTIONS]-(e:Event {namespace:$ns})
WHERE n.name IS NOT NULL
WITH n.name AS name, count(DISTINCT e) AS degree
RETURN name, degree ORDER BY degree DESC LIMIT 12
""", {"ns": NS})
print(f"  {'名字':<20}{'连的事件数':>10}")
for r in d:
    print(f"  {str(r['row'][0]):<20}{r['row'][1]:>10}")

print("\n=== 6) 结论 ===")
print("  RELATED 的规则是「共享任意一个实体就连边」，")
print("  而顶部实体连了几百个事件 —— 共享它就自动连成巨网。")
