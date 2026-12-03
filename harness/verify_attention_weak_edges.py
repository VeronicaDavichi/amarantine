#!/usr/bin/env python3
"""【验证】attention 越高，弱边是否越多？

## 先确认数据可测性

1. attention 表里有多少条
2. 每条 attention 对应节点在图上的度数
3. 「弱边」怎么量化

## 弱边的量化口径（先定义，避免先有结论再挑指标）

| 口径 | 含义 |
|---|---|
| `degree` | 节点连的边总数 |
| `weak_ratio` | 从属值 `< 0.5` 的边占比（低强度 = 弱） |
| `event_degree` | 连的事件数 |
| `satellite_degree` | 连的延伸节点数（EXTENDS） |
"""
import os
import base64
import json
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.entity_attention import AttentionStore, db_path_for
from memory.services.local_paths import load_settings_from_project

NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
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


print("=" * 68)
print("第 1 步：attention 表里有什么")
print("=" * 68)
store = AttentionStore(db_path_for(s))
rows = store.list_all(NS)
print(f"  {NS} 的 attention 记录：{len(rows)} 条")
for a in rows:
    print(f"    {a.name!r:<24}attention={a.attention:.2f}  "
          f"note={str(getattr(a, 'note', ''))[:30]!r}")

print("\n  其它域：")
d = cy("RETURN 1 AS ok")
for ns in ("qq-10000000001", "njzq-dingtalk"):
    try:
        print(f"    {ns}: {len(store.list_all(ns))} 条")
    except Exception as exc:  # noqa: BLE001
        print(f"    {ns}: 读取失败 {exc}")

print()
print("=" * 68)
print("第 2 步：这些名字在图上的度数")
print("=" * 68)
for a in rows:
    d = cy("""
    MATCH (n {namespace:$ns, name:$name})
    OPTIONAL MATCH (n)-[r]-(x)
    RETURN count(DISTINCT x) AS neighbors,
           count(r) AS edges,
           sum(CASE WHEN r.subordination IS NOT NULL
                    THEN 1 ELSE 0 END) AS with_sub,
           sum(CASE WHEN r.subordination < 0.5
                    THEN 1 ELSE 0 END) AS weak_sub
    """, {"ns": NS, "name": a.name})
    if d:
        nb, ed, ws, weak = d[0]["row"]
        print(f"    {a.name!r:<24}att={a.attention:.2f}  "
              f"邻居 {nb}  边 {ed}  带从属 {ws}  弱边(<0.5) {weak}")

print()
print("=" * 68)
print("第 3 步：全库「度数 vs 是否有 attention」的分布")
print("=" * 68)
d = cy("""
MATCH (n:Person {namespace:$ns})
OPTIONAL MATCH (n)-[r]-(x)
WITH n, count(DISTINCT x) AS deg
RETURN min(deg) AS mn, max(deg) AS mx, avg(deg) AS av,
       sum(CASE WHEN deg >= 50 THEN 1 ELSE 0 END) AS ge50,
       sum(CASE WHEN deg >= 20 AND deg < 50 THEN 1 ELSE 0 END) AS b20_50,
       sum(CASE WHEN deg < 20 THEN 1 ELSE 0 END) AS lt20,
       count(n) AS total
""", {"ns": NS})
if d:
    mn, mx, av, ge50, b20, lt20, total = d[0]["row"]
    print(f"  Person {total} 个：度数 min={mn} max={mx} avg={av:.1f}")
    print(f"    ≥50：{ge50}   20-49：{b20}   <20：{lt20}")
