#!/usr/bin/env python3
"""验证：现在图上的边真的能改善召回吗？（spec 071 收尾）

## 要回答

用户问：「现在看看这个能不能真的被召回，有没有改善召回效果」

## 两个维度

1. **图通道的贡献** —— 开图 vs 关图，指标差多少
2. **subordination 的贡献** —— 有没有被真正用上

## 方法

用现有评测集（句子级），注入 `graph_searcher`：
- 开图：默认 `search_by_entities`
- 关图：注入一个返回空 `GraphHits` 的函数

对比 hit@1 / hit@5 / MRR / 材料数 / 延迟。
"""
from __future__ import annotations

import os
import copy
import statistics
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.setrecursionlimit(10000)
sys.stdout.reconfigure(encoding="utf-8")

import pathlib  # noqa: E402

from eval_recall import load_pairs  # noqa: E402
from memory.services.labeler import bootstrap_dictionary  # noqa: E402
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
    """关图：返回空结果但 ok=True（不是失败，是「没有候选」）。"""
    from memory.services.graph_search import GraphHits

    return GraphHits(event_ids=[], ok=True)


def run(pairs, *, settings, graph_searcher) -> dict:
    hits = {1: 0, 5: 0, 10: 0}
    rr = 0.0
    nmat = []
    lat = []
    for p in pairs:
        r = recall(p["query"], namespace=NS, settings=settings,
                   graph_searcher=graph_searcher)
        ids = [m.get("event_id") for m in (r.materials or [])]
        nmat.append(len(ids))
        lat.append(r.elapsed_ms or 0.0)
        rank = next((i for i, e in enumerate(ids, 1) if e in p["targets"]),
                    None)
        if rank:
            for k in hits:
                if rank <= k:
                    hits[k] += 1
            rr += 1.0 / rank
    n = len(pairs)
    return {
        "hit@1": hits[1] / n, "hit@5": hits[5] / n, "hit@10": hits[10] / n,
        "mrr": rr / n, "nmat": statistics.mean(nmat),
        "p50": statistics.median(lat),
    }


def main() -> int:
    s = load_settings_from_project()
    bootstrap_dictionary(NS, s)
    pairs = load_pairs(DB, NS, 60, 7)
    print(f"句子级样本 {len(pairs)} 条（seed=7）\n")

    from memory.services.graph_search import search_by_entities

    on = run(pairs, settings=s, graph_searcher=None)          # 默认（真图）
    off = run(pairs, settings=s, graph_searcher=empty_graph)  # 关图

    print(f"{'指标':<12}{'开图':>9}{'关图':>9}{'Δ':>9}")
    print("-" * 40)
    for k in ("hit@1", "hit@5", "hit@10", "mrr"):
        d = on[k] - off[k]
        mark = " ✓" if d > 0.001 else (" =" if abs(d) <= 0.001 else " ✗")
        print(f"{k:<12}{on[k]:>9.3f}{off[k]:>9.3f}{d:>+9.3f}{mark}")
    print(f"{'材料数':<12}{on['nmat']:>9.1f}{off['nmat']:>9.1f}"
          f"{on['nmat']-off['nmat']:>+9.1f}")
    print(f"{'P50(ms)':<12}{on['p50']:>9.0f}{off['p50']:>9.0f}"
          f"{on['p50']-off['p50']:>+9.0f}")

    print("\n=== 判定 ===")
    d1 = on["hit@1"] - off["hit@1"]
    dm = on["mrr"] - off["mrr"]
    if d1 > 0.01 or dm > 0.01:
        print(f"  ✓ 图通道带来提升：hit@1 {d1:+.3f} / MRR {dm:+.3f}")
    elif abs(d1) <= 0.01 and abs(dm) <= 0.01:
        print(f"  = 图通道对句子级检索**无显著影响**"
              f"（hit@1 {d1:+.3f} / MRR {dm:+.3f}）")
        print("     → 因为句子级 query 直接从原文来，vector/bm25/raw_text 已覆盖")
        print("     → 图的价值在人名/关系类查询（见 eval_person_query）")
    else:
        print(f"  ✗ 图通道让指标变差：hit@1 {d1:+.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
