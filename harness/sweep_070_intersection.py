#!/usr/bin/env python3
"""扫 INTERSECTION_BASE_WEIGHT：交集能不能从「净 0」变成有贡献。

## 背景

改成候选补充后：净 0（不伤害也不贡献）。
原因：主召回的 120 条卡分数都在 0.6–1.0，交集给的 `conf × 0.6 ≈ 0.5`
比它们低，所以取 max 时永远不生效。

用户的口径是「权重本身按自身数据出」—— 即边强度直接当分。
那就得试更高的 base_weight（甚至 1.0）。
"""
from __future__ import annotations

import os
import copy
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.labeler import bootstrap_dictionary  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.recall import recall  # noqa: E402

# namespace 从环境/配置取（**不要硬编码占位符**）。
# `qq-10000000001-v2` 是脱敏假名，用它查询永远返回 0，
# 看起来像「数据没写进去」——这个坑犯过多次（见 spec 073/075 记录）。
NS = os.environ.get("MEMORY_NAMESPACE") or str(
    getattr(load_settings_from_project(), "MEMORY_NAMESPACE", "")) \
    or "qq-10000000001-v2"
# 这些 query 明确提到两个人 → 交集有输入
QUERIES = [
    "Veronica 和 Davichi 之间有什么",
    "乌角鲨和 Davichi 一起做过什么",
    "大肥和乌角鲨有什么合作",
    "Veronica 和乌角鲨",
    "Davichi 和乌角鲨的关系",
    "关于乌角鲨的事",
    "Veronica最近怎么样",
    "大肥在忙什么",
]


def main() -> int:
    s = load_settings_from_project()
    bootstrap_dictionary(NS, s)

    base = copy.copy(s)
    object.__setattr__(base, "INTERSECTION_ENABLED", False)
    object.__setattr__(base, "UNION_EXPANSION_ENABLED", False)
    n0 = sum(len(recall(q, namespace=NS, settings=base).materials or [])
             for q in QUERIES)
    print(f"基线（都关）材料合计 {n0}\n")

    print(f"{'base_weight':<14}{'材料':>7}{'新增':>7}{'挤掉':>7}{'净':>7}  交集命中")
    print("-" * 62)
    for bw in (0.6, 0.8, 0.9, 1.0, 1.2):
        cfg = copy.copy(s)
        object.__setattr__(cfg, "INTERSECTION_ENABLED", True)
        object.__setattr__(cfg, "UNION_EXPANSION_ENABLED", False)
        object.__setattr__(cfg, "INTERSECTION_BASE_WEIGHT", bw)
        n = new = lost = hits = 0
        for q in QUERIES:
            r = recall(q, namespace=NS, settings=cfg)
            ro = recall(q, namespace=NS, settings=base)
            a = {str(m.get("event_id")) for m in (r.materials or [])}
            b = {str(m.get("event_id")) for m in (ro.materials or [])}
            n += len(a)
            new += len(a - b)
            lost += len(b - a)
            hits += int(((r.trace or {}).get("intersection") or {})
                        .get("intersection_hits") or 0)
        mark = " ✓" if new - lost > 0 else (" =" if new - lost == 0 else " ✗")
        print(f"{bw:<14}{n:>7}{new:>7}{lost:>7}{new - lost:>+7}{mark}  {hits}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
