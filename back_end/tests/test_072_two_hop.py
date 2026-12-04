"""spec 072：两跳图扩展 —— 第二级只问「还连着谁」，但关系类型要记下。

## 用户的设计

> 图延伸出两级，第二级只查关系。举例：我们查的是事情 A 的细节，
> 他的肇事者是 B，影响了 C 的精神状态，查出来后自动再扩一层，
> 把 B 有关的其他事情和人和物、A 有关的人事物、C 有关的人事物，都拉出来。
> 这个第二层都不需要他们之间的具体关系的事情，只需要他们之间有什么关系就行

随后澄清：

> 关系类型被查出就行，不用区分但是结果要有

## 实现要点

- 第二跳**只从人/物出发**（实测从事件出发会被 RELATED 5 万条大网淹没）
- 关系类型查出来进 path / trace，不用于过滤
- 不进 RRF，取 max 合并，基础分 0.4 —— 实测两跳候选全排在直接命中之后
"""

from __future__ import annotations

import inspect

import pytest

from memory.core.two_hop import (
    DEFAULT_MAX_SEEDS,
    DEFAULT_TOTAL,
    PATHS_PER_HIT,
    TwoHopHit,
    TwoHopResult,
    ViaPath,
    expand_two_hops,
)


# ---------------------------------------------------------------- 数据结构


def test_via_path_records_both_relation_types() -> None:
    """**核心**：两条边的类型都要记下来（用户：「结果要有」）。"""
    p = ViaPath(node="甲", from_seed="INVOLVES", to_target="INVOLVES")
    assert p.from_seed
    assert p.to_target


def test_hit_to_dict_includes_paths() -> None:
    h = TwoHopHit(
        event_id="evt_x", via_count=3,
        paths=[ViaPath("甲", "INVOLVES", "INVOLVES")],
    )
    d = h.to_dict()
    assert d["event_id"] == "evt_x"
    assert d["via_count"] == 3
    assert d["paths"][0]["from_seed"] == "INVOLVES"
    assert d["paths"][0]["to_target"] == "INVOLVES"


def test_result_event_ids() -> None:
    r = TwoHopResult(hits=[TwoHopHit("e1", 1), TwoHopHit("e2", 2)])
    assert r.event_ids == ["e1", "e2"]
    assert r.ok


def test_empty_seed_returns_empty() -> None:
    r = expand_two_hops([], "ns", settings=object())
    assert r.ok and r.hits == []


def test_bad_driver_returns_error() -> None:
    class Boom:
        def session(self):
            raise RuntimeError("连不上")

    r = expand_two_hops(["evt_x"], "ns", settings=object(), driver=Boom())
    assert not r.ok
    assert "连不上" in (r.error or "")


# ---------------------------------------------------------------- Cypher 约束


def test_second_hop_does_not_filter_node_type() -> None:
    """**用户指示**：二跳不区分是什么实体类型。

    Person / Entity / Action / Time / Event 都要走 —— 用户原话：
    「这个第二层都不需要他们之间的具体关系的事情，
    只需要他们之间有什么关系就行」。

    历史：spec 072 曾加过 `NOT n:Event`，因为那时 `RELATED` 有 52091 条
    假边（共享任意实体的产物），事件↔事件连成大网，`via_count=29` 零区分度。
    spec 073 把 RELATED 改成子项判定后只剩 17 条真边，理由消失。
    """
    from memory.core import two_hop

    for cy in (two_hop._ONE_HOP_CYPHER, two_hop._TWO_HOP_CYPHER):
        assert "NOT n:Event" not in cy, "不该再按节点类型过滤"
        assert "n:Person" not in cy.replace("p:Person", "")
        assert ":Action" not in cy


def test_second_hop_excludes_generic_nodes() -> None:
    """**另一条规则**：泛词不作为中间节点。

    「不区分类型」和「排除泛词」是两件事：
    - 类型（Person/Entity/Action/Time）→ 一视同仁
    - 泛词（图片/群友/代词）→ 按名字排除

    实测：放开类型后 `图片` 成了高频中间节点（via=3~4），
    它一个词就把任意两张「发过图」的卡连起来。
    """
    from memory.core import two_hop

    assert "$generic" in two_hop._TWO_HOP_CYPHER
    assert "NOT coalesce(n.name, '') IN $generic" in two_hop._TWO_HOP_CYPHER
    assert "$generic" in two_hop._ONE_HOP_CYPHER


def test_two_hop_passes_generic_param() -> None:
    import inspect

    from memory.core import two_hop

    src = inspect.getsource(two_hop.expand_two_hops)
    assert "generic_terms(settings)" in src
    assert "generic=gen" in src


def test_path_node_has_fallback_identity() -> None:
    """中间节点没有 name 时（Action/Time）也要说清是哪条路径。

    实测 `evt_d327980d` 曾出现 via=2 但路径全空 —— 因为 Action 节点
    既无 `name` 也无 `event_id`。
    """
    from memory.core import two_hop

    assert "coalesce(n.name, n.verb, n.key, elementId(n))" in (
        two_hop._TWO_HOP_CYPHER
    )


def test_second_hop_returns_relation_types() -> None:
    """Cypher 必须 `collect` 边类型（用户：「结果要有」）。"""
    from memory.core import two_hop

    src = two_hop._TWO_HOP_CYPHER
    assert "type(r1)" in src
    assert "type(r2)" in src


def test_second_hop_does_not_filter_by_type() -> None:
    """**用户要求**：「不用区分」—— 不放边类型进 WHERE。"""
    from memory.core import two_hop

    src = two_hop._TWO_HOP_CYPHER
    # 边类型只出现在 RETURN 的 collect 里，不该出现在 WHERE 的过滤中
    where_part = src.split("WHERE")[1].split("RETURN")[0] if "WHERE" in src else ""
    assert "type(r" not in where_part, "WHERE 里不该按边类型过滤"


def test_paths_capped() -> None:
    """每个结果最多记几条路径（诊断够用，不必全记）。"""
    assert 1 <= PATHS_PER_HIT <= 10


# ---------------------------------------------------------------- 接入 recall


def test_recall_has_two_hop() -> None:
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "_apply_two_hops" in src
    assert "expand_two_hops" in src


def test_two_hop_does_not_enter_rrf() -> None:
    """不进 RRF —— 它是间接关联，不该有投票权。"""
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert 'futures["two_hop"]' not in src
    assert 'channels["two_hop"]' not in src


def test_two_hop_runs_last() -> None:
    """两跳在最后一次合并之后 —— 它要用已完成的材料当种子。

    原来断言「在并集扩展之后」，但并集扩展属于**预定义语义谓词分支**，
    已按用户决策删除（活动域里那些边是 0 条，纯空转）。
    现在两跳是 `_finish` 里最后的增强步骤。
    """
    from memory.services import recall as mod

    # `_finish` 是嵌套函数，不能 getsource —— 取 recall 源码定位**调用处**
    src = inspect.getsource(mod.recall)
    call_merge = src.find("result = _merge_expanded(result)")
    call_two = src.find("result = _apply_two_hops(result)")
    assert call_merge > 0 and call_two > 0
    assert call_merge < call_two, "两跳必须在并集之后（要用已完成的材料当种子）" 


def test_two_hop_base_score_low() -> None:
    """第二跳基础分要低 —— 实测 0.4 时两跳候选全排在直接命中之后。"""
    from memory.config import Settings

    s = Settings()
    assert s.TWO_HOP_BASE_SCORE < 1.0
    assert s.TWO_HOP_ENABLED is True


def test_two_hop_quotas_sane() -> None:
    from memory.config import Settings

    s = Settings()
    assert 1 <= s.TWO_HOP_SEEDS <= 20
    assert 10 <= s.TWO_HOP_TOTAL <= 500
