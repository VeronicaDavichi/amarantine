#!/usr/bin/env python3
"""真库验证：高 attention 主体 → 延伸节点（spec 076）。

## 场景（用户的例子）

a 的 attention 很高：
  b：「a你发什么疯，你妈死了」
  a：「我妈早死了你这骂不到我」

预期：
- 事件层面：a、b 都参与骂战（INVOLVES）
- **延伸节点**：`a -[:EXTENDS {relation:'母亲'}]-> (:Satellite {name:'母亲', state:'已死亡'})`
- 延伸节点**不参与**事件（没有 INVOLVES/MENTIONS）
"""
import base64
import json
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.satellite import SatelliteFact
from memory.services.entity_attention import AttentionStore, db_path_for
from memory.services.local_paths import load_settings_from_project
from memory.services.satellite_graph import (
    satellite_key,
    write_satellite_edges,
)

NS = "verify076"
s = load_settings_from_project()
NEO = "http://127.0.0.1:7474/db/neo4j/tx/commit"
auth = "Basic " + base64.b64encode(
    f"{s.NEO4J_USER}:{s.NEO4J_PASSWORD}".encode()).decode()


def cy(q, params=None):
    st = {"statement": q}
    if params:
        st["parameters"] = params
    req = urllib.request.Request(
        NEO, data=json.dumps({"statements": [st]}).encode(),
        headers={"Content-Type": "application/json", "Authorization": auth})
    d = json.loads(urllib.request.urlopen(req, timeout=300).read())
    if d.get("errors"):
        print("  ERR:", str(d["errors"])[:300])
        return []
    return d["results"][0]["data"]


def cleanup():
    cy("MATCH (n {namespace:$ns}) DETACH DELETE n", {"ns": NS})


cleanup()

print("=== 1) 造主体 a，并设高 attention ===")
cy("""
MERGE (p:Person {namespace:$ns, key:'a'})
SET p.name = 'a'
RETURN count(*)
""", {"ns": NS})
store = AttentionStore(db_path_for(s))
store.set(NS, "a", 0.9, note="用户很在意", decided_by="user")
got = store.get(NS, "a")
print(f"  a 的 attention = {got.attention}")

print("\n=== 2) 检出主体（只有 attention 达标的才做）===")
from memory.core.satellite import pick_subjects  # noqa: E402

print(f"  pick_subjects(['a','b']) = {pick_subjects(['a','b'], NS, settings=s)}")
print(f"  pick_subjects(['b','c']) = {pick_subjects(['b','c'], NS, settings=s)}")

print("\n=== 3) 写延伸节点 ===")
facts = [SatelliteFact(subject="a", relation="母亲", name="母亲",
                       state="已死亡")]
print(f"  key = {satellite_key(facts[0])!r}")

from neo4j import GraphDatabase  # noqa: E402

drv = GraphDatabase.driver(str(s.NEO4J_URI),
                           auth=(str(s.NEO4J_USER), str(s.NEO4J_PASSWORD)))
with drv.session() as session:
    n = write_satellite_edges(session, namespace=NS, facts=facts,
                              created_at="2026-12-01T00:00:00+00:00")
drv.close()
print(f"  写入 {n} 条")

print("\n=== 4) 验证图结构 ===")
rows = cy("""
MATCH (p:Person {namespace:$ns})-[r:EXTENDS]->(sat:Satellite)
RETURN p.name AS who, r.relation AS rel, sat.name AS sat_name,
       sat.state AS state, labels(sat) AS labs
""", {"ns": NS})
print(f"  EXTENDS 边 {len(rows)} 条：")
for row in rows:
    who, rel, sat_name, state, labs = row["row"]
    print(f"    ({who})-[EXTENDS {{{rel}}}]->({labs} name={sat_name!r} "
          f"state={state!r})")

print("\n=== 5) 关键断言：延伸节点不参与事件 ===")
d = cy("""
MATCH (sat:Satellite {namespace:$ns})
RETURN count { (sat)-[:INVOLVES|MENTIONS]-(:Event) } AS event_links,
       count { (sat)-[:RELATED]-(:Event) } AS related_links
""", {"ns": NS})
if d:
    print(f"  Satellite 连到事件：INVOLVES/MENTIONS={d[0]['row'][0]}  "
          f"RELATED={d[0]['row'][1]}")

print("\n=== 6) 重复写不膨胀 ===")
drv = GraphDatabase.driver(str(s.NEO4J_URI),
                           auth=(str(s.NEO4J_USER), str(s.NEO4J_PASSWORD)))
with drv.session() as session:
    write_satellite_edges(session, namespace=NS, facts=facts,
                          created_at="2026-12-01T01:00:00+00:00")
drv.close()
d = cy("MATCH (:Person {namespace:$ns})-[r:EXTENDS]->() "
       "RETURN count(r) AS n", {"ns": NS})
print(f"  重写后 EXTENDS 边 {d[0]['row'][0] if d else '?'} 条（应为 1）")

print("\n=== 7) 状态更新（SET 覆盖）===")
facts2 = [SatelliteFact(subject="a", relation="母亲", name="母亲",
                        state="已确认死亡")]
drv = GraphDatabase.driver(str(s.NEO4J_URI),
                           auth=(str(s.NEO4J_USER), str(s.NEO4J_PASSWORD)))
with drv.session() as session:
    write_satellite_edges(session, namespace=NS, facts=facts2,
                          created_at="2026-12-01T02:00:00+00:00")
drv.close()
d = cy("MATCH (:Person {namespace:$ns})-[r:EXTENDS]->(sat:Satellite) "
       "RETURN sat.state AS st, count(r) AS n", {"ns": NS})
for row in d:
    print(f"  state={row['row'][0]!r}  边数={row['row'][1]}")

cleanup()
store.delete(NS, "a")
print(f"\n已清理 {NS}")
