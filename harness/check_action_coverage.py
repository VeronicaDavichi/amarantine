#!/usr/bin/env python3
"""为什么 ACTION 只剩 516 条？（它决定语义关系能不能建出来）"""
import base64
import json
import os
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project
from memory.services.weaviate_store import COLLECTION, decode_actions

s = load_settings_from_project()
NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(s, "MEMORY_NAMESPACE", "")) or "")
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
    return d["results"][0]["data"] if not d.get("errors") else []


# 1) 卡片的 actions 字段覆盖率
rows: list[dict] = []
offset = 0
while True:
    q = ('{ Get { ' + COLLECTION
         + f'(where: {{path:["namespace"], operator: Equal, '
           f'valueText: "{NS}"}}, limit: 500, offset: {offset}) '
         + "{ event_id session_id actions } } }")
    d = gql(q)
    got = ((d.get("data") or {}).get("Get") or {}).get(COLLECTION) or []
    if not got:
        break
    rows.extend(got)
    if len(got) < 500:
        break
    offset += 500

with_actions = [r for r in rows if decode_actions(r.get("actions"))]
print(f"卡片 {len(rows)} 张，**有 actions 的 {len(with_actions)}**"
      f"（{len(with_actions)/max(1,len(rows)):.1%}）")

# 按 session 拆
from collections import Counter  # noqa: E402

tot = Counter()
ok = Counter()
for r in rows:
    sid = str(r.get("session_id"))
    tot[sid] += 1
    if decode_actions(r.get("actions")):
        ok[sid] += 1
print("\n按会话：")
for sid, n in tot.most_common(8):
    print(f"  {sid:<24}{ok[sid]:>5}/{n:<5}{ok[sid]/max(1,n):>6.1%}")

# 2) 图上的 ACTION 边
d = cy("MATCH ()-[r:ACTION]->() WHERE startNode(r).namespace=$ns "
       "RETURN count(r) AS n", {"ns": NS})
print(f"\n图上 ACTION 边：{d[0]['row'][0] if d else '?'}")

# 3) 有 ACTION 边的卡
d = cy("MATCH (e:Event {namespace:$ns})-[:ACTION]->() RETURN "
       "count(DISTINCT e) AS n", {"ns": NS})
print(f"有 ACTION 边的卡：{d[0]['row'][0] if d else '?'}")
