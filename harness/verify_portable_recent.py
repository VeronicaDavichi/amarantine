#!/usr/bin/env python3
"""【验证】便携式最近在忙什么东西 —— 全链路实测。

严格按【验证】约定：编号步骤 + 每步真实返回 + 术语来源标注。
"""
import os
import base64
import json
import sqlite3
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.labeler import bootstrap_dictionary
from memory.services.local_paths import load_settings_from_project

# namespace 从环境/配置取（**不要硬编码占位符**）。
# `qq-10000000001-v2` 是脱敏假名，用它查询永远返回 0，
# 看起来像「数据没写进去」——这个坑犯过多次（见 spec 073/075 记录）。
NS = os.environ.get("MEMORY_NAMESPACE") or str(
    getattr(load_settings_from_project(), "MEMORY_NAMESPACE", "")) \
    or "qq-10000000001-v2"
s = load_settings_from_project()
NEO = "http://127.0.0.1:7474/db/neo4j/tx/commit"
WBASE = str(s.WEAVIATE_URL).rstrip("/")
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
        return {"__error__": str(d["errors"])[:300]}
    return d["results"][0]["data"]


def gql(q):
    req = urllib.request.Request(
        f"{WBASE}/v1/graphql", data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=300).read())


print("=" * 70)
print("第 1 步：环境检查")
print("=" * 70)
import subprocess
r = subprocess.run(
    ["docker", "ps", "--format", "{{.Names}} {{.Status}}"],
    capture_output=True, text=True, timeout=60)
lines = [x for x in r.stdout.splitlines() if "amarantine" in x.lower()
         or "weaviate" in x.lower() or "neo4j" in x.lower()]
print(f"  容器：{lines if lines else '（未匹配 amarantine 关键字）'}")
try:
    code = urllib.request.urlopen(
        f"{WBASE}/v1/.well-known/ready", timeout=10).status
    print(f"  Weaviate ready: HTTP {code}")
except Exception as exc:  # noqa: BLE001
    print(f"  Weaviate: 不可用 {exc}")
d = cy("RETURN 1 AS ok")
print(f"  Neo4j: {'可用' if d and '__error__' not in d else '不可用 ' + str(d)}")

print()
print("=" * 70)
print("第 2 步：确认「便携式」在图里是什么（术语来源：实体名）")
print("=" * 70)
print("  检索词：便携式  【来源：用户原话里的实体名】")
d = cy("""
MATCH (n)
WHERE n.namespace = $ns AND n.name CONTAINS '便携式'
RETURN labels(n) AS labels, n.name AS name,
       count { (n)-[:INVOLVES|MENTIONS]-(:Event) } AS degree
ORDER BY degree DESC
""", {"ns": NS})
if isinstance(d, dict):
    print(f"  ERR: {d}")
else:
    print(f"  命中 {len(d)} 个节点：")
    for row in d:
        labs, name, deg = row["row"]
        print(f"    labels={labs}  name={name!r}  连的事件数={deg}")

print()
print("=" * 70)
print("第 3 步：图谱查「便携式🦆🍗」最近涉及的事件")
print("=" * 70)
print("  检索词：便携式🦆🍗  【来源：第 2 步查到的实体全名】")
d = cy("""
MATCH (p {namespace: $ns, name: $name})-[:INVOLVES]-(e:Event {namespace: $ns})
WHERE e.time_start IS NOT NULL
RETURN e.event_id AS eid, e.summary AS sm,
       e.time_start AS ts, e.time_end AS te,
       p.name AS pn
ORDER BY e.time_start DESC
""", {"ns": NS, "name": "便携式🦆🍗"})
if isinstance(d, dict):
    print(f"  ERR: {d}")
else:
    print(f"  返回 {len(d)} 条（按时间倒序，取前 12 条展示）：")
    for row in d[:12]:
        eid, sm, ts, te, pn = row["row"]
        print(f"    {str(ts)[:19]}  {eid}  {str(sm)[:52]}")

print()
print("=" * 70)
print("第 4 步：主格边（便携式主导的事）+ 从属值")
print("=" * 70)
d = cy("""
MATCH (p:Person {namespace: $ns, name: $name})-[r:INVOLVES]->(e:Event {namespace: $ns})
WHERE e.time_start IS NOT NULL
RETURN e.event_id AS eid, r.subordination AS sub, e.summary AS sm,
       e.time_start AS ts
ORDER BY e.time_start DESC
LIMIT 10
""", {"ns": NS, "name": "便携式🦆🍗"})
if isinstance(d, dict):
    print(f"  ERR: {d}")
else:
    print(f"  主格边 {len(d)} 条：")
    for row in d:
        eid, sub, sm, ts = row["row"]
        print(f"    sub={sub}  {str(ts)[:19]}  {str(sm)[:48]}")

print()
print("=" * 70)
print("第 5 步：宾格边（便携式被影响的事）")
print("=" * 70)
d = cy("""
MATCH (e:Event {namespace: $ns})-[r:INVOLVES]->(p {namespace: $ns, name: $name})
WHERE e.time_start IS NOT NULL
RETURN e.event_id AS eid, r.subordination AS sub, e.summary AS sm,
       e.time_start AS ts
ORDER BY e.time_start DESC
LIMIT 10
""", {"ns": NS, "name": "便携式🦆🍗"})
if isinstance(d, dict):
    print(f"  ERR: {d}")
else:
    print(f"  宾格边 {len(d)} 条：")
    for row in d:
        eid, sub, sm, ts = row["row"]
        print(f"    sub={sub}  {str(ts)[:19]}  {str(sm)[:48]}")
