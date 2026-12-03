#!/usr/bin/env python3
"""图的真实价值：**独有候选**里有多少正确答案？（spec 071 收尾）

## 为什么不能只看「材料数增加」

上面测出人名查询开图只多 0.7 条材料 —— 因为图找到的卡大量与
vector/bm25/raw_text 重叠。重叠部分**不产生价值**（那些卡本来就能找到）。

图的价值在于：**它能找到别的通道找不到的卡**。

## 要算

对每个 query：
1. 开图 → 材料集 A
2. 关图 → 材料集 B
3. A - B = 图**独有**的候选
4. 这些独有候选里，有多少是 ground truth 里的正确卡

如果「独有候选命中率」明显高于随机，图就是有价值的。

## ground truth

用句子级 pairs（query 从原文清洗来，targets 是那张卡）。
这些 query 里有一部分含人名 —— 图在那部分才可能起作用。
"""
from __future__ import annotations

import os
import pathlib
import statistics
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from eval_recall import load_pairs  # noqa: E402
from memory.services.labeler import bootstrap_dictionary, extract_entities  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.recall import recall  # noqa: E402

# namespace 从环境/配置取（**不要硬编码占位符**）。
# `qq-10000000001-v2` 是脱敏假名，用它查询永远返回 0，
# 看起来像「数据没写进去」——这个坑犯过多次（见 spec 073/075 记录）。
NS = os.environ.get("MEMORY_NAMESPACE") or str(
    getattr(load_settings_from_project(), "MEMORY_NAMESPACE", "")) \
    or "qq-10000000001-v2"
DB = pathlib.Path("/mnt/e/PycharmProjects/amarantine/back_end/data/memory.db")


def empty_graph(*a, **kw):
    from memory.services.graph_search import GraphHits

    return GraphHits(event_ids=[], ok=True)


def main() -> int:
    s = load_settings_from_project()
    bootstrap_dictionary(NS, s)
    pairs = load_pairs(DB, NS, 200, 7)
    print(f"句子级样本 {len(pairs)} 条（seed=7，放宽到 200 条找含人名的）")

    # 只留下「query 里能抽出实体」的 —— 图只在这类 query 上可能起作用
    with_ent = []
    for p in pairs:
        ents = extract_entities(p["query"])
        if ents:
            with_ent.append((p, [e.name for e in ents]))
    print(f"其中 query 含实体的：{len(with_ent)} 条")

    if not with_ent:
        print("✗ 没有含实体的 query，无法评估图的价值")
        return 1

    only_hits = only_total = 0
    off_hits = off_total = 0
    lines: list[tuple[str, int, int, int]] = []

    for p, ents in with_ent:
        r_on = recall(p["query"], namespace=NS, settings=s)
        r_off = recall(p["query"], namespace=NS, settings=s,
                       graph_searcher=empty_graph)
        ids_on = {str(m.get("event_id")) for m in (r_on.materials or [])}
        ids_off = {str(m.get("event_id")) for m in (r_off.materials or [])}
        targets = set(p["targets"])
        only = ids_on - ids_off
        only_hit = len(only & targets)
        off_hit = len(ids_off & targets)
        only_total += len(only)
        only_hits += only_hit
        off_total += len(ids_off)
        off_hits += off_hit
        if only:
            lines.append((p["query"][:22], len(only), only_hit,
                          len(only & ids_on)))

    print(f"\n{'=' * 56}")
    print("=== 图独有候选的准确率 ===")
    print(f"  图独有候选总数：{only_total}")
    print(f"  其中是正确答案：{only_hits}"
          f"（{only_hits/max(1,only_total):.1%}）")
    print(f"  关图时的候选总数：{off_total}")
    print(f"  其中是正确答案：{off_hits}"
          f"（{off_hits/max(1,off_total):.1%}）")

    print(f"\n=== 有独有候选的 query（前 8 条）===")
    print(f"  {'query':<24}{'独有':>6}{'对':>4}{'留在结果':>9}")
    for q, n, hit, kept in lines[:8]:
        print(f"  {q:<24}{n:>6}{hit:>4}{kept:>9}")

    print(f"\n=== 判定 ===")
    base_rate = off_hits / max(1, off_total)
    only_rate = only_hits / max(1, only_total)
    if only_total == 0:
        print("  = 图没有带来任何独有候选 —— 完全被其它通道覆盖")
    elif only_rate >= base_rate * 1.2:
        print(f"  ✓ 图独有候选的准确率 {only_rate:.1%} > 基线 {base_rate:.1%}"
              f"（{only_rate/max(1e-9,base_rate):.1f}×）—— 图有正向价值")
    elif only_rate <= base_rate * 0.5:
        print(f"  ✗ 图独有候选的准确率 {only_rate:.1%} < 基线 {base_rate:.1%}"
              f" —— 图带来的是噪声")
    else:
        print(f"  = 图独有候选准确率 {only_rate:.1%} 与基线 {base_rate:.1%} 相当"
              f" —— 中性")
    return 0


if __name__ == "__main__":
    sys.exit(main())
