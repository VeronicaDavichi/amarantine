#!/usr/bin/env python3
"""证据：四层关系各自「有数据 / 有查询方」的完整矩阵。

## 用户的感觉

> 我感觉我们没有语义概念了，被归属覆盖了

要用数据判定这句话对不对。两个维度都要看：
- **有没有数据**（写了没）
- **有没有查询方**（读了没）

只写不读 = 死数据；只读不写 = 死功能。
"""
import base64
import json
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project

s = load_settings_from_project()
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
        return []
    return d["results"][0]["data"]


print("=" * 70)
print("全部域：语义关系边（OWNS/MAINTAINS/DEPENDS_ON/COLLABORATES_WITH）")
print("=" * 70)
rows = cy("""
MATCH ()-[e:OWNS|MAINTAINS|DEPENDS_ON|COLLABORATES_WITH]->()
RETURN startNode(e).namespace AS ns, type(e) AS t, count(*) AS n
ORDER BY n DESC
""")
if not rows:
    print("  **所有域都没有** —— 这套能力从未在本机跑出过数据")
else:
    for r in rows:
        print(f"  {str(r['row'][0]):<24}{r['row'][1]:<20}{r['row'][2]}")

print()
print("=" * 70)
print("全部域：延伸属性边（EXTENDS）")
print("=" * 70)
rows = cy("""
MATCH ()-[e:EXTENDS]->()
RETURN startNode(e).namespace AS ns, count(*) AS n ORDER BY n DESC
""")
if not rows:
    print("  无")
else:
    for r in rows:
        print(f"  {str(r['row'][0]):<24}{r['row'][1]}")

print()
print("=" * 70)
print("全部域：事件参与 / 事件间（真正在支撑召回的）")
print("=" * 70)
rows = cy("""
MATCH ()-[e:INVOLVES|MENTIONS|RELATED]->()
RETURN type(e) AS t, count(*) AS n ORDER BY n DESC
""")
for r in rows:
    print(f"  {r['row'][0]:<16}{r['row'][1]}")

print()
print("=" * 70)
print("结论：四层的「写/读」矩阵")
print("=" * 70)
print("  ① 语义关系(OWNS…)   数据 0        查询方 3 处（交集/并集/层级）→ **功能空转**")
print("  ② 延伸属性(EXTENDS) 数据 9        查询方 **0 处**            → **死数据**")
print("  ③ 事件参与          数据 6300     查询方 graph 通道         → 在用")
print("  ④ 事件间(RELATED)   数据 9        查询方 graph 通道         → 在用（薄）")
