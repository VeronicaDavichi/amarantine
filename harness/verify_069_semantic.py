#!/usr/bin/env python3
"""验证 spec 069 C：语义边通道真的带来增量吗？

## 为什么用「开/关对比」而不是读 channels 里的 id

`trace["channels"]` 存的是**每个通道命中几条**（`{k: len(v)}`），
不是 id 列表。所以拿不到「semantic 独有的卡」直接比对。

改用开关对比：同一 query，开 semantic 与关 semantic 各跑一次，
**只在开启时出现的卡** = 这个通道带来的增量。这是最直接的用户价值证据。

## 注意

必须先在进程里 bootstrap 词典 —— 否则 `extract_entities` 抽不出中文人名，
种子为空、通道静默返回空（这个坑踩过）。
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
    "关于乌角鲨的事",
    "大肥在忙什么",
    "Veronica最近怎么样",
    "Davichi说过什么",
    "塔子兔",
]


def main() -> int:
    s = load_settings_from_project()
    print("=== 0) 灌词典（真实服务启动时会做）===")
    print(f"  {bootstrap_dictionary(NS, s)}")

    on_cfg = copy.copy(s)
    object.__setattr__(on_cfg, "SEMANTIC_EXPAND_ENABLED", True)
    off_cfg = copy.copy(s)
    object.__setattr__(off_cfg, "SEMANTIC_EXPAND_ENABLED", False)

    print(f"\n{'query':<22}{'开':>6}{'关':>6}{'sem命中':>9}{'新增':>6}{'丢失':>6}")
    print("-" * 58)
    total_new = 0
    total_lost = 0
    total_sem = 0
    per_query: list[tuple[str, int, int]] = []

    for q in QUERIES:
        r_on = recall(q, namespace=NS, settings=on_cfg)
        r_off = recall(q, namespace=NS, settings=off_cfg)
        ids_on = [str(m.get("event_id")) for m in (r_on.materials or [])]
        ids_off = [str(m.get("event_id")) for m in (r_off.materials or [])]
        sem_n = int(((r_on.trace or {}).get("channels") or {})
                    .get("semantic") or 0)
        new = [e for e in ids_on if e not in set(ids_off)]
        lost = [e for e in ids_off if e not in set(ids_on)]
        total_new += len(new)
        total_lost += len(lost)
        total_sem += sem_n
        per_query.append((q, len(new), len(lost)))
        print(f"{q:<22}{len(ids_on):>6}{len(ids_off):>6}"
              f"{sem_n:>9}{len(new):>6}{len(lost):>6}")

    print(f"\n  semantic 通道累计命中 {total_sem} 条")
    print(f"  开启后**新增** {total_new} 条材料（原本没有的）")
    print(f"  开启后**挤掉** {total_lost} 条材料（原本有的）")

    print("\n=== 低强度边是否被跳过 ===")
    from memory.core.semantic_expand import expand_semantic_neighbors

    for seed in ("乌角鲨", "Veronica", "大肥"):
        hi = expand_semantic_neighbors(
            [seed], NS, settings=s, min_confidence=0.6)
        lo = expand_semantic_neighbors(
            [seed], NS, settings=s, min_confidence=0.0)
        skipped = lo.skipped_low
        print(f"  {seed:<12}阈值 0.6 → {len(hi.entities)} 个延用 "
              f"（低强度跳过 {skipped} 个）")

    print("\n=== 判定 ===")
    if total_sem > 0:
        print(f"  ✓ semantic 通道在工作（累计命中 {total_sem} 条）")
    else:
        print("  ✗ semantic 通道没命中任何卡")
    if total_new > 0:
        print(f"  ✓ 它带来了 {total_new} 条原本没有的材料")
    else:
        print("  ⚠ 没带来新材料（可能被已有多通道完全覆盖）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
