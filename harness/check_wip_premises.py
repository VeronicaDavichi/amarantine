#!/usr/bin/env python3
"""核实 063/065/069/070 的前提现状 —— 它们的结论都建立在旧数据上。"""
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
        print("  ERR:", str(d["errors"])[:160])
        return []
    return d["results"][0]["data"]


print(f"域：{NS}")
print("=" * 62)
print("1) 图规模与边类型（069/070 的前提）")
print("=" * 62)
for r in cy("MATCH (a {namespace:$ns})-[e]->() "
            "RETURN type(e) AS t, count(*) AS n ORDER BY n DESC",
            {"ns": NS}):
    print(f"  {r['row'][0]:<20}{r['row'][1]}")

print()
print("2) 语义关系边（069 C 语义扩展 / 070 交集并集 都靠它）")
print("=" * 62)
SEM = ("OWNS", "MAINTAINS", "DEPENDS_ON", "COLLABORATES_WITH",
       "ALIAS_OF", "RELATES_TO")
for t in SEM:
    rows = cy(f"MATCH ()-[e:{t}]->() WHERE startNode(e).namespace=$ns "
              "RETURN count(e) AS n", {"ns": NS})
    n = rows[0]["row"][0] if rows else "?"
    flag = "  ← 空" if n == 0 else ""
    print(f"  {t:<20}{n}{flag}")

print()
print("3) 有语义关系的实体（070 交集需要至少 2 个实体的卡）")
print("=" * 62)
rows = cy("""
MATCH (a {namespace:$ns})-[e:OWNS|MAINTAINS|DEPENDS_ON|COLLABORATES_WITH]->(b)
WITH a, count(b) AS deg
RETURN count(a) AS nodes, sum(deg) AS edges, max(deg) AS max_deg
""", {"ns": NS})
if rows:
    print(f"  参与语义边的节点 {rows[0]['row'][0]}，"
          f"边 {rows[0]['row'][1]}，最大出度 {rows[0]['row'][2]}")

print()
print("4) 卡片规模（063 主题型评测 / 065 importance 的前提）")
print("=" * 62)
rows = cy("MATCH (e:Event {namespace:$ns}) RETURN count(e) AS n", {"ns": NS})
print(f"  Event {rows[0]['row'][0] if rows else '?'}")

print()
print("5) 延伸节点（spec 076-078 的产物）")
print("=" * 62)
rows = cy("MATCH ()-[r:EXTENDS]->() WHERE startNode(r).namespace=$ns "
          "RETURN count(r) AS n", {"ns": NS})
print(f"  EXTENDS {rows[0]['row'][0] if rows else 0}")
