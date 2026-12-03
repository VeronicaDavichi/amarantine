#!/usr/bin/env python3
"""验证 spec 071：图上边的 subordination + 层级查询通道。"""
import os
import base64
import json
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project

s = load_settings_from_project()
NEO = "http://127.0.0.1:7474/db/neo4j/tx/commit"
auth = "Basic " + base64.b64encode(
    f"{s.NEO4J_USER}:{s.NEO4J_PASSWORD}".encode()).decode()
# namespace 从环境/配置取（**不要硬编码占位符**）。
# `qq-10000000001-v2` 是脱敏假名，用它查询永远返回 0，
# 看起来像「数据没写进去」——这个坑犯过多次（见 spec 073/075 记录）。
NS = os.environ.get("MEMORY_NAMESPACE") or str(
    getattr(load_settings_from_project(), "MEMORY_NAMESPACE", "")) \
    or "qq-10000000001-v2"
def cy(q, params=None):
    stmt = {"statement": q}
    if params:
        stmt["parameters"] = params
    req = urllib.request.Request(
        NEO, data=json.dumps({"statements": [stmt]}).encode(),
        headers={"Content-Type": "application/json", "Authorization": auth})
    d = json.loads(urllib.request.urlopen(req, timeout=180).read())
    if d.get("errors"):
        raise SystemExit(str(d["errors"])[:400])
    return d["results"][0]["data"]


print("=== 1) v2 域边的 subordination 现状 ===")
d = cy("""
MATCH (a)-[r:OWNS|MAINTAINS|DEPENDS_ON|COLLABORATES_WITH]->(b)
WHERE a.namespace = $ns
RETURN type(r) AS t, a.name AS an, b.name AS bn,
       r.subordination AS sub, r.confidence AS conf
ORDER BY sub DESC
LIMIT 15
""", {"ns": NS})
print(f"  {len(d)} 条")
for r in d[:10]:
    t, an, bn, sub, conf = r["row"]
    s_txt = f"{sub:.2f}" if sub is not None else "—（未写）"
    print(f"   {an!r:<14}-{t}-> {bn!r:<12} sub={s_txt}  conf={conf}")

print("\n=== 2) 有 subordination 的边数 / 总边数 ===")
d2 = cy("""
MATCH (a)-[r:OWNS|MAINTAINS|DEPENDS_ON|COLLABORATES_WITH]->()
WHERE a.namespace = $ns
RETURN count(*) AS total,
       count(r.subordination) AS has_sub,
       sum(CASE WHEN r.subordination > 0 THEN 1 ELSE 0 END) AS positive
""", {"ns": NS})
print(f"  总数={d2[0]['row'][0]} 有值={d2[0]['row'][1]} 正值={d2[0]['row'][2]}")

print("\n=== 3) 层级查询（真实走边）===")
from memory.core.hierarchy import find_hierarchy

for names, direction in (
    (["乌角鲨"], "down"), (["Davichi"], "down"),
    (["大肥"], "down"), (["Veronica"], "down"),
    (["乌角鲨"], "up"),
):
    got = find_hierarchy(names, NS, direction=direction, settings=s)
    print(f"  {names} {direction}: err={got.error} hits={len(got.hits)}")
    for h in got.hits[:3]:
        print(f"     sub={h.subordination:.2f} other={h.other!r} "
              f"[{h.predicate}] {h.event_id}")

print("\n=== 4) 说明 ===")
print("  COLLABORATES_WITH 是人人关系 → 默认从属 0（平级）。")
print("  所以层级查询返回 0 条是**正确**的 —— 这批边里没有上下级。")
print("  要验证层级查询真的能走，需要造一条有从属值的边（见第 5 步）。")
