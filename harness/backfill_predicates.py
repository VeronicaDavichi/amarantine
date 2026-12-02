#!/usr/bin/env python3
"""给已有的 EXTENDS 边补归一谓词（spec 078），并验证聚合查询可用。"""
import os
import base64
import json
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.satellite import PREDICATES, normalize_predicate
from memory.services.local_paths import load_settings_from_project

NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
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
        print("  ERR:", str(d["errors"])[:300])
        return []
    return d["results"][0]["data"]


print("=== 1) 现有边（还没有 predicate）===")
rows = cy("""
MATCH (p)-[r:EXTENDS]->(sat:Satellite)
WHERE p.namespace = $ns
RETURN elementId(r) AS rid, r.relation AS rel, r.predicate AS pred
""", {"ns": NS})
print(f"  {len(rows)} 条")

print("\n=== 2) 按 relation 归一后补写 ===")
updates = []
mapping = {}
for row in rows:
    rid, rel, pred = row["row"]
    if pred:
        continue
    p2 = normalize_predicate(rel)
    mapping[rel] = p2
    updates.append({"rid": rid, "pred": p2})

if updates:
    cy("""
    UNWIND $rows AS r
    MATCH ()-[e:EXTENDS]->() WHERE elementId(e) = r.rid
    SET e.predicate = r.pred
    RETURN count(*) AS n
    """, {"rows": updates})
print(f"  补写 {len(updates)} 条")
print("  映射：")
for rel, pred in sorted(mapping.items()):
    print(f"    {rel!r:<26}-> {pred}")

print("\n=== 3) 验证：按谓词聚合 ===")
rows = cy("""
MATCH (p)-[r:EXTENDS]->(sat:Satellite)
WHERE p.namespace = $ns
RETURN r.predicate AS pred, count(*) AS n,
       collect(DISTINCT sat.name)[0..4] AS targets
ORDER BY n DESC
""", {"ns": NS})
print(f"  {'谓词':<12}{'边数':>5}  目标")
for row in rows:
    pred, n, targets = row["row"]
    print(f"  {str(pred):<12}{n:>5}  {targets}")

print("\n=== 4) 谓词合法性 ===")
bad = [r["row"][0] for r in rows if r["row"][0] not in PREDICATES]
print(f"  集合外谓词：{bad or '无 ✓'}")

print("\n=== 5) 一个真正的聚合问题：谁没有主人 ===")
rows = cy("""
MATCH (p)-[r:EXTENDS {predicate: 'OWNER'}]->(sat:Satellite)
WHERE p.namespace = $ns
RETURN p.name AS who, sat.name AS owner, sat.state AS state
""", {"ns": NS})
for row in rows:
    who, owner, state = row["row"]
    print(f"  {who} 的 {owner}：state={state}")
