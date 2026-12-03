#!/usr/bin/env python3
"""可行性验证：用「事件桥接 + 主宾」能否替代预计算的语义关系？

## 用户的设计

> 语义关系 在当前状态下很难填在这几个内容里，
> 不如直接用事情做桥接主宾处理了

即：**不存 `(A)-[OWNS]->(B)`**，而是靠
`(A)-[主格]->(Event)-[宾格]->(B)` 在查询时推导。

## 要验三件事

1. 「A 和 B 有什么关系」 —— 两人共同参与的事件够不够多
2. 「A 和 X 是什么关系」 —— 人↔物（Entity）能不能靠事件连上
3. 「A 主导了什么」 —— 主格方向的聚合能不能直接答
"""
import base64
import json
import os
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project

s = load_settings_from_project()
NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(s, "MEMORY_NAMESPACE", "")) or "")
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


print("=" * 68)
print("1) 人↔人：共同参与的事件（这就是「他们有什么关系」）")
print("=" * 68)
rows = cy("""
MATCH (a:Person {namespace:$ns})<-[:INVOLVES]-(e:Event {namespace:$ns})
      -[:INVOLVES]->(b:Person {namespace:$ns})
WHERE a.key < b.key
WITH a.name AS x, b.name AS y, count(DISTINCT e) AS shared
WHERE shared >= 5
RETURN count(*) AS pair_cnt, max(shared) AS max_shared
""", {"ns": NS})
if rows:
    print(f"  共同事件 ≥5 的『人对』：{rows[0]['row'][0]} 对，"
          f"最多 {rows[0]['row'][1]} 件")

rows = cy("""
MATCH (a:Person {namespace:$ns})<-[:INVOLVES]-(e:Event {namespace:$ns})
      -[:INVOLVES]->(b:Person {namespace:$ns})
WHERE a.key < b.key
WITH a.name AS x, b.name AS y, count(DISTINCT e) AS shared
RETURN x, y, shared ORDER BY shared DESC LIMIT 6
""", {"ns": NS})
print("  最强关联的几对：")
for r in rows:
    print(f"    {r['row'][0]} ↔ {r['row'][1]}   共同 {r['row'][2]} 件事")

print()
print("=" * 68)
print("2) 人↔物：靠事件连（MENTIONS）")
print("=" * 68)
rows = cy("""
MATCH (p:Person {namespace:$ns})<-[:INVOLVES]-(e:Event {namespace:$ns})
      -[:MENTIONS]->(n:Entity {namespace:$ns})
WITH p.name AS person, n.name AS thing, count(DISTINCT e) AS n
WHERE n >= 3
RETURN count(*) AS pairs, max(n) AS max_n
""", {"ns": NS})
if rows:
    print(f"  人↔物关联 ≥3 件的：{rows[0]['row'][0]} 对，最多 {rows[0]['row'][1]} 件")
rows = cy("""
MATCH (p:Person {namespace:$ns})<-[:INVOLVES]-(e:Event {namespace:$ns})
      -[:MENTIONS]->(n:Entity {namespace:$ns})
WITH p.name AS person, n.name AS thing, count(DISTINCT e) AS n
WHERE n >= 3
RETURN person, thing, n ORDER BY n DESC LIMIT 6
""", {"ns": NS})
for r in rows:
    print(f"    {r['row'][0]} — {r['row'][1]}   {r['row'][2]} 件")

print()
print("=" * 68)
print("3) 主格：谁主导了什么（主宾方向已验证存在）")
print("=" * 68)
rows = cy("""
MATCH (p:Person {namespace:$ns})-[r:INVOLVES]->(e:Event {namespace:$ns})
RETURN count(*) AS n,
       avg(r.subordination) AS avg_sub,
       sum(CASE WHEN r.subordination >= 0.79 THEN 1 ELSE 0 END) AS solo
""", {"ns": NS})
if rows:
    n, avg_sub, solo = rows[0]["row"]
    avg_txt = f"{avg_sub:.3f}" if avg_sub is not None else "—"
    print(f"  主格边 {n}，平均从属 {avg_txt}，单人主导 {solo}")

print()
print("=" * 68)
print("4) 主格 + 宾格 同事件（用户说的「主宾处理」）")
print("=" * 68)
rows = cy("""
MATCH (subj:Person {namespace:$ns})-[:INVOLVES]->(e:Event {namespace:$ns})
      -[:INVOLVES]->(obj:Person {namespace:$ns})
WHERE subj.key <> obj.key
RETURN count(DISTINCT e) AS events,
       count(DISTINCT subj) AS subj_cnt,
       count(DISTINCT obj) AS obj_cnt
""", {"ns": NS})
if rows:
    print(f"  有『主-宾』结构的事件 {rows[0]['row'][0]}，"
          f"涉及 {rows[0]['row'][1]} 个主体 / {rows[0]['row'][2]} 个对象")
    print("  **注意**：INVOLVES 目前不带『谁主谁宾』的方向区分，")
    print("           主格/宾格是两条边方向区分的（Person→Event / Event→Person）")
