#!/usr/bin/env python3
"""分析 ACTION 层：它是什么、质量如何、召回里做什么（spec 071 复盘）。"""
import os
import base64
import json
import sys
import urllib.request
from collections import Counter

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
        raise SystemExit(str(d["errors"])[:400])
    return d["results"][0]["data"]


print("=== 1) 备份里的 ACTION 层长什么样 ===")
import glob
f = sorted(glob.glob("/mnt/e/PycharmProjects/amarantine/backups/graph-qq-10000000001-v2-*.json"))[-1]
d = json.load(open(f, encoding="utf-8"))

actions_nodes = [n for n in d["nodes"] if "Action" in n["labels"]]
print(f"  Action 节点 {len(actions_nodes)} 个（按 verb 共享）")
verbs = Counter(n["props"].get("verb") or "?" for n in actions_nodes)
for v, n in verbs.most_common(12):
    print(f"    {v:<12}{n}")

action_edges = [e for e in d["edges"] if e["type"] == "ACTION"]
print(f"\n  ACTION 边 {len(action_edges)} 条")
# 每条边带 primary / patient
prim = sum(1 for e in action_edges if e["props"].get("primary"))
has_patient = sum(1 for e in action_edges if e["props"].get("patient"))
print(f"    primary=true: {prim} 条（{prim/max(1,len(action_edges)):.1%}）")
print(f"    带了 patient: {has_patient} 条（{has_patient/max(1,len(action_edges)):.1%}）")

verb_of_edge = Counter()
for e in action_edges:
    verb_of_edge[e["end"]["props"].get("verb") or "?"] += 1
print("\n  边最多的动词：")
for v, n in verb_of_edge.most_common(12):
    print(f"    {v:<12}{n}")

print("\n=== 2) graph_search 里 ACTION 怎么用 ===")
import inspect  # noqa: E402

from memory.services import graph_search  # noqa: E402

src = inspect.getsource(graph_search)
lines = src.splitlines()
for i, ln in enumerate(lines):
    if "ACTION" in ln and ("MATCH" in ln or "扩展" in ln or "动作" in ln):
        lo, hi = max(0, i - 2), min(len(lines), i + 4)
        print(f"  --- 第 {i+1} 行附近 ---")
        for j in range(lo, hi):
            print(f"    {lines[j].strip()[:78]}")

print("\n=== 3) 现在图里 ACTION 是不是真没了 ===")
d2 = cy("MATCH (a:Action) WHERE a.namespace=$ns RETURN count(*) AS n", {"ns": NS})
d3 = cy("MATCH ()-[r:ACTION]->() WHERE startNode(r).namespace=$ns "
        "RETURN count(*) AS n", {"ns": NS})
print(f"  Action 节点 {d2[0]['row'][0]} / ACTION 边 {d3[0]['row'][0]}")

print("\n=== 4) Weaviate schema 到底缺什么 ===")
from memory.services.weaviate_store import _PROPERTIES  # noqa: E402

names = {p["name"] for p in _PROPERTIES}
print(f"  已定义 {len(names)} 个属性")
for want in ("actions",):
    print(f"  {want}: {'有' if want in names else '**缺**'}")
