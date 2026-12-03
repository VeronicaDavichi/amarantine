#!/usr/bin/env python3
"""验证修复方案：RELATED 只按「有辨识度的实体」建边会怎样。"""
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
    d = json.loads(urllib.request.urlopen(req, timeout=300).read())
    if d.get("errors"):
        print("  ERR:", str(d["errors"])[:200])
        return []
    return d["results"][0]["data"]


print("=== 方案对比：不同门槛下 RELATED 会有多少条 ===\n")
print(f"{'方案':<34}{'潜在边数':>10}{'受影响事件':>12}")
print("-" * 58)

ARMS = [
    ("当前（共享任意实体，上限20/卡）",
     "MATCH (a:Event {namespace:$ns})-[:INVOLVES|MENTIONS]->(x)\n"
     "MATCH (b:Event {namespace:$ns})-[:INVOLVES|MENTIONS]->(x)\n"
     "WHERE a <> b RETURN count(DISTINCT a)", {"ns": NS}),
    ("只按 Person 共享",
     "MATCH (p:Person {namespace:$ns})-[:INVOLVES]-(a:Event {namespace:$ns})\n"
     "MATCH (p)-[:INVOLVES]-(b:Event {namespace:$ns})\n"
     "WHERE a <> b RETURN count(DISTINCT a)", {"ns": NS}),
    ("只按「度数≤50」的实体共享",
     "MATCH (x)-[:INVOLVES|MENTIONS]-(e:Event {namespace:$ns})\n"
     "WITH x, count(DISTINCT e) AS deg, collect(DISTINCT e) AS es\n"
     "WHERE deg <= 50 AND deg >= 2\n"
     "UNWIND es AS a RETURN count(DISTINCT a)", {"ns": NS}),
    ("共享≥2个实体才连",
     "MATCH (a:Event {namespace:$ns})-[:INVOLVES|MENTIONS]->(x)\n"
     "MATCH (b:Event {namespace:$ns})-[:INVOLVES|MENTIONS]->(x)\n"
     "WHERE a <> b\n"
     "WITH a, b, count(DISTINCT x) AS shared WHERE shared >= 2\n"
     "RETURN count(DISTINCT a)", {"ns": NS}),
]

for label, q, params in ARMS:
    rows = cy(q, params)
    if rows:
        print(f"{label:<34}{'—':>10}{rows[0]['row'][0]:>12}")

print("\n=== 关键：度数分布 ===")
rows = cy("""
MATCH (x)-[:INVOLVES|MENTIONS]-(e:Event {namespace:$ns})
WHERE x.name IS NOT NULL
WITH x.name AS name, count(DISTINCT e) AS deg
RETURN
  sum(CASE WHEN deg <= 10 THEN 1 ELSE 0 END) AS le10,
  sum(CASE WHEN deg > 10 AND deg <= 50 THEN 1 ELSE 0 END) AS b11_50,
  sum(CASE WHEN deg > 50 THEN 1 ELSE 0 END) AS gt50,
  count(*) AS total
""", {"ns": NS})
if rows:
    le10, b11, gt50, total = rows[0]["row"]
    print(f"  度数 ≤10（高辨识度）：{le10} 个（{le10/max(1,total):.1%}）")
    print(f"  11–50：               {b11} 个")
    print(f"  >50（泛词）：          {gt50} 个（{gt50/max(1,total):.1%}）")
    print(f"  合计 {total} 个不同实体")

print("\n=== 那 22 个泛实体是什么 ===")
rows = cy("""
MATCH (x)-[:INVOLVES|MENTIONS]-(e:Event {namespace:$ns})
WHERE x.name IS NOT NULL
WITH x.name AS name, count(DISTINCT e) AS deg
WHERE deg > 50
RETURN name, deg ORDER BY deg DESC
""", {"ns": NS})
names = [f"{r['row'][0]}({r['row'][1]})" for r in rows]
print("  " + " / ".join(names))
