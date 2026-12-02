#!/usr/bin/env python3
"""重灌后的状态核实（spec 073/075/076 是否真的生效）。"""
import os
import base64
import json
import sqlite3
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.raw_quote import db_path_from_settings
from memory.services.weaviate_store import COLLECTION

NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
s = load_settings_from_project()
base = str(s.WEAVIATE_URL).rstrip("/")
auth = "Basic " + base64.b64encode(
    f"{s.NEO4J_USER}:{s.NEO4J_PASSWORD}".encode()).decode()


def gql(q):
    req = urllib.request.Request(
        f"{base}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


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
        return {"__error__": str(d["errors"])[:200]}
    return d["results"][0]["data"]


print("=" * 62)
print("1) 卡片与原文")
print("=" * 62)
d = gql('{ Aggregate { ' + COLLECTION
        + '(groupBy: ["namespace"]) { groupedBy { value } meta { count } } '
          '} }')
for r in (((d.get("data") or {}).get("Aggregate") or {})
          .get(COLLECTION) or []):
    val = (r.get("groupedBy") or {}).get("value")
    print(f"  {str(val):<24}{r.get('meta', {}).get('count', 0)} 张")
con = sqlite3.connect(f"file:{db_path_from_settings(s)}?mode=ro", uri=True)
n_raw = con.execute(
    "SELECT count(*) FROM raw_quote WHERE namespace=?", (NS,)).fetchone()[0]
sess = con.execute(
    "SELECT session_id, count(*) FROM raw_quote WHERE namespace=? "
    "GROUP BY session_id ORDER BY count(*) DESC", (NS,)).fetchall()
con.close()
print(f"  原文 {n_raw} 条，按 session：{dict(sess)}")

print()
print("=" * 62)
print("2) 图（spec 073 秒精度时间 + 子项边）")
print("=" * 62)
d = cy("""
MATCH (e:Event {namespace:$ns})
RETURN count(e) AS events,
       sum(CASE WHEN e.time_start IS NOT NULL THEN 1 ELSE 0 END) AS with_time,
       sum(CASE WHEN e.time_start < e.time_end THEN 1 ELSE 0 END) AS span
""", {"ns": NS})
if d and "__error__" not in d:
    ev, wt, sp = d[0]["row"]
    print(f"  Event {ev}，有秒精度时间 {wt}，跨消息 {sp}")
d = cy("MATCH (:Event {namespace:$ns})-[r:RELATED]->() "
       "RETURN count(r) AS n", {"ns": NS})
print(f"  RELATED（子项边）：{d[0]['row'][0] if d and '__error__' not in d else '?'}")

print()
print("=" * 62)
print("3) spec 076 延伸节点（Satellite）")
print("=" * 62)
d = cy("""
MATCH (p:Person {namespace:$ns})-[r:EXTENDS]->(sat:Satellite)
RETURN count(r) AS edges, count(DISTINCT sat) AS nodes,
       collect(DISTINCT p.name)[0..5] AS who
""", {"ns": NS})
if d and "__error__" not in d:
    e, n, who = d[0]["row"]
    print(f"  EXTENDS 边 {e}，Satellite 节点 {n}")
    print(f"  涉及主体：{who}")
    if e:
        d2 = cy("""
        MATCH (p:Person {namespace:$ns})-[r:EXTENDS]->(sat:Satellite)
        RETURN p.name AS who, r.relation AS rel,
               sat.name AS sn, sat.state AS st, r.reliability AS reli
        ORDER BY r.reliability DESC LIMIT 8
        """, {"ns": NS})
        for row in d2:
            who_, rel, sn, st, reli = row["row"]
            print(f"    ({who_})-[{rel} reli={reli}]->({sn} state={st})")

print()
print("=" * 62)
print("4) attention 表")
print("=" * 62)
from memory.services.entity_attention import AttentionStore, db_path_for  # noqa: E402

atts = AttentionStore(db_path_for(s)).list_all(NS)
print(f"  {len(atts)} 条：{[(a.name, a.attention) for a in atts]}")
