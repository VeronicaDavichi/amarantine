#!/usr/bin/env python3
"""图权重扫描：升权会不会伤害「找原文」类查询？

## 用户的新指示

> 查询操作除非要找原文，否则还是尽量查图

这与我刚做的「常规降权 0.5」方向相反。必须先看数据：

## 关键认识

之前证明「图独有候选 0% 准确」的评测集，query 是**从原文清洗出来的**
（如「恭喜羽生家的大肥鱼获得群主授予的羽家家的鱼头」）——
那正好是**「找原文」类**！

所以那个结论只说明「找原文时图是噪声」，不能推广到所有查询。

## 要测

扫 `NORMAL_GRAPH_WEIGHT`（0.5 / 1.0 / 1.5 / 2.0 / 3.0），
看句子级（= 找原文）评测的 hit@k 变化。
"""
from __future__ import annotations

import os
import copy
import pathlib
import statistics
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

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


def run(pairs, settings) -> dict:
    hits = {1: 0, 5: 0, 10: 0}
    rr = 0.0
    nmat = []
    for p in pairs:
        r = recall(p["query"], namespace=NS, settings=settings)
        ids = [m.get("event_id") for m in (r.materials or [])]
        nmat.append(len(ids))
        rank = next((i for i, e in enumerate(ids, 1) if e in p["targets"]),
                    None)
        if rank:
            for k in hits:
                if rank <= k:
                    hits[k] += 1
            rr += 1.0 / rank
    n = len(pairs)
    return {"hit@1": hits[1] / n, "hit@5": hits[5] / n,
            "hit@10": hits[10] / n, "mrr": rr / n,
            "nmat": statistics.mean(nmat)}


def main() -> int:
    s = load_settings_from_project()
    bootstrap_dictionary(NS, s)
    pairs = load_pairs(DB, NS, 60, 7)
    print(f"句子级样本 {len(pairs)} 条（**这是「找原文」类**，query 从原文清洗来）\n")

    print(f"{'graph权重':<12}{'hit@1':>8}{'hit@5':>8}{'MRR':>8}{'材料':>7}")
    print("-" * 46)
    base = None
    for w in (0.5, 1.0, 1.5, 2.0, 3.0, 5.0):
        cfg = copy.copy(s)
        object.__setattr__(cfg, "NORMAL_GRAPH_WEIGHT", w)
        r = run(pairs, cfg)
        if base is None:
            base = r
        mark = ""
        if abs(w - 0.5) < 1e-9:
            mark = " ←现默认（降权）"
        elif abs(w - 1.0) < 1e-9:
            mark = " ←等权"
        print(f"{w:<12.1f}{r['hit@1']:>8.3f}{r['hit@5']:>8.3f}"
              f"{r['mrr']:>8.3f}{r['nmat']:>7.1f}{mark}")

    print("\n=== 判定 ===")
    print("  如果升权后 hit@1/hit@5 明显下降 → 「找原文」类会被图伤害")
    print("  如果基本不掉 → 可以全局升权（图做默认主路径）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
