"""spec 071 补：主格/宾格边 + ACTION 的 subordination。

## 用户要求（两项都做）

1. 补 `Person→Event` 这条边（让「主格/宾格」有地方落）
2. 给 `ACTION` / `INVOLVES` 边补 `subordination`

## 用户给的口径

> A人主责做了B事小害了自己，`A -0.8-> B`，`B -0.2-> A`
"""

from __future__ import annotations

import inspect

import pytest

from memory.models.event_card import Action
from memory.services.actant_edges import (
    DEFAULT_PATIENT_SUBORDINATION,
    DEFAULT_SUBJECT_SUBORDINATION,
    EDGE_TYPE,
    actant_links,
)


# ---------------------------------------------------------------- 主宾推导


def test_basic_subject_and_patient() -> None:
    acts = [Action(verb="做", subject="甲", patient="乙", primary=True)]
    subs, pats = actant_links(acts)
    assert len(subs) == 1 and subs[0]["name"] == "甲"
    assert len(pats) == 1 and pats[0]["name"] == "乙"


def test_user_example_values() -> None:
    """**用户口径**：主格 0.8、宾格 0.2。"""
    acts = [Action(verb="做", subject="甲", patient="乙", primary=True)]
    subs, pats = actant_links(acts)
    assert subs[0]["subordination"] == pytest.approx(
        DEFAULT_SUBJECT_SUBORDINATION)
    assert pats[0]["subordination"] == pytest.approx(
        DEFAULT_PATIENT_SUBORDINATION)
    assert DEFAULT_SUBJECT_SUBORDINATION > DEFAULT_PATIENT_SUBORDINATION


def test_nested_action_skipped() -> None:
    """嵌套动作（primary=False）的主宾是子句的，挂到这张卡会张冠李戴。"""
    acts = [Action(verb="延期", subject="甲", patient="乙", primary=False)]
    subs, pats = actant_links(acts)
    assert subs == [] and pats == []


def test_no_subject_no_patient() -> None:
    acts = [Action(verb="讨论", subject=None, patient=None, primary=True)]
    subs, pats = actant_links(acts)
    assert subs == [] and pats == []


def test_subject_equals_patient_both_sides() -> None:
    """自己对自己的动作：**两边都建**（主格 + 宾格，方向不同）。

    `甲反思甲` —— 他既是主责者（主格），也是受影响者（宾格）。
    互斥才是错的：那会丢掉一半信息。
    """
    acts = [Action(verb="反思", subject="甲", patient="甲", primary=True)]
    subs, pats = actant_links(acts)
    assert len(subs) == 1 and subs[0]["name"] == "甲"
    assert len(pats) == 1 and pats[0]["name"] == "甲"
    # 值不同 —— 这正是用户说的「双向数值不一样」
    assert subs[0]["subordination"] != pats[0]["subordination"]


def test_dedup_across_actions() -> None:
    acts = [
        Action(verb="做", subject="甲", patient="乙", primary=True),
        Action(verb="说", subject="甲", patient="丙", primary=True),
    ]
    subs, pats = actant_links(acts)
    assert len(subs) == 1, "同一个主语不该重复"
    assert len(pats) == 2


def test_subject_with_whitespace() -> None:
    acts = [Action(verb="做", subject="  甲  ", patient="   ", primary=True)]
    subs, pats = actant_links(acts)
    assert subs[0]["name"] == "甲"
    assert pats == []


def test_edge_type_reuses_involves() -> None:
    """复用 INVOLVES —— 现有 `(e)-[:INVOLVES]->(p)` 查询靠方向区分，不会串。"""
    assert EDGE_TYPE == "INVOLVES"


# ---------------------------------------------------------------- Action 模型


def test_action_has_subject_field() -> None:
    a = Action(verb="做", subject="甲", patient="乙", primary=True)
    assert a.subject == "甲"
    assert a.patient == "乙"


def test_action_subject_optional() -> None:
    a = Action(verb="做")
    assert a.subject is None


def test_action_rejects_extra_field() -> None:
    """`extra="forbid"` 仍在 —— 加字段没放松校验。"""
    with pytest.raises(Exception):
        Action(verb="做", unknown_field="x")  # type: ignore[call-arg]


# ---------------------------------------------------------------- 接入


def test_graph_outbox_writes_actant_edges() -> None:
    from memory.services import graph_outbox

    src = inspect.getsource(graph_outbox)
    assert "write_actant_edges" in src, "没调主宾边写入"


def test_action_cypher_has_subordination() -> None:
    from memory.services.graph_outbox import APPEND_ACTION_CYPHER

    # `inspect.getsource` 只接受 module/class/function，不接受字符串 ——
    # 直接断言常量内容。
    assert "subordination" in APPEND_ACTION_CYPHER, "ACTION 边没有从属值"


def test_action_items_carry_subordination() -> None:
    from memory.services import graph_outbox

    src = inspect.getsource(graph_outbox)
    assert '"subordination": (' in src or '"subordination":' in src


def test_llm_prompt_asks_for_subject() -> None:
    """提示词必须让模型给 subject —— 否则字段永远空着。"""
    from memory.services import llm_labeler

    assert "subject" in llm_labeler._SYSTEM
    assert "主格" in llm_labeler._SYSTEM


def test_llm_parses_subject() -> None:
    from memory.services import llm_labeler

    src = inspect.getsource(llm_labeler)
    assert 'item.get("subject")' in src


# ---------------------------------------------------------------- 语义表


def test_semantics_covers_person_event() -> None:
    """`Person→Event` 与 `Event→Person` 在语义表里（用户表的「事人关系」）。"""
    from memory.core.subordination import ASYMMETRIC, semantics_for

    for pair in (("Person", "Event"), ("Event", "Person")):
        sem = semantics_for(*pair)
        assert "主格" in sem.start_role
        assert "宾格" in sem.end_role
        assert pair in ASYMMETRIC, "事人关系要允许双向不同值"
