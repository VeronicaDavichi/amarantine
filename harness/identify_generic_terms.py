#!/usr/bin/env python3
"""怎么判定「泛词」？—— 用户要求保留但排除出关联。

## 用户的定义

> 泛词不清理，它是事件的某个不确定属性，但是不从它出发构成任何关联关系

## 判据候选

| 信号 | 说明 |
|---|---|
| 度数（连多少事件） | 单用不行：活跃群友（乌角鲨 202）也高 |
| 在 QQ 名册里 | **强信号**：在册 = 真人 |
| 词形 | 通用名词（图片/动画表情/聊天记录）vs 名字 |

## 要查

22 个高频 Person 里，哪些在名册、哪些不在。
"""
import os
import base64
import json
import sys
import urllib.request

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
    d = json.loads(urllib.request.urlopen(req, timeout=600).read())
    if d.get("errors"):
        print("  ERR:", str(d["errors"])[:300])
        return []
    return d["results"][0]["data"]


# 名册
with open(f"/mnt/e/PycharmProjects/amarantine/backups/persons-{NS}.json",
          encoding="utf-8") as f:
    roster = set(json.load(f)["persons"])
print(f"QQ 名册（旧图 Person 名单）：{len(roster)} 个\n")

print("=== 度数 ≥50 的「Person」：在名册 vs 不在 ===")
d = cy("""
MATCH (p:Person {namespace:$ns})-[:INVOLVES]-(e:Event {namespace:$ns})
WITH p.name AS name, count(DISTINCT e) AS deg
WHERE deg >= 50
RETURN name, deg ORDER BY deg DESC
""", {"ns": NS})

in_roster, not_in = [], []
for r in d:
    name, deg = r["row"]
    (in_roster if name in roster else not_in).append((name, deg))

print(f"\n在名册（真群友，保留为关联起点）：{len(in_roster)} 个")
for n, deg in in_roster:
    print(f"  {n:<22}{deg:>6}")

print(f"\n不在名册（泛词，排除出关联）：{len(not_in)} 个")
for n, deg in not_in:
    print(f"  {n:<22}{deg:>6}")

print("\n=== 反查：不在名册的高频 Person 还有多少 ===")
d2 = cy("""
MATCH (p:Person {namespace:$ns})-[:INVOLVES]-(e:Event {namespace:$ns})
WITH p.name AS name, count(DISTINCT e) AS deg
RETURN name, deg ORDER BY deg DESC LIMIT 60
""", {"ns": NS})
cands = [(r["row"][0], r["row"][1]) for r in d2
         if r["row"][0] not in roster]
print(f"  Person 前 60 名里，不在名册的 {len(cands)} 个：")
for n, deg in cands[:20]:
    print(f"    {n:<22}{deg:>6}")

print("\n=== 结论 ===")
print("  判据：**不在 QQ 名册** 且 度数 ≥ 阈值 → 泛词")
print("  名册是权威信号 —— 在册的一定是真人，不在册的高频大概率是描述词。")
