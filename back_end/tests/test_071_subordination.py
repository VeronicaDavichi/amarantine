"""spec 071：从属矢量（subordination）—— 与强度正交的第二个维度。

## 用户定义

> 给边增加从属关系数值，从属关系是一个矢量，数字只可以为 0-1。
> 起始方是结束方的：上级/长辈（人人）、所有者（物人）、附属物（物物）、
> 子项（事事）、主格（事人，物事）

以及关键澄清：「现在的四种谓词只表示现在这种关系的**强度**」
—— 所以 `subordination` 与 `confidence` **正交**。
"""

from __future__ import annotations

import pytest

from memory.core.hierarchy import detect_direction, HierarchyResult
from memory.core.subordination import (
    ASYMMETRIC,
    SEMANTICS,
    ZERO_MEANS_PEER,
    SubordinationError,
    check_edge,
    merge_value,
    semantics_for,
    validate_value,
)


# ---------------------------------------------------------------- 语义表


def test_all_six_categories_covered() -> None:
    """用户列的 6 类关系都要有映射。"""
    # 人人 / 物人 / 物物 / 事事
    for pair in (("Person", "Person"), ("Entity", "Person"),
                 ("Entity", "Entity"), ("Event", "Event")):
        assert pair in SEMANTICS, f"{pair} 没定义"
    # 事人 / 物事
    for pair in (("Event", "Person"), ("Entity", "Event")):
        assert pair in SEMANTICS, f"{pair} 没定义"


def test_person_entity_also_covered() -> None:
    """现有 OWNS/MAINTAINS 是 Person→Entity，虽然用户表里没列，也要有语义。"""
    assert ("Person", "Entity") in SEMANTICS


def test_roles_match_user_definition() -> None:
    """逐条核用户给的角色名。"""
    cases = {
        ("Person", "Person"): ("上级", "下级"),
        ("Entity", "Person"): ("所有者", "组成人员"),
        ("Entity", "Entity"): ("附属物", "包括物"),
        ("Event", "Event"): ("子项", "父项"),
        ("Event", "Person"): ("主格", "宾格"),
        ("Entity", "Event"): ("主格", "宾格"),
    }
    for pair, (want_start, want_end) in cases.items():
        sem = semantics_for(*pair)
        assert want_start in sem.start_role, f"{pair} 起始角色错"
        assert want_end in sem.end_role, f"{pair} 结束角色错"


def test_undefined_pair_raises() -> None:
    with pytest.raises(SubordinationError):
        semantics_for("Alias", "Time")


def test_three_kinds_allow_zero_as_peer() -> None:
    """人人/物物/事事：0 表示平级。"""
    for pair in (("Person", "Person"), ("Entity", "Entity"),
                 ("Event", "Event")):
        assert pair in ZERO_MEANS_PEER
        assert semantics_for(*pair).zero_is_peer


def test_asymmetric_only_for_actor_relations() -> None:
    """事人/物事允许双向不同值。"""
    for pair in (("Event", "Person"), ("Entity", "Event")):
        assert pair in ASYMMETRIC
        assert semantics_for(*pair).allows_asymmetric


def test_peer_relations_not_asymmetric() -> None:
    """人人/物物/事事**不**允许双向不同（会出现互为上级）。"""
    for pair in (("Person", "Person"), ("Entity", "Entity"),
                 ("Event", "Event")):
        assert pair not in ASYMMETRIC


# ---------------------------------------------------------------- 取值校验


def test_value_range() -> None:
    assert validate_value(0.0) == 0.0
    assert validate_value(1.0) == 1.0
    assert validate_value(0.5) == 0.5


def test_value_out_of_range_rejected() -> None:
    for bad in (-0.01, 1.01, 2, -1):
        with pytest.raises(SubordinationError):
            validate_value(bad)


def test_value_nan_rejected() -> None:
    with pytest.raises(SubordinationError):
        validate_value(float("nan"))


def test_value_bad_type_rejected() -> None:
    for bad in ("abc", None, [], {}):
        with pytest.raises(SubordinationError):
            validate_value(bad)


def test_describe_zero_is_peer() -> None:
    sem = semantics_for("Person", "Person")
    assert "平级" in sem.describe(0.0)
    assert "上级" in sem.describe(0.8)


# ---------------------------------------------------------------- 双向规则


def test_asymmetric_both_directions_allowed() -> None:
    """用户例子：A -0.8-> B 且 B -0.2-> A 都合法。"""
    v1, _ = check_edge("Person", "Entity", 0.8)
    v2, _ = check_edge("Entity", "Person", 0.2)
    assert v1 == 0.8
    assert v2 == 0.2


def test_peer_relation_both_positive_rejected() -> None:
    """人人关系不能双向都有正值（互为上级矛盾）。"""
    with pytest.raises(SubordinationError):
        check_edge("Person", "Person", 0.8, reverse_value=0.7)


def test_peer_relation_one_side_zero_ok() -> None:
    """一端正、另一端 0 → 合法（A 是 B 的上级，B 对 A 无从属）。"""
    v, _ = check_edge("Person", "Person", 0.8, reverse_value=0.0)
    assert v == 0.8


def test_both_zero_ok() -> None:
    """双向都 0 = 平级。"""
    v, _ = check_edge("Person", "Person", 0.0, reverse_value=0.0)
    assert v == 0.0


# ---------------------------------------------------------------- 合并


def test_merge_takes_max() -> None:
    """多次抽取取较大值 —— 这是「客观层级」不是「可信度」。"""
    assert merge_value(0.6, 0.9) == 0.9
    assert merge_value(0.9, 0.6) == 0.9


def test_merge_first_time() -> None:
    assert merge_value(None, 0.7) == 0.7


def test_merge_validates() -> None:
    with pytest.raises(SubordinationError):
        merge_value(0.5, 1.5)


# ---------------------------------------------------------------- 层级意图


def test_detect_down() -> None:
    for q in ("张三的下级是谁", "这个项目包含哪些子项", "王五属于哪个团队"):
        d = detect_direction(q)
        assert d is not None and d.direction == "down", q


def test_detect_up() -> None:
    for q in ("李四的上级是谁", "谁管着这个组", "这批人归谁管"):
        d = detect_direction(q)
        assert d is not None and d.direction == "up", q


def test_no_trigger_returns_none() -> None:
    """没有层级触发词就不走 —— 避免无条件扩展成噪声源。"""
    for q in ("猫猫糕", "关于乌角鲨的事", "Veronica最近怎么样", ""):
        assert detect_direction(q) is None, q


def test_up_wins_over_down_when_both_present() -> None:
    """「谁管」比「管着谁」更具体，应先匹配向上。"""
    d = detect_direction("谁管着这个组的下级")
    assert d is not None and d.direction == "up"


# ---------------------------------------------------------------- 接入


def test_recall_has_hierarchy_channel() -> None:
    import inspect

    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "run_hierarchy" in src
    assert 'futures["hierarchy"]' in src
    assert 'channels["hierarchy"]' in src


def test_hierarchy_only_registered_when_intent() -> None:
    """没有意图时不注册 future —— 不能无条件跑。"""
    import inspect

    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    seg_start = src.find('futures["hierarchy"]')
    assert seg_start > 0
    # 注册之前要有 `if _hier_dir:` 守卫
    prior = src[max(0, seg_start - 200):seg_start]
    assert "if _hier_dir" in prior, "层级通道没加意图守卫"


def test_hierarchy_result_empty_ok() -> None:
    r = HierarchyResult()
    assert r.ok and r.event_ids == []

def test_known_names_stripped_before_matching() -> None:
    """**修掉的真 bug**：实体名里的层级词不算意图。

    「上级甲的下级是谁」—— 「上级」是名字的一部分，
    用户问的是「甲的下级」→ 应该 down，不是 up。
    """
    d = detect_direction("上级甲的下级是谁", known_names=["上级甲"])
    assert d is not None and d.direction == "down"


def test_known_names_not_passed_still_works() -> None:
    """不传 known_names 时退回老行为（可能误判，但不崩）。"""
    d = detect_direction("上级甲的下级是谁")
    assert d is not None


def test_known_names_empty_still_detects() -> None:
    d = detect_direction("谁管着这个组", known_names=[])
    assert d is not None and d.direction == "up"
