"""spec 069 C：语义边扩展 → 再向量搜索 → 分数乘强度。

## 用户的设计（原话）

> 语义边带出来的信息要再进向量库搜索，其向量值需要乘语义边强度，
> 语义边强度很低的直接就别乘了，反正也 hit 不到它

## 这里锁什么

1. 低强度边**被跳过**（不发向量搜索 —— 省延迟）
2. 分数**乘** confidence（不是加）
3. `score_with_confidence` 只乘「该实体真正涉及的卡」
4. 通道失败不拖垮召回
"""

from __future__ import annotations

import inspect

import pytest

from memory.core.semantic_expand import (
    DEFAULT_MIN_CONFIDENCE,
    SEMANTIC_PREDICATES,
    ExpandedEntity,
    ExpansionResult,
    score_with_confidence,
)


# ---------------------------------------------------------------- 谓词范围


def test_predicates_exclude_event_and_alias_edges() -> None:
    """只走「实体关系」，不走事件相关/别名映射。"""
    assert "RELATED" not in SEMANTIC_PREDICATES, "事件↔事件不是实体关系"
    assert "ALIAS_OF" not in SEMANTIC_PREDICATES, "别名不是相关性"
    assert "DISPLAYED_AS" not in SEMANTIC_PREDICATES
    for want in ("OWNS", "MAINTAINS", "DEPENDS_ON", "COLLABORATES_WITH"):
        assert want in SEMANTIC_PREDICATES


# ---------------------------------------------------------------- 分数乘强度


def test_score_multiplies_confidence() -> None:
    """**核心**：向量分要**乘**边强度。"""
    hits = [{"event_id": "e1", "score": 0.8}]
    out = score_with_confidence(hits, confidence=0.5)
    assert out[0]["score"] == pytest.approx(0.4)


def test_score_zero_confidence_kills_score() -> None:
    hits = [{"event_id": "e1", "score": 0.9}]
    out = score_with_confidence(hits, confidence=0.0)
    assert out[0]["score"] == 0.0


def test_score_one_confidence_keeps_score() -> None:
    hits = [{"event_id": "e1", "score": 0.9}]
    out = score_with_confidence(hits, confidence=1.0)
    assert out[0]["score"] == pytest.approx(0.9)


def test_score_only_touches_matching_events() -> None:
    """给了 `event_ids_containing` 时，只压这些卡的分。"""
    hits = [{"event_id": "a", "score": 1.0}, {"event_id": "b", "score": 1.0}]
    out = score_with_confidence(
        hits, confidence=0.5, event_ids_containing={"a"})
    by_id = {h["event_id"]: h["score"] for h in out}
    assert by_id["a"] == pytest.approx(0.5)
    assert by_id["b"] == pytest.approx(1.0), "不该压没关系的卡"


def test_score_does_not_mutate_input() -> None:
    hits = [{"event_id": "e1", "score": 0.8}]
    score_with_confidence(hits, confidence=0.5)
    assert hits[0]["score"] == 0.8, "原对象被改了"


def test_score_records_confidence() -> None:
    hits = [{"event_id": "e1", "score": 0.8}]
    out = score_with_confidence(hits, confidence=0.7)
    assert out[0]["semantic_confidence"] == 0.7


def test_score_handles_bad_score() -> None:
    hits = [{"event_id": "e1", "score": None}, {"event_id": "e2"}]
    out = score_with_confidence(hits, confidence=0.5)
    assert out[0]["score"] == 0.0
    assert out[1]["score"] == 0.0


# ---------------------------------------------------------------- 扩展结果


def test_expansion_result_empty_ok() -> None:
    r = ExpansionResult()
    assert r.ok
    assert r.names == []


def test_expansion_result_error_not_ok() -> None:
    r = ExpansionResult(error="boom")
    assert not r.ok


def test_expanded_entity_fields() -> None:
    e = ExpandedEntity(name="甲", confidence=0.8, predicate="OWNS", via="乙")
    assert e.name == "甲"
    assert e.confidence == 0.8
    assert e.predicate == "OWNS"


def test_default_min_confidence_is_meaningful() -> None:
    """阈值不能是 0（那就不跳过了）也不能太高（会丢光）。"""
    assert 0.5 <= DEFAULT_MIN_CONFIDENCE <= 0.8


# ---------------------------------------------------------------- 接入 recall


def test_recall_has_semantic_channel() -> None:
    """`recall()` 里必须有 semantic 的注册 + 组装两处。"""
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "run_semantic" in src, "没找到 run_semantic"
    assert '"semantic"' in src, "没注册到 futures"
    # **组装也必须检查** —— 我第一次只注册没组装，
    # 通道跑了（channel_ms 有数）却不出现在 channels 里。
    assert 'channels["semantic"]' in src, (
        "没把 semantic 组装进 channels —— 通道会执行但结果被丢掉"
    )


def test_semantic_channel_is_config_gated() -> None:
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "SEMANTIC_EXPAND_ENABLED" in src


def test_embed_texts_imported_at_module_level() -> None:
    """`embed_texts` 必须模块级导入。

    它在函数内用；如果只 import 了 `EmbeddingError` 就调 `embed_texts`，
    会抛 NameError 被 `except` 吞掉 → 通道**静默永远返回空**。
    这个坑真的踩过（半小时才定位）。
    """
    from memory.services import recall as mod

    assert hasattr(mod, "embed_texts"), "embed_texts 没在模块级导入"
    src = inspect.getsource(mod.recall)
    assert "from memory.services.embedding import" not in src, (
        "recall() 内不许 import EmbeddingError/embed_texts（会遮蔽模块级符号）"
    )


# ---------------------------------------------------------------- 真库（可选）


def test_expand_returns_error_not_raise_on_bad_driver() -> None:
    """驱动挂了要返回 error 而不是抛 —— 扩展是增强项。"""
    from memory.core.semantic_expand import expand_semantic_neighbors

    class Boom:
        def session(self):
            raise RuntimeError("连不上")

    r = expand_semantic_neighbors(
        ["甲"], "ns", settings=object(), driver=Boom())
    assert not r.ok
    assert r.entities == []
    assert "连不上" in (r.error or "")


def test_expand_empty_seeds_returns_empty() -> None:
    from memory.core.semantic_expand import expand_semantic_neighbors

    r = expand_semantic_neighbors([], "ns", settings=object())
    assert r.ok and r.entities == []
    r2 = expand_semantic_neighbors(["  ", ""], "ns", settings=object())
    assert r2.ok and r2.entities == []
