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


def test_default_max_is_safety_only() -> None:
    """**用户要求「不限制数量」** —— 这个上限只是防写爆图的安全阀，
    必须远大于正常情形（不是 3~5 这种策略性截断）。"""
    assert DEFAULT_MAX_PER_EVENT >= 20


# ---------------------------------------------------------------- f(attention)


def test_threshold_endpoints() -> None:
    """f(0)=0.9（最严）、f(1)=0.1（最松）。"""
    from memory.core.satellite import reliability_threshold

    assert reliability_threshold(0.0) == pytest.approx(0.9)
    assert reliability_threshold(1.0) == pytest.approx(0.1)


def test_threshold_is_exponentially_decreasing() -> None:
    """**用户要求**：f(attention) 是**指数下降**型函数。"""
    from memory.core.satellite import reliability_threshold as f

    vals = [f(t / 10) for t in range(11)]
    # 严格单调下降
    assert all(a > b for a, b in zip(vals, vals[1:]))
    # 指数型：相邻比值为常数（f(t+0.1)/f(t) 恒定）
    ratios = [vals[i + 1] / vals[i] for i in range(len(vals) - 1)]
    for r in ratios:
        assert r == pytest.approx(ratios[0], rel=1e-6)


def test_threshold_clamps_input() -> None:
    from memory.core.satellite import reliability_threshold as f

    assert f(-1.0) == pytest.approx(f(0.0))
    assert f(2.0) == pytest.approx(f(1.0))
    assert f(None) == pytest.approx(f(0.0))  # type: ignore[arg-type]


def test_threshold_degenerate_config_is_constant() -> None:
    """配置写反（at_zero <= at_one）时退化常数，不抛异常。"""
    from memory.core.satellite import reliability_threshold as f

    assert f(0.0, at_zero=0.2, at_one=0.8) == pytest.approx(0.2)
    assert f(1.0, at_zero=0.2, at_one=0.8) == pytest.approx(0.2)


def test_filter_discards_low_reliability() -> None:
    """**核心**：可靠性低于 f(attention) 的边被丢弃。"""
    from memory.core.satellite import filter_by_reliability

    facts = [
        SatelliteFact(subject="a", relation="母亲", name="母亲",
                      reliability=0.95),
        SatelliteFact(subject="a", relation="猜的", name="猜的",
                      reliability=0.10),
    ]
    # attention=0 → f=0.9 → 只留 0.95
    kept = filter_by_reliability(facts, 0.0, settings=None)
    assert [k.relation for k in kept] == ["母亲"]
    # attention=1 → f=0.1 → 两条都留（0.10 >= 0.10）
    kept = filter_by_reliability(facts, 1.0, settings=None)
    assert len(kept) == 2


def test_filter_is_monotone_in_attention() -> None:
    """**用户预期的倾向**：attention 越高，留下的边越多（单调不减）。"""
    from memory.core.satellite import filter_by_reliability

    facts = [
        SatelliteFact(subject="a", relation=f"r{i}", name=f"n{i}",
                      reliability=0.1 * (i + 1))
        for i in range(9)
    ]
    counts = [len(filter_by_reliability(facts, t / 10, settings=None))
              for t in range(11)]
    assert all(a <= b for a, b in zip(counts, counts[1:])), counts
    assert counts[-1] > counts[0], "attention 高时必须能留住更多边"


def test_threshold_from_settings() -> None:
    """阈值曲线参数来自配置，可调。"""
    from memory.core.satellite import filter_by_reliability

    class S:
        SATELLITE_RELIABILITY_AT_ZERO = 0.5
        SATELLITE_RELIABILITY_AT_ONE = 0.1

    facts = [SatelliteFact(subject="a", relation="r", name="n",
                           reliability=0.6)]
    # f(0)=0.5 → 0.6 >= 0.5 留下
    assert len(filter_by_reliability(facts, 0.0, settings=S())) == 1


def test_reliability_parsed_and_clamped() -> None:
    raw = json.dumps({"facts": [
        {"subject": "a", "relation": "母亲", "name": "母亲",
         "state": "已死亡", "reliability": 0.95},
        {"subject": "a", "relation": "猜", "name": "猜", "reliability": 3},
        {"subject": "a", "relation": "漏", "name": "漏"},
    ]}, ensure_ascii=False)
    got = parse_facts(raw, subject="a", max_facts=50)
    assert got[0].reliability == pytest.approx(0.95)
    assert got[1].reliability == pytest.approx(1.0)   # 夹到上限
    assert got[2].reliability == pytest.approx(0.5)   # 缺失给中等把握


def test_prompt_asks_for_reliability() -> None:
    from memory.core.satellite import _SATELLITE_SYSTEM

    assert "reliability" in _SATELLITE_SYSTEM
    assert "不限制条数" in _SATELLITE_SYSTEM


def test_edge_stores_reliability() -> None:
    """可靠性是**边的属性**，要落库。"""
    from memory.services.satellite_graph import MERGE_SATELLITE_CYPHER

    assert "r.reliability" in MERGE_SATELLITE_CYPHER


def test_subjects_with_attention_returns_values() -> None:
    """下游要 attention 数值来算 f —— 只给名字不够。"""
    import inspect

    from memory.core import satellite

    src = inspect.getsource(satellite.subjects_with_attention)
    assert "list[tuple[str, float]]" in src
    assert "AttentionStore" in src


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
    # 门槛只是「要不要去看」，边能否留下由 f(attention) 决定，
    # 所以门槛下探到 TIER_LOW(0.3)，让曲线有发挥空间。
    assert 0.2 <= s.SATELLITE_MIN_ATTENTION <= 1.0
    assert 1 <= s.SATELLITE_MAX_SUBJECTS <= 5
    assert 0.0 < s.SATELLITE_RELIABILITY_AT_ONE < s.SATELLITE_RELIABILITY_AT_ZERO <= 1.0
