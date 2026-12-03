#!/usr/bin/env python3
"""验证均分是否生效：同一张卡的多个主格人，值应均分且总和恒定。"""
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
NEO = "http://127.0.0.1:7474/db/neo4j/tx/commit"
auth = "Basic " + base64.b64encode(
    f"{s.NEO4J_USER}:{s.NEO4J_PASSWORD}".encode()).decode()


def cy(q, params=None):
    stmt = {"statement": q}
    if params:
        stmt["parameters"] = params
    req = urllib.request.Request(
        NEO, data=json.dumps({"statements": [stmt]}).encode(),
        headers={"Content-Type": "application/json", "Authorization": auth})
    d = json.loads(urllib.request.urlopen(req, timeout=300).read())
    if d.get("errors"):
        raise SystemExit(str(d["errors"])[:400])
    return d["results"][0]["data"]


print("=== 1) 每张卡的主格人数分布 ===")
rows = cy("""
MATCH ()-[r:INVOLVES]->(e:Event {namespace: $ns})
WITH e, count(r) AS n, sum(r.subordination) AS total
RETURN n, count(*) AS cards, avg(total) AS avg_total
ORDER BY n
""", {"ns": NS})
print(f"  {'主格人数':<10}{'卡数':>7}{'人均总权重':>12}")
for r in rows:
    n, cards, avg_total = r["row"]
    print(f"  {n:<10}{cards:>7}{avg_total:>12.4f}")

print("\n=== 2) 抽查：多人主格的卡（值应均分）===")
rows2 = cy("""
MATCH (p:Person)-[r:INVOLVES]->(e:Event {namespace: $ns})
WITH e, collect({name: p.name, sub: r.subordination}) AS items
WHERE size(items) >= 3
RETURN e.event_id AS id, e.summary AS sm, items
LIMIT 4
""", {"ns": NS})
for r in rows2:
    eid, sm, items = r["row"]
    total = sum(x["sub"] or 0 for x in items)
    print(f"  {eid} | {str(sm)[:34]}")
    for x in items:
        print(f"      {x['name']!r:<12} sub={x['sub']:.4f}")
    print(f"      合计 {total:.4f}（应 ≈ 0.8）")

print("\n=== 3) 分布：单人的值 vs 多人的值 ===")
rows3 = cy("""
MATCH ()-[r:INVOLVES]->(e:Event {namespace: $ns})
WITH e, count(r) AS n, collect(r.subordination) AS vals
WHERE n = 1
RETURN collect(vals[0]) AS singles
""", {"ns": NS})
if rows3 and rows3[0]["row"][0]:
    singles = rows3[0]["row"][0]
    c = Counter(round(float(v), 3) for v in singles if v is not None)
    print(f"  单人卡的 subordination 取值分布（前 5）：{dict(c.most_common(5))}")
    print(f"  → 单人应集中在 0.8")

rows4 = cy("""
MATCH ()-[r:INVOLVES]->(e:Event {namespace: $ns})
WITH e, count(r) AS n, collect(r.subordination) AS vals
WHERE n >= 3
RETURN collect(vals) AS groups LIMIT 20
""", {"ns": NS})
if rows4 and rows4[0]["row"][0]:
    groups = rows4[0]["row"][0]
    print(f"\n  多人卡的取值（前 3 组）：")
    for g in groups[:3]:
        print(f"    {[round(float(v), 4) for v in g if v is not None]}")

print("\n=== 4) 判定 ===")
ok = True
if rows:
    for r in rows:
        n, cards, avg_total = r["row"]
        if avg_total is not None and abs(avg_total - 0.8) > 0.02:
            print(f"  ✗ {n} 人时总权重 {avg_total:.4f} ≠ 0.8")
            ok = False
print(f"  {'✓ 均分生效（各组总权重恒为 0.8）' if ok else '⚠ 有组偏离 0.8'}")
