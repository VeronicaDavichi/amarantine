"""spec 059：倒排精排（rerank 不可用时的降级）。"""

from __future__ import annotations

import pytest

from memory.core.dynamic_k import Candidate
from memory.core.inverted_rerank import (
    DEFAULT_MIX,
    collect_scores,
    rerank_by_inverted,
)


def _c(eid: str, score: float) -> Candidate:
    return Candidate(event_id=eid, score=score, tokens=10)


# ---------------------------------------------------------------- collect_scores


def test_collect_takes_max_across_channels() -> None:
    """两个倒排通道命中同一张卡时取最高分。"""
    bm25 = [{"event_id": "a", "score": 3.0}, {"event_id": "b", "score": 1.0}]
    raw = [{"event_id": "a", "score": 8.0}]
    got = collect_scores(bm25, raw)
    assert got["a"] == 8.0
    assert got["b"] == 1.0


def test_collect_skips_bad_rows() -> None:
    got = collect_scores([
        {"event_id": "", "score": 1.0},
        {"score": 2.0},
        {"event_id": "c", "score": "bad"},
        {"event_id": "d", "score": 0.0},
    ])
    assert "d" not in got, "0 分不算命中"
    assert got == {}


def test_collect_empty() -> None:
    assert collect_scores([], None) == {}


# ---------------------------------------------------------------- rerank


def test_disabled_when_mix_zero() -> None:
    """mix=0 等于不启用（返回原列表）。"""
    scored = [_c("a", 0.5), _c("b", 0.3)]
    out, tr = rerank_by_inverted(scored, inverted_scores={"a": 9.0}, mix=0.0)
    assert out == scored
    assert tr["inverted_rerank"] is False


def test_no_scores_keeps_order() -> None:
    scored = [_c("a", 0.5), _c("b", 0.3)]
    out, tr = rerank_by_inverted(scored, inverted_scores={}, mix=0.5)
    assert out == scored
    assert tr["inverted_rerank"] is False


def test_no_overlap_keeps_order() -> None:
    """候选里没一张有倒排分 → 倒排没有话语权。"""
    scored = [_c("a", 0.5), _c("b", 0.3)]
    out, tr = rerank_by_inverted(scored, inverted_scores={"zzz": 9.0}, mix=0.9)
    assert out == scored
    assert tr["inverted_covered"] == 0


def test_lifts_high_bm25_candidate() -> None:
    """BM25 很高的卡应该被往前拉。"""
    scored = [_c("a", 0.9), _c("b", 0.5)]
    out, tr = rerank_by_inverted(
        scored, inverted_scores={"a": 1.0, "b": 100.0}, mix=0.5)
    assert tr["inverted_rerank"] is True
    assert tr["inverted_covered"] == 2
    assert out[0].event_id == "b", "b 的 BM25 分数高得多，应排第一"


def test_score_normalized_to_one() -> None:
    """归一化到最高 1.0 —— 与 rerank 分支一致（spec 054 的教训）。"""
    scored = [_c("a", 0.9), _c("b", 0.5), _c("c", 0.1)]
    out, _ = rerank_by_inverted(
        scored, inverted_scores={"a": 1.0, "b": 50.0}, mix=0.3)
    assert abs(out[0].score - 1.0) < 1e-9, "最高分必须是 1.0"
    assert all(c.score <= 1.0 + 1e-9 for c in out)


def test_sorted_desc() -> None:
    scored = [_c("a", 0.1), _c("b", 0.9), _c("c", 0.5)]
    out, _ = rerank_by_inverted(
        scored, inverted_scores={"a": 1.0, "b": 50.0, "c": 10.0}, mix=0.5)
    scores = [c.score for c in out]
    assert scores == sorted(scores, reverse=True)


def test_does_not_mutate_input() -> None:
    """Candidate 是 frozen，必须 replace 出新对象。"""
    scored = [_c("a", 0.5)]
    original = scored[0].score
    rerank_by_inverted(scored, inverted_scores={"a": 9.0}, mix=0.5)
    assert scored[0].score == original


def test_covered_reported() -> None:
    """`inverted_covered` 是「倒排有没有真起作用」的唯一判据。"""
    scored = [_c("a", 0.5), _c("b", 0.4), _c("c", 0.3)]
    _, tr = rerank_by_inverted(
        scored, inverted_scores={"a": 1.0}, mix=0.5)
    assert tr["inverted_covered"] == 1
    assert tr["inverted_pool"] == 3


def test_default_mix_is_conservative() -> None:
    """默认 mix 不能太高 —— 高了材料数会塌（实测 0.5 时降到 2.6 条）。"""
    assert DEFAULT_MIX <= 0.3, f"默认 {DEFAULT_MIX} 太激进"


def test_mix_one_pure_inverted() -> None:
    """mix=1 时排序完全由倒排决定（无倒排分的排最后）。"""
    scored = [_c("a", 0.9), _c("b", 0.5)]
    out, _ = rerank_by_inverted(
        scored, inverted_scores={"b": 10.0}, mix=1.0)
    assert out[0].event_id == "b"
    # a 没有倒排分 → 0 分
    assert out[-1].event_id == "a"
