"""spec 076：高 attention 主体的延伸节点（只与该主体有关的孤立点）。

## 用户的例子

> a 的 attention 很高，a 在某次对话中发生这种交流
> b：「a你发什么疯，你妈死了」
> a 说：「我妈早死了你这骂不到你」
> 这个理论上提取出来的应该是 ab 产生了骂战，a 和 b 都是主格接入骂战，
> 但是因为 a 的 attention 高，所以还可以记一个 a 延伸出去的人物节点，
> a 的母亲，状态：已死亡

## 关键设计

- **延伸节点不参与事件** —— a 的母亲没在骂战里出场，她是 a 的背景
- **只连一个主体**（a），不挂 `RELATED`，不参与两跳中间节点
- **只对高 attention 做**（用户：「适量」）
"""

from __future__ import annotations

import inspect
import json

import pytest

from memory.core.satellite import (
    DEFAULT_MAX_PER_EVENT,
    SatelliteFact,
    build_prompt,
    parse_facts,
)


# ---------------------------------------------------------------- 解析


def test_parse_user_example() -> None:
    """**用户的例子**：a 的母亲，状态已死亡。"""
    raw = ('{"facts": [{"subject": "a", "relation": "母亲", '
           '"name": "母亲", "state": "已死亡"}]}')
    got = parse_facts(raw, subject="a")
    assert len(got) == 1
    assert got[0].relation == "母亲"
    assert got[0].state == "已死亡"


def test_parse_empty() -> None:
    assert parse_facts('{"facts": []}', subject="a") == []
    assert parse_facts("", subject="a") == []
    assert parse_facts(None, subject="a") == []


def test_parse_tolerates_garbage() -> None:
    assert parse_facts("不是 json", subject="a") == []
    assert parse_facts('{"facts": [{"relation": ""}]}', subject="a") == []


def test_parse_state_null_variants() -> None:
    """`state` 的各种「空」写法都要归一成 None。

    注意别用 f-string 拼 JSON —— `}}` 会吃掉外层闭合括号，
    拼出来的 JSON 少一个 `}`，解析静默失败（我第一次就写错了）。
    """
    for raw_state in ("null", "none", "None", ""):
        raw = json.dumps({
            "facts": [{
                "subject": "a", "relation": "母亲",
                "name": "母亲", "state": raw_state,
            }],
        }, ensure_ascii=False)
        got = parse_facts(raw, subject="a")
        assert got and got[0].state is None, raw_state


def test_parse_respects_max() -> None:
    items = ", ".join(
        f'{{"subject":"a","relation":"r{i}","name":"n{i}"}}' for i in range(6)
    )
    got = parse_facts(f'{{"facts": [{items}]}}', subject="a", max_facts=2)
    assert len(got) == 2


def test_default_max_is_moderate() -> None:
    """用户说「适量」—— 每条事件最多几条。"""
    assert 1 <= DEFAULT_MAX_PER_EVENT <= 5


# ---------------------------------------------------------------- 提示词


def test_prompt_mentions_subject_and_text() -> None:
    p = build_prompt("a", "b：a你发什么疯，你妈死了\na：我妈早死了")
    assert "a" in p
    assert "你妈死了" in p


def test_prompt_asks_long_term_only() -> None:
    """提示词必须要求「长期事实」，否则会把事件本身也提出来。"""
    from memory.core.satellite import _SATELLITE_SYSTEM

    assert "长期" in _SATELLITE_SYSTEM
    assert "不要提取" in _SATELLITE_SYSTEM


# ---------------------------------------------------------------- key


def test_key_includes_subject() -> None:
    """**主体必须进 key** —— 「a 的母亲」和「b 的母亲」是两个人。"""
    from memory.services.satellite_graph import satellite_key

    a = satellite_key(SatelliteFact(subject="a", relation="母亲", name="母亲"))
    b = satellite_key(SatelliteFact(subject="b", relation="母亲", name="母亲"))
    assert a != b


# ---------------------------------------------------------------- 图写入


def test_cypher_uses_satellite_label_not_entity() -> None:
    """**不能用 Entity 标签** —— 那会让它被两跳/RELATED 当成共同实体。"""
    from memory.services.satellite_graph import MERGE_SATELLITE_CYPHER

    assert ":Satellite" in MERGE_SATELLITE_CYPHER
    assert ":Entity" not in MERGE_SATELLITE_CYPHER


def test_cypher_edge_is_extends() -> None:
    from memory.services.satellite_graph import MERGE_SATELLITE_CYPHER

    assert ":EXTENDS" in MERGE_SATELLITE_CYPHER


def test_cypher_sets_state_and_relation() -> None:
    from memory.services.satellite_graph import MERGE_SATELLITE_CYPHER

    assert "s.state" in MERGE_SATELLITE_CYPHER
    assert "r.relation" in MERGE_SATELLITE_CYPHER


def test_write_returns_zero_on_empty() -> None:
    from memory.services.satellite_graph import write_satellite_edges

    class Boom:
        def run(self, *a, **kw):
            raise AssertionError("不该被调用")

    assert write_satellite_edges(
        Boom(), namespace="ns", facts=[], created_at="t") == 0


# ---------------------------------------------------------------- 门槛


def test_pick_subjects_reads_attention() -> None:
    """只挑 attention 达标的主体。"""
    from memory.core import satellite

    src = inspect.getsource(satellite.pick_subjects)
    assert "AttentionStore" in src
    assert "max_attention" in src
    assert "SATELLITE_MIN_ATTENTION" in src


def test_pick_subjects_no_store_returns_empty() -> None:
    """attention 表不可用时返回空 —— 增强项不该阻断写卡。"""
    from memory.core.satellite import pick_subjects

    got = pick_subjects(["a"], "ns", settings=object())
    assert got == []


# ---------------------------------------------------------------- 接入


def test_remember_wires_satellite() -> None:
    from memory.services import remember as mod

    src = inspect.getsource(mod)
    assert "_write_satellite_facts" in src
    assert "SATELLITE_ENABLED" in src


def test_satellite_failure_does_not_break_card() -> None:
    """整个 `_write_satellite_facts` 必须吞异常。"""
    from memory.services import remember as mod

    src = inspect.getsource(mod._write_satellite_facts)
    assert "except Exception" in src


def test_config_items_exist() -> None:
    from memory.config import Settings

    s = Settings()
    assert s.SATELLITE_ENABLED is True
    assert 0.5 <= s.SATELLITE_MIN_ATTENTION <= 1.0
    assert 1 <= s.SATELLITE_MAX_SUBJECTS <= 5
