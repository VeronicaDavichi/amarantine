#!/usr/bin/env python3
"""系统的「语义」现在落在哪几层？—— 用户问「是不是被归属覆盖了」。

## 要回答

1. 系统里有几套「关系」概念、各自谓词集、各自形状
2. 每套现在**有多少数据**
3. 「语义关系」这一层（实体↔实体，带证据与强度）还在不在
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
        print("  ERR:", str(d["errors"])[:160])
        return []
    return d["results"][0]["data"]


print(f"域：{NS}")
print("=" * 70)
print("四套「关系」概念")
print("=" * 70)

LAYERS = [
    ("① 语义关系（实体↔实体）",
     "OWNS/MAINTAINS/DEPENDS_ON/COLLABORATES_WITH",
     "带 evidence/confidence/subordination，可聚合"),
    ("② 延伸属性（主体→卫星）",
     "EXTENDS: OWNER/FAMILY/MEMBER_OF/OWNS/IDENTITY/ROLE/LOCATION/ATTRIBUTE",
     "单向、只连一个主体、不进关系网"),
    ("③ 事件参与（事件↔人/物）",
     "INVOLVES（主格/宾格）/ MENTIONS",
     "事件层面，不是实体间关系"),
    ("④ 事件间（子项包含）",
     "RELATED",
     "who/when 真子集"),
]
for name, preds, note in LAYERS:
    print(f"\n{name}")
    print(f"  谓词：{preds}")
    print(f"  形状：{note}")

print()
print("=" * 70)
print("各层现在**实际有多少数据**")
print("=" * 70)

GROUPS = [
    ("语义关系", ["OWNS", "MAINTAINS", "DEPENDS_ON", "COLLABORATES_WITH"]),
    ("延伸属性", ["EXTENDS"]),
    ("事件参与", ["INVOLVES", "MENTIONS"]),
    ("事件间", ["RELATED"]),
    ("其它关系", ["ALIAS_OF", "RELATES_TO"]),
]
for label, types in GROUPS:
    total = 0
    detail = []
    for t in types:
        rows = cy(f"MATCH ()-[e:{t}]->() WHERE startNode(e).namespace=$ns "
                  "RETURN count(e) AS n", {"ns": NS})
        n = rows[0]["row"][0] if rows else 0
        total += n
        detail.append(f"{t}={n}")
    print(f"  {label:<10}{total:>6}   ({', '.join(detail)})")

print()
print("=" * 70)
print("第①层的「语义能力」还在不在？（谓词有数据时才有意义）")
print("=" * 70)
print("  带属性的语义边需要 evidence_count / confidence / subordination：")
rows = cy("""
MATCH ()-[e:OWNS|MAINTAINS|DEPENDS_ON|COLLABORATES_WITH]->()
WHERE startNode(e).namespace = $ns
RETURN type(e) AS t, count(*) AS n,
       sum(CASE WHEN e.confidence IS NOT NULL THEN 1 ELSE 0 END) AS with_conf
""", {"ns": NS})
if not rows:
    print("  **没有任何语义边** —— 这一层是空的")
else:
    for r in rows:
        print(f"  {r['row']}")

print()
print("=" * 70)
print("第②层拓展出来的谓词分布（它是有数据的）")
print("=" * 70)
rows = cy("""
MATCH ()-[e:EXTENDS]->(sat:Satellite)
WHERE startNode(e).namespace = $ns
RETURN e.predicate AS pred, count(*) AS n
ORDER BY n DESC
""", {"ns": NS})
for r in rows:
    print(f"  {str(r['row'][0]):<14}{r['row'][1]}")
