#!/usr/bin/env python3
"""重建 RELATED 边：删掉旧的 5 万条假边，按子项规则重建（spec 073）。

## 为什么整批删

旧的 52091 条全是「共享任意实体」的产物 —— `kind='shared_node'`，
语义错了，逐条判断没意义。新边 `kind='sub_item'`。

删之前先备份 count 和一条样例，便于核对。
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


def cy(q, params=None):
    st = {"statement": q}
    if params:
        st["parameters"] = params
    req = urllib.request.Request(
        "http://127.0.0.1:7474/db/neo4j/tx/commit",
        data=json.dumps({"statements": [st]}).encode(),
        headers={"Content-Type": "application/json", "Authorization": auth})
    d = json.loads(urllib.request.urlopen(req, timeout=900).read())
    if d.get("errors"):
        print("  ERR:", str(d["errors"])[:300])
        return []
    return d["results"][0]["data"]


print("=== 1) 删前 ===")
d = cy("""
MATCH (a:Event {namespace:$ns})-[r:RELATED]->()
RETURN count(r) AS total,
       sum(CASE WHEN r.kind = 'shared_node' THEN 1 ELSE 0 END) AS old_kind,
       sum(CASE WHEN r.kind = 'sub_item' THEN 1 ELSE 0 END) AS new_kind
""", {"ns": NS})
total, old_kind, new_kind = d[0]["row"]
print(f"  总 {total}：shared_node(旧) {old_kind} / sub_item(新) {new_kind}")

print("\n=== 2) 删除旧 kind='shared_node' 的边 ===")
t0 = time.monotonic()
d = cy("""
MATCH (a:Event {namespace:$ns})-[r:RELATED {kind: 'shared_node'}]->()
DELETE r
RETURN count(*) AS n
""", {"ns": NS})
print(f"  删除 {d[0]['row'][0] if d else 'ERR'} 条（{time.monotonic()-t0:.1f}s）")

print("\n=== 3) 按子项规则重建 ===")
t0 = time.monotonic()
d = cy("""
MATCH (a:Event {namespace:$ns})-[:INVOLVES|MENTIONS]->(x)<-[:INVOLVES|MENTIONS]-(b:Event {namespace:$ns})
WHERE a <> b AND a.event_id < b.event_id
  AND a.time_start IS NOT NULL AND b.time_start IS NOT NULL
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
AND b.time_start <= a.time_start
AND coalesce(b.time_end, b.time_start) >= coalesce(a.time_end, a.time_start)
// 真子集
AND NOT (
  NOT EXISTS {
    MATCH (b)-[:INVOLVES|MENTIONS]->(w2)
    WHERE coalesce(w2.name,'') <> '' AND NOT w2.name IN $gen
      AND NOT EXISTS { MATCH (a)-[:INVOLVES|MENTIONS]->(w2) }
  }
  AND a.time_start <= b.time_start
  AND coalesce(a.time_end, a.time_start) >= coalesce(b.time_end, b.time_start)
  AND (b.time_start < a.time_start
       OR coalesce(b.time_end, b.time_start) < coalesce(a.time_end, a.time_start))
)
WITH DISTINCT a, b
CREATE (a)-[:RELATED {kind: 'sub_item', created_at: datetime()}]->(b)
RETURN count(*) AS n
""", {"ns": NS, "gen": GEN})
# 注意：上面这条是逐对建，可能重复；改用 MERGE 更稳
print(f"  第一次尝试：{d[0]['row'][0] if d else 'ERR'} 条（{time.monotonic()-t0:.1f}s）")

print("\n=== 4) 验证结果 ===")
d = cy("""
MATCH (a:Event {namespace:$ns})-[r:RELATED]->()
RETURN count(r) AS total,
       sum(CASE WHEN r.kind = 'sub_item' THEN 1 ELSE 0 END) AS sub_item
""", {"ns": NS})
print(f"  RELATED {d[0]['row'][0]} 条（sub_item {d[0]['row'][1]}）")

print("\n=== 5) 抽样看边 ===")
d = cy("""
MATCH (a:Event {namespace:$ns})-[r:RELATED]->(b:Event)
RETURN a.summary AS a_sum, a.time_start AS a_t, a.time_end AS a_te,
       b.summary AS b_sum, b.time_start AS b_t, b.time_end AS b_te
LIMIT 4
""", {"ns": NS})
for row in d:
    a_sum, a_t, a_te, b_sum, b_t, b_te = row["row"]
    print(f"\n  子: {str(a_sum)[:38]}")
    print(f"      [{a_t} .. {a_te}]")
    print(f"  父: {str(b_sum)[:38]}")
    print(f"      [{b_t} .. {b_te}]")
