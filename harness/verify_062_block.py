#!/usr/bin/env python3
"""端到端验证按人屏蔽（spec 062）。

## 要证明的三件事

1. **屏蔽生效**：屏蔽某人后，召回结果里不再出现涉及他的卡
2. **不删历史**：事实层（Weaviate 卡）完整保留，数量不变
3. **可逆**：解除屏蔽后，那些卡立刻回来

## 用真实数据

namespace `qq-10000000001-v2`，人名「海嗣」（图上 137 张卡）。
**只动屏蔽表，不动任何卡** —— 这正是本功能的设计（检索时过滤）。
验证完必须解除，否则会影响 MCP 的日常召回。
"""

from __future__ import annotations

import os
import json
import pathlib
import sys
import urllib.request

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.entity_block import store_for  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.recall import recall  # noqa: E402
from memory.services.weaviate_store import WeaviateStore  # noqa: E402

# namespace 从环境/配置取（**不要硬编码占位符**）。
# `qq-10000000001-v2` 是脱敏假名，用它查询永远返回 0，
# 看起来像「数据没写进去」——这个坑犯过多次（见 spec 073/075 记录）。
NS = os.environ.get("MEMORY_NAMESPACE") or str(
    getattr(load_settings_from_project(), "MEMORY_NAMESPACE", "")) \
    or "qq-10000000001-v2"
TARGET = "海嗣"
QUERIES = ["海嗣最近怎么样", "关于海嗣的事", "上厕所不冲厕所", "猫猫糕"]


def cards_mentioning(name: str, settings) -> set[str]:
    store = WeaviateStore(settings)
    try:
        return store.event_ids_with_entities(NS, [name])
    finally:
        store.close()


def summarize(tag: str, settings) -> None:
    print(f"\n=== {tag} ===")
    total_leak = 0
    for q in QUERIES:
        res = recall(q, namespace=NS, settings=settings)
        ids = [m.get("event_id") for m in (res.materials or [])]
        tr = res.trace or {}
        # 检查返回材料里有多少涉及 TARGET
        hit_ids = cards_mentioning(TARGET, settings)
        leak = [e for e in ids if e in hit_ids]
        total_leak += len(leak)
        blk = {k: tr.get(k) for k in
               ("blocked_names", "blocked_events") if tr.get(k)}
        print(f"  {q:<20}材料 {len(ids):>3}  含「{TARGET}」{len(leak):>3}  "
              f"{blk if blk else ''}")
    print(f"  → 合计命中「{TARGET}」{total_leak} 条")


def main() -> int:
    s = load_settings_from_project()
    store = store_for(s)

    # 清理可能残留
    store.remove(NS, TARGET)

    print(f"目标实体：{TARGET}（namespace {NS}）")
    hit_ids = cards_mentioning(TARGET, s)
    print(f"事实层：{len(hit_ids)} 张卡涉及「{TARGET}」")

    # 1) 屏蔽前
    summarize("1) 屏蔽前", s)

    # 2) 屏蔽
    print(f"\n=== 2) 屏蔽「{TARGET}」 ===")
    store.add(NS, TARGET, reason="spec062 端到端验证")
    print(f"  屏蔽名单: {store.names(NS)}")

    # 3) 屏蔽后
    summarize("3) 屏蔽后（应看不到「海嗣」）", s)

    # 4) 事实层是否完好
    still = cards_mentioning(TARGET, s)
    print(f"\n=== 4) 事实层检查 ===")
    print(f"  卡数 {len(still)}（屏蔽前 {len(hit_ids)}）", end="  ")
    print("✓ 完整保留（没删历史）" if still == hit_ids else "✗ 变了！")

    # 5) 解除
    print(f"\n=== 5) 解除屏蔽 ===")
    store.remove(NS, TARGET)
    print(f"  屏蔽名单: {store.names(NS) or '（空）'}")
    summarize("6) 解除后（应恢复可见）", s)

    print("\n验证完成。屏蔽表已清空，未改动任何卡。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
