#!/usr/bin/env python3
"""ACTION 层效用分析：它在召回里到底值不值（spec 071 复盘）。

## 要回答

1. ACTION 覆盖多少卡
2. 「同动作扩展」的实际规模 —— 一个 verb 连多少事件
3. 泛动词 vs 具体动词的差别
4. 如果恢复，能带来什么；不恢复，损失什么
"""
import glob
import json
import sys
from collections import Counter, defaultdict

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

f = sorted(glob.glob("/mnt/e/PycharmProjects/amarantine/backups/"
                     "graph-qq-10000000001-v2-*.json"))[-1]
d = json.load(open(f, encoding="utf-8"))

# 边：Event -[:ACTION {primary, patient}]-> Action{verb}
# 备份里边用 start/end 描述，end.props 里是 Action 节点属性
by_verb: dict[str, set[str]] = defaultdict(set)
for e in d["edges"]:
    if e["type"] != "ACTION":
        continue
    verb = str((e["end"].get("props") or {}).get("verb") or "?")
    eid = str((e["start"].get("props") or {}).get("event_id") or "")
    if eid:
        by_verb[verb].add(eid)

total_events_with_action = set()
for v, ids in by_verb.items():
    total_events_with_action |= ids

n_events = len([n for n in d["nodes"] if "Event" in n["labels"]])
print("=== 1) 覆盖 ===")
print(f"  事件卡总数 {n_events}")
print(f"  有 ACTION 边的事件 {len(total_events_with_action)}"
      f"（{len(total_events_with_action)/max(1,n_events):.1%}）")
print(f"  不同动词 {len(by_verb)} 个")

print("\n=== 2) 每个动词连多少个事件（同动作扩展的规模）===")
print(f"  {'动词':<12}{'连的事件数':>10}  判断")
rows = sorted(by_verb.items(), key=lambda kv: -len(kv[1]))
for v, ids in rows[:14]:
    n = len(ids)
    if n >= 100:
        judge = "⚠ 太泛（扩展=噪声）"
    elif n >= 30:
        judge = "偏泛"
    elif n >= 5:
        judge = "合适"
    else:
        judge = "太窄（扩不出东西）"
    print(f"  {v:<12}{n:>10}  {judge}")

print("\n=== 3) 泛动词 vs 具体动词 ===")
big = [(v, len(i)) for v, i in rows if len(i) >= 100]
mid = [(v, len(i)) for v, i in rows if 5 <= len(i) < 100]
small = [(v, len(i)) for v, i in rows if len(i) < 5]
print(f"  太泛（≥100 事件）：{len(big)} 个动词，覆盖 "
      f"{sum(n for _, n in big)} 条边"
      f"（{sum(n for _, n in big)/max(1,len(total_events_with_action)):.0%} 的事件）")
print(f"  可用（5–99）：    {len(mid)} 个动词，覆盖 {sum(n for _, n in mid)} 条边")
print(f"  太窄（<5）：      {len(small)} 个动词，覆盖 {sum(n for _, n in small)} 条边")

print("\n=== 4) 「同动作扩展」能扩出什么（以最泛的动词为例）===")
if rows:
    top_v, top_ids = rows[0]
    print(f"  查「关于 {top_v} 的事」→ 会扩展出 {len(top_ids)} 个事件")
    print(f"  这 {len(top_ids)} 个事件里，有多少真的相关？无法判断 —— "
          f"但「{top_v}」这个动词本身不区分对象（发布什么都能叫发布）")
    print("  这就是按 verb 聚合的设计缺陷：**泛动词失去区分度**")

print("\n=== 5) 结论 ===")
share_big = sum(n for _, n in big) / max(1, len(total_events_with_action))
if share_big > 0.6:
    print(f"  ⚠ {share_big:.0%} 的事件落在「太泛」的动词上")
    print("     → ACTION 层的「同动作扩展」在多数情况下扩出来的是噪声")
    print("     → 恢复它的收益有限；但它是「动作」语义的唯一载体，")
    print("       删了就更没东西可修")
else:
    print(f"  ✓ 只有 {share_big:.0%} 落在太泛的动词上，ACTION 层有一定区分度")

print("\n  另注：旧图的语义关系边只有 21 条（COLLABORATES_WITH 12 +")
print("  ALIAS_OF 8 + MAINTAINS 1）—— 行为通道依赖 ACTION，而它几乎没产出，")
print("  说明「(人, 谓词, 目标) 出现 ≥2 次」这个门槛在 ACTION 数据上很难满足。")
