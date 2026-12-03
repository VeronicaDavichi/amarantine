#!/usr/bin/env python3
"""验证 spec 070：交集查询与并集扩展各自的效果。

## 要测的

1. **交集**：查询顺序按边强度（用户：「权重按自身数据出」）
2. **并集**：分数 = sim × confidence（0.8 × 0.8 = 0.64）
3. **净值**：两者各自开/关对比，不能是负向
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
QUERIES = [
    "Veronica 和 Davichi 之间有什么",
    "乌角鲨和 Davichi 一起做过什么",
    "大肥和乌角鲨有什么合作",
    "关于乌角鲨的事",
    "Veronica最近怎么样",
    "大肥在忙什么",
    "海嗣最近怎么样",
    "羽生玲说过什么",
    "塔子兔",
]


def arm(settings, qs, **over) -> tuple[int, int, int]:
    cfg = copy.copy(settings)
    for k, v in over.items():
        object.__setattr__(cfg, k, v)
    n = new = lost = 0
    for q in qs:
        base = copy.copy(cfg)
        object.__setattr__(base, "INTERSECTION_ENABLED", False)
        object.__setattr__(base, "UNION_EXPANSION_ENABLED", False)
        r_on = recall(q, namespace=NS, settings=cfg)
        r_off = recall(q, namespace=NS, settings=base)
        a = {str(m.get("event_id")) for m in (r_on.materials or [])}
        b = {str(m.get("event_id")) for m in (r_off.materials or [])}
        n += len(a)
        new += len(a - b)
        lost += len(b - a)
    return n, new, lost


def main() -> int:
    s = load_settings_from_project()
    bootstrap_dictionary(NS, s)

    print("=== 1) 交集查询：排序键是不是边强度 ===")
    from memory.core.graph_ops import find_intersections

    for names in (["Veronica", "Davichi"], ["乌角鲨", "大肥"],
                  ["乌角鲨", "Davichi"]):
        got = find_intersections(names, NS, settings=s)
        print(f"  {names}: 命中 {len(got.hits)} 条")
        for h in got.hits[:4]:
            print(f"     conf={h.confidence:.2f} [{h.predicate}] "
                  f"{h.left}↔{h.right} → {h.event_id}")

    print("\n=== 2) 并集扩展：边与目标实体 ===")
    from memory.core.graph_ops import union_expand

    uni = union_expand(["乌角鲨"], NS, settings=s, min_confidence=0.6)
    print(f"  从「乌角鲨」扩出 {len(uni.edges)} 个（跳过 {uni.skipped_low}）")
    for e in uni.edges[:5]:
        print(f"     {e.target:<14}conf={e.confidence:.2f} [{e.predicate}]")

    print("\n=== 3) 分值传播（用户口径 0.8×0.8=0.64）===")
    from memory.core.graph_ops import propagate_score

    print(f"  propagate(0.8, 0.8) = {propagate_score(0.8, 0.8):.4f}")
    print(f"  propagate(0.4, 0.8) = {propagate_score(0.4, 0.8):.4f}")

    print("\n=== 4) 净值对比（关闭两者 = 基线）===")
    n_base, _, _ = arm(s, QUERIES,
                       INTERSECTION_ENABLED=False, UNION_EXPANSION_ENABLED=False)
    print(f"  {'基线（两者都关）':<30}{n_base:>7}")
    for label, kw in (
        ("只开交集", dict(INTERSECTION_ENABLED=True,
                          UNION_EXPANSION_ENABLED=False)),
        ("只开并集", dict(INTERSECTION_ENABLED=False,
                          UNION_EXPANSION_ENABLED=True)),
        ("两者都开", dict(INTERSECTION_ENABLED=True,
                          UNION_EXPANSION_ENABLED=True)),
    ):
        n, new, lost = arm(s, QUERIES, **kw)
        print(f"  {label:<30}{n:>7}  新增 {new:>3} 挤掉 {lost:>3} "
              f"净 {new - lost:+3d}")

    print("\n=== 5) 单条 trace 看并集实际做了什么 ===")
    r = recall("关于乌角鲨的事", namespace=NS, settings=s)
    tr = r.trace or {}
    print(f"  channels: {tr.get('channels')}")
    print(f"  union:    {tr.get('union')}")
    print(f"  materials: {len(r.materials)}  elapsed={r.elapsed_ms:.0f}ms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
