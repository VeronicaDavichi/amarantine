#!/usr/bin/env python3
"""设置 attention 并验证列表模式排序（spec 066 C1 的真实验证）。

## 关于「鱼鱼子sleepy」

查证结果：**整个语料里不存在**（`sleepy` 0 条、`鱼鱼子` 0 条）。
485490399 群里最接近的是「索琳家的🐟」，但它被抽取成 **「索琳」**（7 张卡）。

这暴露一个真实产品问题：**用户看到的昵称 ≠ 系统里的实体名**。
用户说「设置索琳家的🐟的关注度」，系统里叫「索琳」—— 不解决这个，
用户永远设不上。

所以本脚本：
1. 设「索琳」（最接近用户说的那个人）
2. 额外设「乌角鲨」（185 张卡，效果看得见）
3. 对比列表模式排序，证明 attention 真的起作用
"""

from __future__ import annotations

import os
import json
import sys
import urllib.request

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
TARGETS = [
    ("索琳", 0.9, "用户说的是「鱼鱼子sleepy」，语料里被抽成「索琳」"),
    ("乌角鲨", 0.9, "485490399 群发言最多（185 张卡），效果对比用"),
]


def list_mode(tag: str, settings) -> list[str]:
    res = recall("最近有什么重要的事", namespace=NS, settings=settings)
    tr = res.trace or {}
    mats = res.materials or []
    ids = {m.get("event_id") for m in mats}
    print(f"\n=== {tag} ===")
    print(f"  mode={tr.get('list_mode')} days={tr.get('list_days')} "
          f"材料 {len(mats)} 条")
    for m in mats[:8]:
        print(f"    [{m.get('score', 0):.3f}] {(m.get('summary') or '')[:44]}")
    return list(ids)


def main() -> int:
    s = load_settings_from_project()
    store = AttentionStore(db_path_from_settings(s))

    print("=== 设置前：attention 表 ===")
    before = store.list_all(NS)
    print(f"  {len(before)} 条" + (f"：{[a.name for a in before]}" if before else ""))

    order_before = list_mode("设置前", s)

    print("\n=== 设置 attention ===")
    for name, value, why in TARGETS:
        got = store.set(NS, name, value, note=why, decided_by="manual")
        print(f"  {got.name:<10}{got.attention}  （{why}）")

    order_after = list_mode("设置后", s)

    print("\n=== 对比 ===")
    changed = order_before != order_after
    print(f"  排序变化：{'✓ 变了' if changed else '✗ 没变'}")
    new_in = [e for e in order_after[:8] if e not in order_before[:8]]
    print(f"  前 8 条里新出现的卡：{len(new_in)} 张")
    if changed:
        print("  ✓ attention 影响了列表模式排序")
    else:
        print("  ✗ attention 没影响排序 —— 检查 score_row 是否用了它")

    print("\n当前 attention 表：")
    for a in store.list_all(NS):
        print(f"  {a.name:<10}{a.attention}  by={a.decided_by}")

    print("\n清理（如需）：")
    print(f'  python3 -c "from memory.services.entity_attention import AttentionStore as A;'
          f' from memory.services.local_paths import load_settings_from_project as L;'
          f' from memory.services.raw_quote import db_path_from_settings as D;'
          f' s=L(); a=A(D(s)); [a.delete(\'{NS}\', n) for n in [\'索琳\',\'乌角鲨\']]"')
    return 0


if __name__ == "__main__":
    sys.exit(main())
