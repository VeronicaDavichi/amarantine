#!/usr/bin/env python3
"""【验证】第 1/2 步 + 第 6/7 步：recall 结果与原话。"""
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
from memory.services.raw_quote import RawQuoteStore, db_path_from_settings
from memory.services.weaviate_store import COLLECTION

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
print("第 2 步（重跑）：确认「便携式」在图里是什么")
print("=" * 70)
print("  检索词：便携式  【来源：用户原话里的实体名】")
d = cy("""
MATCH (n)
WHERE n.namespace = $ns AND n.name CONTAINS '便携式'
RETURN labels(n) AS labels, n.name AS name,
       count { (n)-[:INVOLVES|MENTIONS]-(:Event) } AS degree
ORDER BY degree DESC
""", {"ns": NS})
print(f"  命中 {len(d)} 个节点：")
for row in d:
    labs, name, deg = row["row"]
    print(f"    labels={labs}  name={name!r}  连的事件数={deg}")

print()
print("=" * 70)
print("第 6 步：去重后的事件列表（按时间倒序，前 15 条）")
print("=" * 70)
d = cy("""
MATCH (p {namespace: $ns, name: $name})-[:INVOLVES]-(e:Event {namespace: $ns})
WHERE e.time_start IS NOT NULL
RETURN DISTINCT e.event_id AS eid, e.time_start AS ts, e.summary AS sm
ORDER BY ts DESC
LIMIT 15
""", {"ns": NS, "name": "便携式🦆🍗"})
print(f"  返回 {len(d)} 条：")
for row in d:
    eid, ts, sm = row["row"]
    print(f"    {str(ts)[:19]}  {eid}  {str(sm)[:56]}")

print()
print("=" * 70)
print("第 7 步：最近 5 件事的**原文**（验证摘要是否忠于原话）")
print("=" * 70)
eids = [row["row"][0] for row in d[:5]]
q = ('{ Get { ' + COLLECTION
     + '(where: {operator: Or, operands: ['
     + ", ".join(f'{{path:["event_id"], operator: Equal, valueText: "{e}"}}'
                 for e in eids)
     + ']}) { event_id raw_quote_ids summary } } }')
got = gql(q)
rows = ((got.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
store = RawQuoteStore(db_path_from_settings(s))
for r in rows:
    texts = store.texts_for(NS, [str(x) for x in r["raw_quote_ids"]]) \
        if hasattr(store, "texts_for") else []
    print(f"\n  {r['event_id']}")
    print(f"    摘要：{str(r.get('summary'))[:70]}")
    for t in texts[:4]:
        print(f"    原文：{str(t)[:78]}")

print()
print("=" * 70)
print("第 8 步：走真实 recall，看系统答什么")
print("=" * 70)
bootstrap_dictionary(NS, s)
from memory.services.recall import recall  # noqa: E402

for qq in ("便携式最近在忙什么东西", "便携式在忙什么"):
    r = recall(qq, namespace=NS, settings=s)
    tr = r.trace or {}
    print(f"\n  query={qq!r}")
    print(f"    意图：provenance={tr.get('provenance_intent')!r} "
          f"original={tr.get('original_lookup')} "
          f"detail={tr.get('detail_carried')}")
    print(f"    通道：{tr.get('channels')}")
    print(f"    材料 {len(r.materials or [])} 条，前 6：")
    for m in (r.materials or [])[:6]:
        print(f"      [{m.get('score', 0):.3f}] {str(m.get('summary'))[:56]}")
