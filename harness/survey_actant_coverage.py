#!/usr/bin/env python3
"""量化：有多少 Event 完全没有主宾格边？（设计不变式前的前置数据）

## 用户要的约束

> 事情必须要有至少一条主宾格边，不可能一件事情既不关系一个人
> 也不关系一个物也没有造成任何对外物的影响

## 三种「没有」要分开

1. 完全没有 INVOLVES/MENTIONS（连涉及谁都不知道）
2. 有 INVOLVES 但**没有 subordination**（知道涉及谁，不知主宾）
3. 完全空（连卡上的 entity_names 都没有）
"""
import base64
import json
import os
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project

# namespace 从命令行取（默认活动域）。
# **不要硬编码占位符** —— 我第一版写成了假名，查询永远返回 0，
# 白排查了半小时（以为图重建失败，其实是查错了域）。
NS = sys.argv[1] if len(sys.argv) > 1 else os.environ.get(
    "MEMORY_NAMESPACE", "qq-10000000001-v2")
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


print("=== 1) 图的现状（重建后的 v2）===")
d = cy("MATCH (e:Event {namespace: $ns}) RETURN count(e) AS n",
       {"ns": NS})
n_events = d[0]["row"][0]
print(f"  Event 总数 {n_events}")

# 有任意「事件↔人/物」边（不分方向）
d2 = cy("""
MATCH (e:Event {namespace: $ns})
WHERE EXISTS { MATCH (e)-[:INVOLVES|MENTIONS]->() }
   OR EXISTS { MATCH ()-[:INVOLVES|MENTIONS]->(e) }
RETURN count(e) AS n
""", {"ns": NS})
has_any = d2[0]["row"][0]
print(f"  有 INVOLVES/MENTIONS（任一方向）：{has_any}"
      f"（{has_any/max(1,n_events):.1%}）")

# 完全没有
print(f"  **完全没有**：{n_events - has_any}"
      f"（{(n_events-has_any)/max(1,n_events):.1%}）")

print("\n=== 2) 有边，但带 subordination 的有多少 ===")
d3 = cy("""
MATCH (e:Event {namespace: $ns})-[r:INVOLVES|MENTIONS]->()
WHERE r.subordination IS NOT NULL
RETURN count(DISTINCT e) AS n
""", {"ns": NS})
with_sub_out = d3[0]["row"][0]
d4 = cy("""
MATCH (e:Event {namespace: $ns})<-[r:INVOLVES]-(:Person)
WHERE r.subordination IS NOT NULL
RETURN count(DISTINCT e) AS n
""", {"ns": NS})
with_sub_in = d4[0]["row"][0]
print(f"  出方向带 subordination 的卡：{with_sub_out}")
print(f"  主格方向（Person→Event）带 subordination 的卡：{with_sub_in}")

print("\n=== 3) 三个「没有」的分布 ===")
d5 = cy("""
MATCH (e:Event {namespace: $ns})
OPTIONAL MATCH (e)-[:INVOLVES|MENTIONS]->(t)
OPTIONAL MATCH (s)-[:INVOLVES]->(e)
WITH e, count(DISTINCT t) AS out_n, count(DISTINCT s) AS in_n
RETURN
  sum(CASE WHEN out_n = 0 AND in_n = 0 THEN 1 ELSE 0 END) AS totally_empty,
  sum(CASE WHEN out_n > 0 AND in_n = 0 THEN 1 ELSE 0 END) AS only_out,
  sum(CASE WHEN in_n > 0 THEN 1 ELSE 0 END) AS has_subject
""", {"ns": NS})
te, oo, hs = d5[0]["row"]
print(f"  完全空（连涉及谁都没有）：{te}（{te/max(1,n_events):.1%}）")
print(f"  只有出方向（知道涉及谁，没主宾）：{oo}")
print(f"  有主格（Person→Event）：{hs}（{hs/max(1,n_events):.1%}）")

print("\n=== 4) 那「完全空」的卡长什么样 ===")
d6 = cy("""
MATCH (e:Event {namespace: $ns})
WHERE NOT EXISTS { MATCH (e)-[:INVOLVES|MENTIONS]->() }
  AND NOT EXISTS { MATCH ()-[:INVOLVES]->(e) }
RETURN e.event_id AS id, e.summary AS sm
LIMIT 8
""", {"ns": NS})
for r in d6:
    print(f"  {r['row'][0]} | {str(r['row'][1])[:52]}")

print("\n=== 5) 这些卡在 Weaviate 的 entity_names 是空的吗 ===")
base = str(s.WEAVIATE_URL).rstrip("/")


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


d7 = gql('{ Aggregate { MemoryEvent(where: {operator: And, operands: ['
         '{path:["namespace"], operator: Equal, valueText: "' + NS + '"},'
         '{path:["entity_names"], operator: Equal, valueText: []}'
         ']}) { meta { count } } } }')
empty_ents = (((d7.get("data") or {}).get("Aggregate") or {})
              .get("MemoryEvent") or [{}])[0].get("meta", {}).get("count")
print(f"  entity_names 为空的卡：{empty_ents}（{empty_ents/max(1,n_events):.1%}）")
print("  → 其余卡即使图上没边，卡上也有实体名可以兜底")
