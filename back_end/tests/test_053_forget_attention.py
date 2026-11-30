"""spec 053 第②层：attention 让关注对象的卡进 NEED_REVIEW（不自动清）。"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from memory.core.forget_policy import (
    BUCKET_NEED_REVIEW,
    BUCKET_PROTECTED,
    BUCKET_SAFE_TO_DELETE,
    PROTECT_ATTENTION,
    ForgetCandidate,
    classify,
)

TODAY = date(2026, 11, 30)
OLD = TODAY - timedelta(days=400)


def _cand(**kw) -> ForgetCandidate:
    base = dict(
        event_id="evt_x",
        importance=0.1,
        recall_count=0,
        created_at=OLD,
        retention="normal",
        pinned=False,
        unresolved=[],
    )
    base.update(kw)
    return ForgetCandidate(**base)


def _classify(c: ForgetCandidate) -> str:
    v = classify(
        c, today=TODAY, idle_days=180, min_recalls=1, grace_days=90,
        protect_importance=0.7,
    )
    return v.bucket


def _classify_reason(c: ForgetCandidate) -> tuple[str, str]:
    v = classify(
        c, today=TODAY, idle_days=180, min_recalls=1, grace_days=90,
        protect_importance=0.7,
    )
    return v.bucket, v.reason


def test_default_attention_still_safe_to_delete() -> None:
    """没配关注度时行为不变 —— 老候选（重要度低、久未用）照旧可删。"""
    assert _classify(_cand()) == BUCKET_SAFE_TO_DELETE


def test_high_attention_goes_to_review() -> None:
    assert _classify(_cand(attention=0.8)) == BUCKET_NEED_REVIEW


def test_reason_is_high_attention() -> None:
    bucket, reason = _classify_reason(_cand(attention=0.9))
    assert bucket == BUCKET_NEED_REVIEW
    assert reason == "high_attention"


def test_below_threshold_still_delete() -> None:
    assert _classify(_cand(attention=PROTECT_ATTENTION - 0.01)) == BUCKET_SAFE_TO_DELETE


def test_at_threshold_protected() -> None:
    assert _classify(_cand(attention=PROTECT_ATTENTION)) == BUCKET_NEED_REVIEW


def test_not_protected_bucket() -> None:
    """attention 是人的意愿，不该和「钉住/图枢纽」这些硬信号同级。"""
    assert _classify(_cand(attention=1.0)) != BUCKET_PROTECTED


def test_attention_independent_of_importance() -> None:
    """importance 低但关注度高 → 仍进人工看（两条判据互相独立）。"""
    low_imp = _cand(importance=0.05, attention=0.9)
    assert _classify(low_imp) == BUCKET_NEED_REVIEW


def test_pinned_beats_attention() -> None:
    """钉住是硬信号，优先级高于 attention（都在保护侧，但走 PROTECTED）。"""
    assert _classify(_cand(pinned=True, attention=0.9)) == BUCKET_PROTECTED


def test_manual_delete_still_wins() -> None:
    """人工判了 delete，关注度不该拦 —— 人的明确指令优先。"""
    assert _classify(_cand(review_verdict="delete", attention=0.9)) == BUCKET_SAFE_TO_DELETE


def test_attention_field_defaults_to_zero() -> None:
    assert ForgetCandidate(event_id="e").attention == 0.0
