"""倒排精排：用 BM25 分数重排候选（spec 059）。

## 与 cross-encoder rerank 的区别

| | cross-encoder | 倒排（本模块） |
|---|---|---|
| 依据 | query 与文档的**语义交互** | 词频 / IDF / 长度归一化 |
| 成本 | 每条一次前向推理（CPU 上 ~120ms/条） | 复用已有 BM25 分，**零额外计算** |
| 何时用 | 服务可用时 | 服务不可用时的降级 |

## 为什么不能纯倒排排序

只有被倒排通道召回的卡有 BM25 分。向量/图独家的卡分是 0 ——
纯按倒排排会把它们全踹到最后，丢掉语义召回的价值。

所以是**混合**：`final = rrf_norm * (1 - mix) + inverted_norm * mix`。
`mix` 越小越信任 RRF（多路融合），越大越信任倒排（字面精确度）。

## 与 spec 054 的同一个坑

精排后分数尺度变了，`RECALL_COUNT_MIN_SCORE` 的语义跟着变。
所以**必须归一化到「最高分 = 1.0」** —— 与 rerank 那条分支完全一致的处理，
否则 `min_score=0.5` 会把材料全砍光。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("memory.inverted_rerank")

#: 默认混合权重：0.25。
#:
#: **真正的默认值在 `config.INVERTED_RERANK_MIX`**，这里只是「调用方没传
#: 且没读配置」时的兜底 —— 两个值必须一致，否则测试和线上行为会分叉。
#:
#: 为什么是 0.25 而不是更高（实测句子级 60 样本）：
#:
#: | mix | hit@1 | MRR | 平均材料数 |
#: |---|---|---|---|
#: | 关闭 | 0.683 | 0.780 | 10.1 |
#: | **0.25** | **0.867** | **0.921** | 5.7 |
#: | 0.30 | 0.900 | 0.936 | 4.9 |
#: | 0.40 | 0.900 | 0.938 | **3.5** |
#:
#: `hit@1` 在 0.30 以上就不再涨，但材料数塌得很快 —— 因为倒排精排让分数
#: 分布变陡，`RECALL_DROP_RATIO=0.6` 在这条陡线上会砍掉更多。
#: 0.25 是「hit@1 提升 0.184」与「还留 5-6 条材料」的平衡点。
DEFAULT_MIX = 0.25


def collect_scores(*hit_lists: list[dict[str, Any]]) -> dict[str, float]:
    """从各倒排通道的命中里收集 `{event_id: 最高分}`。

    多个倒排通道（summary BM25 / 原文 BM25）命中同一张卡时取**最高分** ——
    两个通道搜的是不同字段，同一张卡在其中一路命中得更强就是更强的证据。
    """
    out: dict[str, float] = {}
    for hits in hit_lists:
        for h in hits or []:
            eid = h.get("event_id")
            if not eid:
                continue
            try:
                score = float(h.get("score") or 0.0)
            except (TypeError, ValueError):
                continue
            if score > out.get(eid, 0.0):
                out[eid] = score
    return out


def rerank_by_inverted(
    scored: list[Any],
    *,
    inverted_scores: dict[str, float],
    mix: float = DEFAULT_MIX,
) -> tuple[list[Any], dict[str, Any]]:
    """用倒排分数重排候选，返回 `(新候选列表, trace)`。

    Args:
        scored: `[Candidate]`，`score` 当前是 RRF 分。
        inverted_scores: `{event_id: BM25 分}`（来自 `collect_scores`）。
        mix: 倒排权重 0–1。0 = 纯 RRF（等于不启用），1 = 纯倒排。

    Returns:
        `(新列表, trace)`。trace 里给 `covered`（有倒排分的候选数）——
        **这个数小说明倒排其实没起作用**，排查时第一个要看。

    Note:
        归一化到「最高分 = 1.0」与 rerank 分支一致，否则下游
        `RECALL_COUNT_MIN_SCORE` 的相对阈值语义会错位。
    """
    trace: dict[str, Any] = {
        "inverted_rerank": False, "inverted_mix": mix,
        "inverted_pool": len(scored), "inverted_covered": 0,
    }
    if not scored or not inverted_scores or mix <= 0:
        return scored, trace

    covered = [c for c in scored if c.event_id in inverted_scores]
    trace["inverted_covered"] = len(covered)
    if not covered:
        # 一张都没被倒排召回 → 倒排在这里没有话语权，保持原样
        return scored, trace

    rrf_peak = max((c.score for c in scored), default=0.0) or 1.0
    inv_peak = max(inverted_scores.values()) or 1.0

    out: list[Any] = []
    for c in scored:
        rrf_norm = c.score / rrf_peak
        inv_norm = inverted_scores.get(c.event_id, 0.0) / inv_peak
        blended = rrf_norm * (1.0 - mix) + inv_norm * mix
        out.append(_with_score(c, blended))

    # 归一化到最高 1.0（与 rerank 分支同处理，见模块 docstring）
    peak = max((c.score for c in out), default=0.0) or 1.0
    out = [_with_score(c, c.score / peak) for c in out]
    out.sort(key=lambda c: (-c.score, c.event_id))
    trace["inverted_rerank"] = True
    return out, trace


def _with_score(candidate: Any, score: float) -> Any:
    """`Candidate` 是 frozen dataclass，只能 replace 出新对象。"""
    from dataclasses import replace

    return replace(candidate, score=float(score))
