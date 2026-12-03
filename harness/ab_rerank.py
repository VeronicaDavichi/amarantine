#!/usr/bin/env python3
"""A/B：RERANK_ENABLED 开 vs 关（它一直关着，但容器是好的）。

## 背景

用户发现 `amarantine-reranker` 容器 running/healthy（8083），
`/rerank` 返回正常分数（相关 1.55 / 无关 −11.03）。

而 `.env` 里是 `RERANK_ENABLED=false` —— **配置关掉了，不是不存在**。
（我之前说「rerank 不存在」是错的。）

## 要测

句子级 60 条 + 主题型 12 条：hit@1/hit@5/MRR/P/R + P50 延迟。

注意：rerank 只在 `need_detail=True`（跑内容通道）时生效。
"""
from __future__ import annotations

import copy
import os
import pathlib
import statistics
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from eval_recall import load_pairs  # noqa: E402
from memory.services.labeler import (  # noqa: E402
    bootstrap_dictionary,
    extract_entities,
)
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.recall import recall  # noqa: E402

NS = os.environ.get("MEMORY_NAMESPACE") or "qq-10000000001-v2"
DB = pathlib.Path("/mnt/e/PycharmProjects/amarantine/back_end/data/memory.db")

s = load_settings_from_project()
bootstrap_dictionary(NS, s)


def run(queries, *, rerank_on: bool) -> dict:
    cfg = copy.copy(s)
    object.__setattr__(cfg, "RERANK_ENABLED", rerank_on)
    lat = []
    ranks: list[int | None] = []
    for q, targets in queries:
        r = recall(q, namespace=NS, settings=cfg, need_detail=True)
        lat.append(float(r.elapsed_ms or 0.0))
        ids = [str(m.get("event_id")) for m in (r.materials or [])]
        rank = next((i for i, e in enumerate(ids, 1) if e in targets), None)
        ranks.append(rank)
    n = len(queries)
    hits = {k: sum(1 for x in ranks if x and x <= k) for k in (1, 5, 10)}
    mrr = sum((1.0 / x) for x in ranks if x) / n
    return {
        "hit@1": hits[1] / n, "hit@5": hits[5] / n, "hit@10": hits[10] / n,
        "mrr": mrr, "p50": statistics.median(lat),
        "p90": sorted(lat)[int(len(lat) * 0.9) - 1],
    }


def main() -> int:
    pairs = load_pairs(DB, NS, 60, 7)
    sent = [(p["query"], set(p["targets"])) for p in pairs]
    print(f"句子级 {len(sent)} 条\n")

    off = run(sent, rerank_on=False)
    on = run(sent, rerank_on=True)

    print(f"{'指标':<10}{'关':>9}{'开':>9}{'Δ':>9}")
    print("-" * 40)
    for k in ("hit@1", "hit@5", "hit@10", "mrr"):
        d = on[k] - off[k]
        mark = " ✓" if d > 0.005 else (" ✗" if d < -0.005 else " =")
        print(f"{k:<10}{off[k]:>9.3f}{on[k]:>9.3f}{d:>+9.3f}{mark}")
    for k in ("p50", "p90"):
        print(f"{k:<10}{off[k]:>9.0f}{on[k]:>9.0f}{on[k]-off[k]:>+9.0f}")

    print("\n=== 判定 ===")
    d1 = on["hit@1"] - off["hit@1"]
    dm = on["mrr"] - off["mrr"]
    cost = on["p50"] - off["p50"]
    if d1 > 0.005 or dm > 0.005:
        print(f"  ✓ 开启有收益：hit@1 {d1:+.3f} / MRR {dm:+.3f}，"
              f"P50 延迟 {cost:+.0f}ms")
    elif abs(d1) <= 0.005 and abs(dm) <= 0.005:
        print(f"  = 指标无变化（hit@1 {d1:+.3f} / MRR {dm:+.3f}），"
              f"但延迟 {cost:+.0f}ms")
        print("    → 句子级本来 hit@1 就 0.867，rerank 没空间")
    else:
        print(f"  ✗ 开启反而更差：hit@1 {d1:+.3f}")

    # 主题型：rerank 更可能有用的场景
    print("\n=== 主题型（rerank 更可能发挥的场景）===")
    topics: list[tuple[str, set[str]]] = []
    for name in ("候潮城", "猫猫糕", "海嗣", "乌角鲨", "大肥", "便携式🦆🍗"):
        r = recall(name, namespace=NS, settings=s, need_detail=True)
        ids = {str(m.get("event_id")) for m in (r.materials or [])}
        if ids:
            topics.append((f"关于{name}的事", ids))
    if topics:
        print(f"  {len(topics)} 个主题（target = 该主题词命中的卡集合）")
        print("  注：这不是严格 ground truth，只做前后对比")
        for label, rr in (("关", False), ("开", True)):
            cfg = copy.copy(s)
            object.__setattr__(cfg, "RERANK_ENABLED", rr)
            prec, lat2 = [], []
            for q, gold in topics:
                r = recall(q, namespace=NS, settings=cfg, need_detail=True)
                got = {str(m.get("event_id")) for m in (r.materials or [])}
                lat2.append(float(r.elapsed_ms or 0))
                if got:
                    prec.append(len(got & gold) / len(got))
            print(f"    {label}：precision {sum(prec)/max(1,len(prec)):.3f}"
                  f"  P50 {statistics.median(lat2):.0f}ms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
