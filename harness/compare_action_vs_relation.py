#!/usr/bin/env python3
"""ACTION 层 vs 语义关系层：属性对比（回答「动词是不是标签、和强度无关」）。

## 要查清

1. `Action` 节点上有什么（动词是节点的属性还是边的？）
2. `ACTION` 边上有什么（有没有强度？）
3. 对比语义边（OWNS 等）有什么 —— 那里有 confidence/subordination
"""
import glob
import json
import sys
from collections import Counter

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

f = sorted(glob.glob("/mnt/e/PycharmProjects/amarantine/backups/"
                     "graph-qq-10000000001-v2-*.json"))[-1]
d = json.load(open(f, encoding="utf-8"))

print("=== 1) Action 节点上有什么属性 ===")
an = [n for n in d["nodes"] if "Action" in n["labels"]]
print(f"  共 {len(an)} 个节点")
for n in an[:3]:
    print(f"    {n['props']}")

print("\n=== 2) ACTION 边上有什么属性 ===")
ae = [e for e in d["edges"] if e["type"] == "ACTION"]
print(f"  共 {len(ae)} 条边")
for e in ae[:3]:
    print(f"    start.event_id={e['start']['props'].get('event_id')}")
    print(f"    end(Action)={e['end']['props']}")
    print(f"    edge.props={e['props']}")
    print()

# 属性名集合
ke = Counter()
for e in ae:
    for k in (e["props"] or {}):
        ke[k] += 1
print(f"  ACTION 边出现过的属性：{dict(ke)}")
print(f"  → 有没有 confidence？{'有' if 'confidence' in ke else '**没有**'}")
print(f"  → 有没有 subordination？{'有' if 'subordination' in ke else '**没有**'}")

print("\n=== 3) 对比：语义关系边（OWNS/COLLABORATES_WITH 等）===")
PRED = {"OWNS", "MAINTAINS", "DEPENDS_ON", "COLLABORATES_WITH", "ALIAS_OF"}
se = [e for e in d["edges"] if e["type"] in PRED]
print(f"  共 {len(se)} 条边")
if se:
    for e in se[:2]:
        print(f"    type={e['type']}")
        print(f"    edge.props={e['props']}")
    ke2 = Counter()
    for e in se:
        for k in (e["props"] or {}):
            ke2[k] += 1
    print(f"  语义边出现过的属性：{dict(ke2)}")

print("\n=== 4) 结构对比 ===")
print("  语义关系：谓词是**边的类型** (A)-[OWNS]->(B)")
print("  动作    ：动词是**节点的 MERGE 键** (e)-[ACTION]->(a:Action{verb})")
print("            ↑ 边类型固定 ACTION，动词不在边上")

print("\n=== 5) 动词的唯一性 ===")
verbs = [n["props"].get("verb") for n in an]
print(f"  {len(verbs)} 个 Action 节点，{len(set(verbs))} 个不同动词"
      f"（每个动词一个节点）")
dup = [v for v, c in Counter(verbs).items() if c > 1]
print(f"  重复 verb 的节点：{dup or '无'}")
