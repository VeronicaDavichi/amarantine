#!/usr/bin/env python3
"""验证倾向：attention 越高，同一条边越容易活下来（弱边更多）。

## 用同一批「可靠性不同」的候选边，扫 attention 看留下几条

这样能直接看出曲线导致的倾向，不受 LLM 抽样波动干扰。
"""
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.core.satellite import (
    SatelliteFact,
    filter_by_reliability,
    reliability_threshold,
)
from memory.services.local_paths import load_settings_from_project

s = load_settings_from_project()

# 一批可靠性阶梯递减的候选边（模拟 LLM 抽出「把握不同」的事实）
CANDIDATES = [
    SatelliteFact(subject="a", relation="母亲", name="母亲",
                  state="已死亡", reliability=0.95),
    SatelliteFact(subject="a", relation="父亲", name="父亲",
                  state="退休", reliability=0.80),
    SatelliteFact(subject="a", relation="工作", name="程序员",
                  state="在职", reliability=0.65),
    SatelliteFact(subject="a", relation="宠物", name="猫",
                  state="养着", reliability=0.50),
    SatelliteFact(subject="a", relation="住处", name="杭州",
                  state="租房", reliability=0.35),
    SatelliteFact(subject="a", relation="爱好", name="打游戏",
                  reliability=0.20),
    SatelliteFact(subject="a", relation="猜测", name="可能有对象",
                  reliability=0.10),
]

print("=== 候选边（可靠性递减）===")
for f in CANDIDATES:
    print(f"  {f.relation:<6} {f.name:<8} reliability={f.reliability:.2f}")

print()
print("=" * 62)
print("attention 扫描：留下的边数")
print("=" * 62)
print(f"{'attention':<12}{'f(attention)':>14}{'留下':>6}{'丢':>5}   留下的")
print("-" * 62)

counts = []
for att in (0.0, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0):
    cut = reliability_threshold(att)
    kept = filter_by_reliability(CANDIDATES, att, settings=s)
    counts.append(len(kept))
    names = " ".join(f.relation for f in kept)
    print(f"{att:<12.1f}{cut:>14.4f}{len(kept):>6}"
          f"{len(CANDIDATES)-len(kept):>5}   {names}")

print()
print("=== 判定 ===")
mono = all(a <= b for a, b in zip(counts, counts[1:]))
print(f"  留下的条数随 attention 单调不减：{'✓ 是' if mono else '✗ 否'}")
print(f"  最低 {min(counts)} 条（attention=0）→ 最高 {max(counts)} 条（attention=1）")
print(f"  **倾向成立**：attention 越高，弱边保留越多"
      if mono and max(counts) > min(counts) else "  ⚠ 倾向不成立")
