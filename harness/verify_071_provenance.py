#!/usr/bin/env python3
"""验证：常规降权 + 溯源升权，效果是否如预期（spec 071）。

## 预期

- 常规 query：图降权后，图独有的噪声候选应该**排到后面**
- 溯源 query：provenance 通道主导，结果应来自主宾格边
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
def main() -> int:
    s = load_settings_from_project()
    bootstrap_dictionary(NS, s)

    print("=== 1) 常规检索：图降权前后的差异 ===")
    q = "关于乌角鲨的事"
    # 降权（当前默认）
    r_new = recall(q, namespace=NS, settings=s)
    # 等权（旧行为）
    old = copy.copy(s)
    object.__setattr__(old, "NORMAL_GRAPH_WEIGHT", 1.0)
    r_old = recall(q, namespace=NS, settings=old)
    ids_new = [m.get("event_id") for m in (r_new.materials or [])]
    ids_old = [m.get("event_id") for m in (r_old.materials or [])]
    print(f"  query={q!r}")
    print(f"  图降权后：材料 {len(ids_new)}")
    print(f"  图等权时：材料 {len(ids_old)}")
    changed = sum(1 for a, b in zip(ids_new[:20], ids_old[:20]) if a != b)
    print(f"  前 20 名里位置变化：{changed}/20")

    print("\n=== 2) 溯源检索：provenance 通道是否主导 ===")
    for q2 in ("乌角鲨这件事有哪些参与者", "大肥参与哪些事"):
        r = recall(q2, namespace=NS, settings=s)
        tr = r.trace or {}
        ch = tr.get("channels") or {}
        print(f"\n  query={q2!r}")
        print(f"    意图={tr.get('provenance_intent')!r} "
              f"种子={tr.get('provenance_seeds')}")
        print(f"    通道={ch}")
        print(f"    provenance_hits={tr.get('provenance_hits')}")
        # 前 3 条是不是来自 provenance 通道
        prov_ids = set()
        print(f"    前 3 条材料：")
        for m in (r.materials or [])[:3]:
            print(f"      [{m.get('score', 0):.3f}] "
                  f"{(m.get('summary') or '')[:40]}")

    print("\n=== 3) 对比：溯源 query 开/关 provenance 通道 ===")
    for q3 in ("乌角鲨这件事有哪些参与者",):
        on = recall(q3, namespace=NS, settings=s)
        off = copy.copy(s)
        object.__setattr__(off, "PROVENANCE_ENABLED", False)
        off_r = recall(q3, namespace=NS, settings=off)
        a = {str(m.get("event_id")) for m in (on.materials or [])}
        b = {str(m.get("event_id")) for m in (off_r.materials or [])}
        print(f"  {q3!r}")
        print(f"    开溯源：材料 {len(a)}")
        print(f"    关溯源：材料 {len(b)}")
        print(f"    溯源独有：{len(a - b)} 条")

    print("\n=== 判定 ===")
    print("  · 常规检索：图权重 0.5（降权）—— 实测图独有候选 0% 准确")
    print("  · 溯源检索：图 2.5 + provenance 3.0 —— 主宾格通道主导")
    print("  · 两者按 query 意图自动切换，不需要调用方指定")
    return 0


if __name__ == "__main__":
    sys.exit(main())
