#!/usr/bin/env python3
"""清空前导出 Person 名单（重建图时还原 kind 用）。

## 为什么必须先做

Weaviate 的 `entity_names` 只是一个名字数组，**不存 kind**
（person / topic / place / org / event）。

重建图时如果全当 topic，人物就会进 `MENTIONS` 而不是 `INVOLVES` ——
那会毁掉图的核心结构（「这张卡涉及哪些人」）。

所以清空前必须把「哪些名字是 Person」导出来，重建时按名单还原。
"""
from __future__ import annotations

import base64
import json
import os
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project

NS = sys.argv[1] if len(sys.argv) > 1 else os.environ.get(
    "MEMORY_NAMESPACE", "qq-10000000001-v2")
OUT = f"/mnt/e/PycharmProjects/amarantine/backups/persons-{NS}.json"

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
        raise SystemExit(str(d["errors"])[:500])
    return d["results"][0]["data"]


print(f"=== 导出 {NS} 的 Person 名单 ===")
rows = cy("""
MATCH (p:Person) WHERE p.namespace = $ns
RETURN p.name AS name, count(*) AS n
ORDER BY n DESC
""", {"ns": NS})
persons = [r["row"][0] for r in rows if r["row"][0]]
print(f"  Person {len(persons)} 个")

# 也导出其它 kind（Entity 节点不知道具体是 topic/place/org，统一按 Entity 还原）
rows2 = cy("""
MATCH (e:Entity) WHERE e.namespace = $ns
RETURN e.name AS name, count(*) AS n
ORDER BY n DESC
""", {"ns": NS})
entities = [r["row"][0] for r in rows2 if r["row"][0]]
print(f"  Entity {len(entities)} 个")

# 两端都出现的名字（Person 优先）
both = sorted(set(persons) & set(entities))
print(f"  同时出现在两边：{len(both)} 个（重建时按 Person 处理）")

payload = {
    "namespace": NS,
    "persons": sorted(persons),
    "entities": sorted(entities),
    "overlap": both,
}
os.makedirs(os.path.dirname(OUT), exist_ok=True)
with open(OUT, "w", encoding="utf-8") as f:
    json.dump(payload, f, ensure_ascii=False, indent=1)
print(f"\n写出 {OUT}")

with open(OUT, encoding="utf-8") as f:
    back = json.load(f)
assert len(back["persons"]) == len(persons)
print(f"✓ 回读校验：{len(back['persons'])} Person / {len(back['entities'])} Entity")
