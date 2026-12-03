#!/usr/bin/env python3
"""「子串型重复实体」有多普遍？—— 一个名字是另一个的子串。

`Veronica Davichi` / `Veronica` / `Davichi` 只是最显眼的一例。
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


rows = cy("""
MATCH (p:Person {namespace:$ns})
RETURN p.name AS name,
       count { (p)-[:INVOLVES|MENTIONS]-(:Event) } AS deg
ORDER BY deg DESC
""", {"ns": NS})
names = [(str(r["row"][0]), int(r["row"][1])) for r in rows
         if r["row"][0]]
print(f"Person 节点 {len(names)} 个")

# 找「A 是 B 的真子串」对（长度差 ≥2，避免单字巧合）
paris = []
for short, d1 in names:
    if len(short) < 2:
        continue
    for long, d2 in names:
        if short == long or len(long) - len(short) < 2:
            continue
        if short in long:
            paris.append((short, d1, long, d2))

paris.sort(key=lambda x: -x[1])
print(f"\n『短名是长名子串』的对：{len(paris)} 组")
print(f"{'短名':<22}{'度':>5}  ⊂  {'长名':<26}{'度':>5}")
print("-" * 68)
for short, d1, long, d2 in paris[:22]:
    print(f"{short:<22}{d1:>5}  ⊂  {long:<26}{d2:>5}")

# 汇总：涉及多少事件（合并会改变多少）
affected = {p[0] for p in paris}
print(f"\n涉及短名 {len(affected)} 个，"
      f"度数合计 {sum(p[1] for p in paris)}")

print()
print("=" * 66)
print("风险分类")
print("=" * 66)
print("  A. 明显是同一人（昵称+全名/带括号后缀）：安全合并")
print("  B. 拉丁专名可能另有含义（Davichi / 单字英文名）：需语境判断")
print("  C. 巧合子串（『大肥』⊂『大肥鱼』但可能是两个人/两个东西）：不能合并")
