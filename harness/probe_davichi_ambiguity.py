#!/usr/bin/env python3
"""`Davichi` 的歧义实况：它既是你名字的一部分，也是韩国女团专名。

## 用户指出的问题

> 我这个名字的最大问题是 davichi 是一个韩国女子歌手组合

所以「Veronica Davichi」被抽成两个人（Veronica / Davichi）不是单纯的
「昵称 vs 全名」问题，而是**专名冲突**：

- 前缀里 `Veronica Davichi：` → 那是**同一个人**（你的昵称）
- 群里单独聊「Davichi 出新歌了」→ 那是**韩国组合**，不是人

两者绝不能合并。

## 要查

1. 图上有哪些相关 Person/Entity 节点
2. 各自连多少事件
3. 「Davichi」的事件摘要里，有没有在聊韩国组合的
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


print("=" * 70)
print("1) 相关节点（名字含 Veronica 或 Davichi）")
print("=" * 70)
rows = cy("""
MATCH (n {namespace:$ns})
WHERE (n:Person OR n:Entity) AND (
  n.name CONTAINS 'Veronica' OR n.name CONTAINS 'Davichi'
  OR n.name CONTAINS '薇落妮卡' OR n.name CONTAINS 'Вероника'
  OR n.name CONTAINS 'Bérénice' OR n.name CONTAINS 'Berenice')
RETURN labels(n) AS labs, n.name AS name,
       count { (n)-[:INVOLVES|MENTIONS]-(:Event) } AS deg
ORDER BY deg DESC
""", {"ns": NS})
for r in rows:
    print(f"  {str(r['row'][0]):<20}{str(r['row'][1]):<26}{r['row'][2]}")

print()
print("=" * 70)
print("2) 只叫 'Davichi' 的节点，它连的事件摘要")
print("=" * 70)
rows = cy("""
MATCH (n {namespace:$ns, name:'Davichi'})-[:INVOLVES|MENTIONS]-(e:Event)
RETURN e.event_id AS eid, e.summary AS sm, e.date_start AS d
ORDER BY e.date_start DESC LIMIT 12
""", {"ns": NS})
print(f"  共 {len(rows)} 条（取前 12）：")
for r in rows:
    print(f"    {str(r['row'][2])[:10]}  {str(r['row'][1])[:56]}")

print()
print("=" * 70)
print("3) 群里有没有单独聊「Davichi（韩国组合）」的迹象")
print("=" * 70)
KEYS = ("韩国", "女团", "新歌", "专辑", "歌手", "kpop", "K-pop", "组合",
        "Davichi 出", "davichi 出", "唱")
cnt = 0
for r in rows:
    sm = str(r["row"][1] or "")
    if any(k.lower() in sm.lower() for k in KEYS):
        cnt += 1
        print(f"    可能相关：{sm[:60]}")
print(f"  命中群特征词 {cnt}/{len(rows)} 条")
