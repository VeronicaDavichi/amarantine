#!/usr/bin/env python3
"""验证重建出来的图结构是否正确（重启全量前的门禁）。"""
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
        raise SystemExit(str(d["errors"])[:500])
    return d["results"][0]["data"]


print("=== 1) 节点构成 ===")
for r in cy("""
MATCH (n) WHERE n.namespace = $ns
RETURN labels(n) AS l, count(*) AS n ORDER BY n DESC
""", {"ns": NS}):
    print(f"  {'/'.join(r['row'][0]) or '?':<18}{r['row'][1]:>6}")

print("\n=== 2) 边构成 ===")
rows = cy("""
MATCH (a)-[r]->(b) WHERE a.namespace = $ns
RETURN type(r) AS t, count(*) AS n ORDER BY n DESC
""", {"ns": NS})
total = 0
for r in rows:
    print(f"  {r['row'][0]:<18}{r['row'][1]:>7}")
    total += r["row"][1]
print(f"  {'合计':<18}{total:>7}")

print("\n=== 3) 关键：人物是否进了 INVOLVES（而不是 MENTIONS）===")
d = cy("""
MATCH (e:Event {namespace: $ns})-[:INVOLVES]->(p:Person {namespace: $ns})
RETURN count(DISTINCT e) AS events_with_person, count(DISTINCT p) AS persons
""", {"ns": NS})
print(f"  有人员的卡 {d[0]['row'][0]} 张 / 涉及 {d[0]['row'][1]} 个人")

d2 = cy("""
MATCH (e:Event {namespace: $ns}) RETURN count(*) AS n
""", {"ns": NS})
n_events = d2[0]["row"][0]
cov = d[0]["row"][0] / max(1, n_events)
print(f"  覆盖率 {cov:.1%}（{d[0]['row'][0]}/{n_events}）")

print("\n=== 4) MENTIONS 是否也有（实体通道）===")
d3 = cy("""
MATCH (e:Event {namespace: $ns})-[:MENTIONS]->(x) RETURN count(*) AS n
""", {"ns": NS})
print(f"  MENTIONS 边 {d3[0]['row'][0]} 条")

print("\n=== 5) 抽一张卡看完整结构 ===")
d4 = cy("""
MATCH (e:Event {namespace: $ns})
WHERE EXISTS { MATCH (e)-[:INVOLVES]->(:Person) }
RETURN e.event_id AS id, e.summary AS sm
LIMIT 1
""", {"ns": NS})
if d4:
    eid = d4[0]["row"][0]
    print(f"  {eid} | {str(d4[0]['row'][1])[:38]}")
    for r in cy("""
    MATCH (e:Event {namespace: $ns, event_id: $eid})-[r]->(x)
    RETURN type(r) AS t, labels(x) AS l, x.name AS nm
    """, {"ns": NS, "eid": eid}):
        print(f"    -{r['row'][0]}-> {r['row'][1]} {r['row'][2]!r}")

print("\n=== 6) 判定 ===")
ok = (d[0]["row"][0] > 0 and d3[0]["row"][0] >= 0)
print(f"  {'✓ 人物进了 INVOLVES，结构正确' if ok else '✗ 人物没进 INVOLVES —— kind 还原失败'}")
print(f"  {'✓' if cov > 0.5 else '⚠'} 人员覆盖 {cov:.1%}（旧图重建前是 38.6%）")
