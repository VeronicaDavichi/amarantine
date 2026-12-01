"""spec 070：交集查询与并集扩展。

## 用户给的两个口径

交集：
> 它查询顺序是 0 就是一个 0.8 强度的关系
→ 排序键是**边强度**，不是内容相似度。

并集：
> 一个 0.8 强度的边……拉出来一个 0.8 相似度的内容，
> 那么这个 0.8 相似度的状态就视为 0.64
→ 分数 = sim × confidence。
"""

from __future__ import annotations

import inspect

import pytest

from memory.core.graph_ops import (
    SEMANTIC_PREDICATES,
    IntersectionHit,
    IntersectionResult,
    UnionEdge,
    UnionResult,
    merge_by_max,
    propagate_score,
)


# ---------------------------------------------------------------- 分值传播


def test_propagate_matches_user_example() -> None:
    """**用户给的口径**：0.8 × 0.8 = 0.64。"""
    assert propagate_score(0.8, 0.8) == pytest.approx(0.64)


def test_propagate_other_combination() -> None:
    assert propagate_score(0.4, 0.8) == pytest.approx(0.32)


def test_propagate_zero_side() -> None:
    assert propagate_score(0.0, 0.8) == 0.0
    assert propagate_score(0.8, 0.0) == 0.0


def test_propagate_clamps() -> None:
    assert propagate_score(1.5, 1.5) == 1.0
    assert propagate_score(-1, 0.5) == 0.0


def test_propagate_bad_input() -> None:
    assert propagate_score(None, 0.5) == 0.0  # type: ignore[arg-type]


# ---------------------------------------------------------------- 取 max 合并


def test_merge_takes_max_not_sum() -> None:
    """**核心**：同一张卡取较大分，不相加。

    相加会让「被摸到两次」的卡虚高 —— 那是 spec 069 C 稀释排名的机制。
    """
    base = [{"event_id": "a", "score": 0.5}]
    extra = [{"event_id": "a", "score": 0.64}]
    out = merge_by_max(base, extra)
    assert len(out) == 1
    assert out[0]["score"] == pytest.approx(0.64)


def test_merge_keeps_higher_base() -> None:
    base = [{"event_id": "a", "score": 0.9}]
    extra = [{"event_id": "a", "score": 0.3}]
    assert merge_by_max(base, extra)[0]["score"] == pytest.approx(0.9)


def test_merge_adds_new() -> None:
    base = [{"event_id": "a", "score": 0.5}]
    extra = [{"event_id": "b", "score": 0.32}]
    out = merge_by_max(base, extra)
    assert {m["event_id"] for m in out} == {"a", "b"}


def test_merge_sorted_desc() -> None:
    base = [{"event_id": "a", "score": 0.3}]
    extra = [{"event_id": "b", "score": 0.9}]
    assert [m["event_id"] for m in merge_by_max(base, extra)] == ["b", "a"]


def test_merge_does_not_mutate() -> None:
    base = [{"event_id": "a", "score": 0.5}]
    merge_by_max(base, [{"event_id": "a", "score": 0.9}])
    assert base[0]["score"] == 0.5


def test_merge_skips_missing_id() -> None:
    out = merge_by_max([{"score": 0.5}], [{"event_id": "b", "score": 0.3}])
    assert [m["event_id"] for m in out] == ["b"]


def test_merge_handles_bad_score() -> None:
    out = merge_by_max([], [{"event_id": "a", "score": None}])
    assert out[0]["score"] == 0.0


# ---------------------------------------------------------------- 结果对象


def test_intersection_result_ids_in_order() -> None:
    r = IntersectionResult(hits=[
        IntersectionHit("e1", 0.9, "A", "B", "OWNS"),
        IntersectionHit("e2", 0.7, "A", "C", "OWNS"),
    ])
    assert r.event_ids == ["e1", "e2"]
    assert r.ok


def test_intersection_fewer_than_two_is_empty_not_error() -> None:
    """一个实体谈不上交集 —— 这是设计边界，不是失败。"""
    from memory.core.graph_ops import find_intersections

    r = find_intersections(["甲"], "ns", settings=object())
    assert r.ok and r.hits == []


def test_union_result_fields() -> None:
    r = UnionResult(edges=[UnionEdge("甲", 0.8, "OWNS", via="乙")],
                    skipped_low=2)
    assert r.ok
    assert r.edges[0].target == "甲"
    assert r.skipped_low == 2


def test_predicates_exclude_event_and_alias() -> None:
    assert "RELATED" not in SEMANTIC_PREDICATES
    assert "ALIAS_OF" not in SEMANTIC_PREDICATES


# ---------------------------------------------------------------- 接入 recall


def test_recall_has_both_operations() -> None:
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "_apply_intersection" in src
    assert "_apply_union_expansion" in src


def test_union_anchors_on_materials_not_query() -> None:
    """**关键修正**：并集的锚点必须是已命中的卡，不是 query 实体。

    069 C 从 query 实体扩 → 噪声。`entity_names_of(anchor_ids)` 证明
    锚点是材料（`anchor_ids` 来自 `mats`）。

    注意：`_apply_union_expansion` 是 `recall()` 里的**嵌套函数**，
    不能 `inspect.getsource(mod._apply_union_expansion)`。
    改为取 `recall` 的源码，定位到并集那一段再断言。
    """
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    start = src.find("def _apply_union_expansion")
    assert start > 0, "找不到 _apply_union_expansion"
    # 取到下一个 def 之前
    end = src.find("def _finish", start)
    seg = src[start:end if end > start else len(src)]
    assert "entity_names_of" in seg, "没从材料取实体"
    assert "anchor_ids" in seg
    assert "list(persons)" not in seg, "锚点又回到 query 实体了"
    assert "list(entities)" not in seg, "锚点又回到 query 实体了"


def test_intersection_does_not_enter_rrf() -> None:
    """交集不能进 RRF —— 实测进 RRF 会挤掉 41 条、新增 0 条。"""
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    # 不应再有 futures["intersection"]
    assert 'futures["intersection"]' not in src, (
        "交集又进 RRF 了 —— 会重复投票稀释排名"
    )
    assert 'channels["intersection"]' not in src


def test_union_does_not_enter_rrf() -> None:
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert 'futures["union"]' not in src
    assert 'channels["union"]' not in src


def test_both_config_gated() -> None:
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "INTERSECTION_ENABLED" in src
    assert "UNION_EXPANSION_ENABLED" in src
