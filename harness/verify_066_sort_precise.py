#!/usr/bin/env python3
"""精确验证：attention 是否真的改变了列表模式的排序（spec 066 C1）。

## 为什么上一版看不出变化

最近 20 张卡**几乎全都涉及乌角鲨**（那个群最近在聊他），
所以给乌角鲨加权 → 它们都同样加权 → 相对顺序不变。

## 正确做法

统计「返回的 20 条里，涉及乌角鲨的有几条」，设置前后对比。
如果条数增加，说明 attention 把涉及他的卡拉上来了。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.entity_attention import AttentionStore  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.raw_quote import db_path_from_settings  # noqa: E402
from memory.services.recall import recall  # noqa: E402

# namespace 从环境/配置取（**不要硬编码占位符**）。
# `qq-10000000001-v2` 是脱敏假名，用它查询永远返回 0，
# 看起来像「数据没写进去」——这个坑犯过多次（见 spec 073/075 记录）。
NS = os.environ.get("MEMORY_NAMESPACE") or str(
    getattr(load_settings_from_project(), "MEMORY_NAMESPACE", "")) \
    or "qq-10000000001-v2"
WHO = "乌角鲨"


def snapshot(settings) -> tuple[list[str], list[str]]:
    """跑列表模式，返回 (材料 id 顺序, 涉及 WHO 的 summary)。"""
    res = recall("最近有什么重要的事", namespace=NS, settings=settings)
    mats = res.materials or []
    tr = res.trace or {}
    if not tr.get("list_mode"):
        print(f"  ⚠ 没进列表模式：{tr.get('list_error') or tr.get('empty_reason')}")
    ids = [m.get("event_id") for m in mats]
    hits = [str(m.get("summary") or "") for m in mats
            if WHO in str(m.get("summary") or "")]
    return ids, hits


def main() -> int:
    s = load_settings_from_project()
    store = AttentionStore(db_path_from_settings(s))

    # 1) 清掉 WHO 的 attention，看基线
    store.delete(NS, WHO)
    print(f"=== 1) 无 attention 时（{WHO} 不在表里）===")
    ids0, hits0 = snapshot(s)
    print(f"  材料 {len(ids0)} 条；摘要里出现「{WHO}」{len(hits0)} 条")
    for h in hits0[:3]:
        print(f"    · {h[:46]}")

    # 2) 设高 attention
    store.set(NS, WHO, 0.95, note="精度验证：列表模式排序", decided_by="manual")
    print(f"\n=== 2) 设置 {WHO}=0.95 后 ===")
    ids1, hits1 = snapshot(s)
    print(f"  材料 {len(ids1)} 条；摘要里出现「{WHO}」{len(hits1)} 条")
    for h in hits1[:3]:
        print(f"    · {h[:46]}")

    # 3) 对比
    print(f"\n=== 3) 对比 ===")
    print(f"  出现「{WHO}」的条数：{len(hits0)} → {len(hits1)}", end="  ")
    if len(hits1) > len(hits0):
        print("✓ 增加（attention 起作用）")
    elif len(hits1) == len(hits0):
        print("≈ 不变")
    else:
        print("✗ 减少")

    # 位置变化
    pos0 = [i for i, e in enumerate(ids0) if e in set(ids1[:len(ids0)])]
    new_top = [e for e in ids1[:5] if e not in ids0[:5]]
    print(f"  顺序变化：{'✓ 变了' if ids0 != ids1 else '✗ 完全一样'}")
    print(f"  前 5 条新进的卡：{len(new_top)} 张")

    # 4) 恢复：清掉验证用的 attention
    print(f"\n=== 4) 清理验证用的 attention ===")
    for name in (WHO, "索琳"):
        store.delete(NS, name)
    print(f"  保留：{[a.name for a in store.list_all(NS)]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
