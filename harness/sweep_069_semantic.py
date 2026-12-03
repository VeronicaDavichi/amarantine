#!/usr/bin/env python3
"""semantic 通道参数扫描：能不能从「挤掉 19 条只换 3 条」转正？

## 当前问题

sem 命中 303 条，但只带来 3 条新增、挤掉 19 条 —— 净负向。

## 假设

1. `SEMANTIC_EXPAND_HITS=30` × 3 实体 = 90 条候选，与 vector 通道高度重叠
2. 这些重叠候选在 RRF 里被算两次（vector 一次 + semantic 一次），
   把无关卡挤掉了

## 扫什么

- hits（每个实体取几条）
- max（扩几个实体）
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
    "关于乌角鲨的事", "大肥在忙什么", "Veronica最近怎么样",
    "Davichi说过什么", "塔子兔", "海嗣最近怎么样", "羽生玲说过什么",
]


def run(settings, qs) -> tuple[int, int, int]:
    """返回 (开时材料数合计, 新增合计, 挤掉合计)。"""
    n_on = n_new = n_lost = 0
    off = copy.copy(settings)
    object.__setattr__(off, "SEMANTIC_EXPAND_ENABLED", False)
    for q in qs:
        r_on = recall(q, namespace=NS, settings=settings)
        r_off = recall(q, namespace=NS, settings=off)
        a = {str(m.get("event_id")) for m in (r_on.materials or [])}
        b = {str(m.get("event_id")) for m in (r_off.materials or [])}
        n_on += len(a)
        n_new += len(a - b)
        n_lost += len(b - a)
    return n_on, n_new, n_lost


def main() -> int:
    s = load_settings_from_project()
    bootstrap_dictionary(NS, s)

    print(f"{'配置':<34}{'材料':>7}{'新增':>7}{'挤掉':>7}{'净值':>7}")
    print("-" * 62)

    base = copy.copy(s)
    object.__setattr__(base, "SEMANTIC_EXPAND_ENABLED", False)
    n_off, _, _ = run(base, QUERIES)
    print(f"{'（关闭 semantic）':<34}{n_off:>7}{'—':>7}{'—':>7}{'—':>7}")

    ARMS = [
        ("hits=30 max=3 (当前)", 30, 3, 0.6),
        ("hits=10 max=3", 10, 3, 0.6),
        ("hits=10 max=2", 10, 2, 0.6),
        ("hits=5  max=2", 5, 2, 0.6),
        ("hits=5  max=2 conf≥0.8", 5, 2, 0.8),
        ("hits=3  max=1 conf≥0.8", 3, 1, 0.8),
    ]
    for label, hits, mx, conf in ARMS:
        cfg = copy.copy(s)
        object.__setattr__(cfg, "SEMANTIC_EXPAND_ENABLED", True)
        object.__setattr__(cfg, "SEMANTIC_EXPAND_HITS", hits)
        object.__setattr__(cfg, "SEMANTIC_EXPAND_MAX", mx)
        object.__setattr__(cfg, "SEMANTIC_EXPAND_MIN_CONFIDENCE", conf)
        n_on, n_new, n_lost = run(cfg, QUERIES)
        net = n_new - n_lost
        mark = " ✓" if net > 0 else (" =" if net == 0 else " ✗")
        print(f"{label:<34}{n_on:>7}{n_new:>7}{n_lost:>7}{net:>+7}{mark}")

    print("\n净值 = 新增 - 挤掉。正数表示 semantic 真的补充了信息。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
