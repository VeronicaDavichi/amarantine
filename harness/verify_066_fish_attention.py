#!/usr/bin/env python3
"""设置「鱼鱼子sleepy」的 attention，并验证词典闭环 + 列表模式排序。

## 背景

- QQ 2127217808 = 鱼鱼子sleepy（用户提供）
- 这个名字**在语料里完全不存在**（`sleepy` 0 条、`鱼鱼子` 0 条）
- jieba 把「鱼鱼子sleepy」切成 `鱼/鱼子/sleepy` → 抽取结果空

所以设 attention 有两个作用：
1. **为将来准备**：新对话里出现她时，attention 生效
2. **登记人名**：bootstrap 会从 attention 表拉名字灌词典（本轮新接的）

## 验证什么

1. attention 表写入了
2. bootstrap 之后，jieba 能切出「鱼鱼子sleepy」
3. 列表模式排序受 attention 影响（用有卡的「乌角鲨」对比）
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
FISH = "鱼鱼子sleepy"


def main() -> int:
    s = load_settings_from_project()
    store = AttentionStore(db_path_from_settings(s))

    print(f"=== 1) 设置 attention（{FISH}）===")
    got = store.set(
        NS, FISH, 0.9,
        note="用户指定（QQ 2127217808，485490399 群），语料里暂无痕迹",
        decided_by="manual",
    )
    print(f"  ✓ {got.name} = {got.attention} by={got.decided_by}")
    print(f"  当前名单：{[a.name for a in store.list_all(NS)]}")

    print(f"\n=== 2) 灌词典前：jieba 怎么切 ===")
    import jieba

    from memory.services.labeler import _extract_with_jieba, reset_dictionary

    reset_dictionary()
    print(f"  切分：{'/'.join(jieba.cut(FISH))}")
    before = _extract_with_jieba(f"{FISH}：今天好累啊")
    print(f"  抽取：{[ (e.name, e.kind) for e in before ] or '（空）'}")

    print(f"\n=== 3) bootstrap（从 attention 表拉名字）===")
    from memory.services.labeler import bootstrap_dictionary

    got_b = bootstrap_dictionary(NS, s)
    print(f"  {got_b}")

    print(f"\n=== 4) 灌词典后 ===")
    print(f"  切分：{'/'.join(jieba.cut(FISH))}")
    after = _extract_with_jieba(f"{FISH}：今天好累啊")
    print(f"  抽取：{[ (e.name, e.kind) for e in after ] or '（空）'}")

    ok = any(e.name == FISH and e.kind == "person" for e in after)
    print(f"  闭环：{'✓ 现在能抽出她，且标为 person' if ok else '✗ 仍抽不出'}")

    print(f"\n=== 5) 列表模式排序（用有卡的「乌角鲨」验证）===")
    before_order = recall("最近有什么重要的事", namespace=NS, settings=s)
    ids_b = [m.get("event_id") for m in (before_order.materials or [])]

    store.set(NS, "乌角鲨", 0.95, note="排序验证用", decided_by="manual")
    after_order = recall("最近有什么重要的事", namespace=NS, settings=s)
    ids_a = [m.get("event_id") for m in (after_order.materials or [])]

    print(f"  设置乌角鲨=0.95 前：材料 {len(ids_b)} 条")
    for m in (before_order.materials or [])[:5]:
        print(f"    [{m.get('score', 0):.3f}] {(m.get('summary') or '')[:40]}")
    print(f"  设置后：材料 {len(ids_a)} 条")
    for m in (after_order.materials or [])[:5]:
        print(f"    [{m.get('score', 0):.3f}] {(m.get('summary') or '')[:40]}")

    print(f"\n  排序变化：{'✓ 变了' if ids_b != ids_a else '✗ 没变'}")
    new_top = [e for e in ids_a[:5] if e not in ids_b[:5]]
    print(f"  前 5 条里新出现的：{len(new_top)} 张")

    print(f"\n=== 当前 attention 表 ===")
    for a in store.list_all(NS):
        print(f"  {a.name:<16}{a.attention}  by={a.decided_by}  {a.note[:32]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
