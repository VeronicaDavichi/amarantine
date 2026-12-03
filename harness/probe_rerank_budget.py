#!/usr/bin/env python3
"""rerank 在**充足预算**下有没有用？（默认 800ms 会超时降级）

## 现状

- 容器健康，直连 `/rerank` 正常
- `.env` 里 `RERANK_ENABLED=false`
- 即使打开，`RERANK_TIMEOUT_MS=800` + `RERANK_CANDIDATES=50`
  在 CPU 上必超时 → 「不可用，已降级」

所以要测：把预算放宽、候选减少之后，质量有没有提升。
"""
from __future__ import annotations

import copy
import os
import pathlib
import statistics
import sys
import time

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from eval_recall import load_pairs  # noqa: E402
from memory.services.labeler import bootstrap_dictionary  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.recall import recall  # noqa: E402

NS = os.environ.get("MEMORY_NAMESPACE") or "qq-10000000001-v2"
DB = pathlib.Path("/mnt/e/PycharmProjects/amarantine/back_end/data/memory.db")
s = load_settings_from_project()
bootstrap_dictionary(NS, s)

pairs = load_pairs(DB, NS, 40, 7)
queries = [(p["query"], set(p["targets"])) for p in pairs]
print(f"样本 {len(queries)} 条\n")

# 先单独量一次 rerank 调用的真实耗时（50 / 20 / 10 个候选）
print("=== 单次 rerank 耗时（CPU）===")
import json as _json  # noqa: E402
import urllib.request  # noqa: E402

base = str(getattr(s, "RERANK_BASE_URL", "") or "").rstrip("/")
texts_pool = ["便携式在筹备候潮城并招募玩家，说明暂有20个AI名额",
              "今天天气不错，群里没人说话",
              "猫猫糕被反复复读，说是最初的猫猫糕超级可爱",
              "有人戳了戳对方的脸并发出警告"] * 13
for n in (50, 20, 10):
    payload = _json.dumps({"query": "便携式在忙什么",
                           "texts": texts_pool[:n],
                           "raw_scores": True}).encode()
    t0 = time.monotonic()
    try:
        req = urllib.request.Request(
            f"{base}/rerank", data=payload,
            headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=120).read()
        el = (time.monotonic() - t0) * 1000
        print(f"  {n:>3} 个候选：{el:>7.0f}ms")
    except Exception as exc:  # noqa: BLE001
        print(f"  {n:>3} 个候选：失败 {type(exc).__name__}")


def run(*, rerank_on: bool, timeout_ms: int, cands: int) -> dict:
    cfg = copy.copy(s)
    object.__setattr__(cfg, "RERANK_ENABLED", rerank_on)
    object.__setattr__(cfg, "RERANK_TIMEOUT_MS", timeout_ms)
    object.__setattr__(cfg, "RERANK_CANDIDATES", cands)
    lat, ranks, degraded = [], [], 0
    for q, targets in queries:
        r = recall(q, namespace=NS, settings=cfg, need_detail=True)
        lat.append(float(r.elapsed_ms or 0))
        tr = r.trace or {}
        if (tr.get("rerank") or {}).get("skipped"):
            degraded += 1
        ids = [str(m.get("event_id")) for m in (r.materials or [])]
        ranks.append(next((i for i, e in enumerate(ids, 1) if e in targets),
                          None))
    n = len(queries)
    hits = {k: sum(1 for x in ranks if x and x <= k) for k in (1, 5, 10)}
    return {
        "hit@1": hits[1] / n, "hit@5": hits[5] / n,
        "mrr": sum((1.0 / x) for x in ranks if x) / n,
        "p50": statistics.median(lat), "degraded": degraded,
    }


print("\n=== 配置对比 ===")
rows = [
    ("关", dict(rerank_on=False, timeout_ms=800, cands=50)),
    ("开/800ms/50", dict(rerank_on=True, timeout_ms=800, cands=50)),
    ("开/4000ms/20", dict(rerank_on=True, timeout_ms=4000, cands=20)),
    ("开/8000ms/10", dict(rerank_on=True, timeout_ms=8000, cands=10)),
]
print(f"{'配置':<16}{'hit@1':>8}{'hit@5':>8}{'MRR':>8}{'P50':>8}{'降级':>6}")
print("-" * 56)
for label, kw in rows:
    r = run(**kw)
    print(f"{label:<16}{r['hit@1']:>8.3f}{r['hit@5']:>8.3f}"
          f"{r['mrr']:>8.3f}{r['p50']:>8.0f}{r['degraded']:>6}")
