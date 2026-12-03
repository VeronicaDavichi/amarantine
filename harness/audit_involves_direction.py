#!/usr/bin/env python3
"""INVOLVES 的方向与 subordination 现状 —— 决定「主宾」能不能用。

用户想用「事情做桥接 + 主宾处理」替代语义关系。
前提是主格/宾格边存在。实测主格边 0 条，先查清。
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


print(f"域：{NS}")
print("=" * 66)
print("INVOLVES 按方向")
print("=" * 66)
rows = cy("""
MATCH (x:Person {namespace:$ns})-[r:INVOLVES]->(y:Event {namespace:$ns})
RETURN count(r) AS person_to_event, sum(CASE WHEN r.subordination IS NOT NULL
       THEN 1 ELSE 0 END) AS with_sub
""", {"ns": NS})
if rows:
    print(f"  Person→Event（主格）：{rows[0]['row'][0]}，"
          f"带 subordination {rows[0]['row'][1]}")

rows = cy("""
MATCH (x:Event {namespace:$ns})-[r:INVOLVES]->(y:Person {namespace:$ns})
RETURN count(r) AS event_to_person, sum(CASE WHEN r.subordination IS NOT NULL
       THEN 1 ELSE 0 END) AS with_sub
""", {"ns": NS})
if rows:
    print(f"  Event→Person（宾格）：{rows[0]['row'][0]}，"
          f"带 subordination {rows[0]['row'][1]}")

print()
print("=" * 66)
print("ACTION 边上的主宾（spec 071 设计的载体）")
print("=" * 66)
rows = cy("""
MATCH (e:Event {namespace:$ns})-[r:ACTION]->(a:Action)
RETURN count(r) AS n,
       sum(CASE WHEN r.patient IS NOT NULL THEN 1 ELSE 0 END) AS with_patient,
       sum(CASE WHEN r.subordination IS NOT NULL THEN 1 ELSE 0 END) AS with_sub
""", {"ns": NS})
if rows:
    n, wp, ws = rows[0]["row"]
    print(f"  ACTION 边 {n}，带 patient {wp}，带 subordination {ws}")

print()
print("=" * 66)
print("结论")
print("=" * 66)
print("  用户的「事件桥接 + 主宾」需要：Person-[主格]->Event-[宾格]->Person")
print("  现在只有 Event→Person 一个方向 → **主宾不对称，无法表达「A 对 B」**")
