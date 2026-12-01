"""spec 071：溯源检索（图优先）+ 常规检索（图降权）。

## 用户的方案

> 在常规检索的时候图候选降权，但是在溯源类检索的时候图优先，
> 例如「A这件事有哪些参与者？」「谁受伤了？」这样的问题，就优先走图

## 为什么两类要不同

- 常规检索问「和这句话像的」→ 内容相似，vector/bm25/raw_text 强，
  图实测独有候选 **0% 准确**（基线 9.9%）→ 降权
- 溯源问「谁参与/谁受伤/谁做的」→ **结构**问题，答案在 INVOLVES 主宾格边上，
  与措辞相似无关 → 升权 + 加 provenance 通道
"""

from __future__ import annotations

import inspect

import pytest

from memory.core.provenance import (
    DEFAULT_MIN_SUBORDINATION,
    detect_provenance,
    find_provenance,
)


# ---------------------------------------------------------------- 意图识别


def test_detect_participant() -> None:
    for q in ("A这件事有哪些参与者", "都有谁在场", "涉及谁",
              "这件事关系到谁"):
        got = detect_provenance(q)
        assert got is not None and got.kind == "participant", q


def test_detect_impact() -> None:
    for q in ("谁受伤了", "影响到谁", "害了谁", "谁吃亏"):
        got = detect_provenance(q)
        assert got is not None and got.kind == "impact", q


def test_detect_agent() -> None:
    for q in ("谁做的", "谁干的", "谁主责", "谁负责"):
        got = detect_provenance(q)
        assert got is not None and got.kind == "agent", q


def test_normal_query_not_provenance() -> None:
    """常规 query 不该被判成溯源 —— 否则会错误升权图。

    注意：「Veronica最近怎么样」**已不算常规** —— spec 074 把
    「最近怎么样」加进 activity 意图词（那是「某人最近在忙什么」的变体）。
    这个测试只留真正没有意图词的 query。
    """
    for q in ("关于乌角鲨的事", "猫猫糕", "上厕所不冲厕所", ""):
        assert detect_provenance(q) is None, q


def test_impact_before_agent_order() -> None:
    """「谁受伤」比「谁做的」更具体，应先判 impact。"""
    got = detect_provenance("谁受伤了谁做的")
    assert got is not None and got.kind == "impact"


def test_known_names_stripped() -> None:
    """实体名里的触发词不算（「参与者甲」是名字）。"""
    got = detect_provenance("参与者甲说了什么", known_names=["参与者甲"])
    assert got is None


def test_default_min_subordination_meaningful() -> None:
    assert 0.1 <= DEFAULT_MIN_SUBORDINATION <= 0.6


# ---------------------------------------------------------------- 查询


def test_find_provenance_no_seed() -> None:
    r = find_provenance([], "ns", kind="agent", settings=object())
    assert r.ok and r.hits == []


def test_find_provenance_bad_kind() -> None:
    r = find_provenance(["甲"], "ns", kind="乱写", settings=object())
    assert not r.ok


def test_find_provenance_bad_driver_returns_error() -> None:
    class Boom:
        def session(self):
            raise RuntimeError("连不上")

    r = find_provenance(["甲"], "ns", kind="agent", settings=object(),
                        driver=Boom())
    assert not r.ok
    assert "连不上" in (r.error or "")


# ---------------------------------------------------------------- 接入 recall


def test_recall_has_provenance_channel() -> None:
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "run_provenance" in src
    assert 'futures["provenance"]' in src
    assert 'channels["provenance"]' in src


def test_provenance_only_when_intent() -> None:
    """没有溯源意图时不注册 —— 无条件跑会成噪声源。"""
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    seg = src.find('futures["provenance"]')
    assert seg > 0
    prior = src[max(0, seg - 200):seg]
    assert "if _prov_intent" in prior


def test_rrf_weights_downweight_graph_normally() -> None:
    """**核心**：常规检索图降权。"""
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "_rrf_weights" in src
    assert "NORMAL_GRAPH_WEIGHT" in src


def test_rrf_weights_upweight_graph_on_provenance() -> None:
    """**核心**：溯源检索图升权 + provenance 通道主导。"""
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "PROVENANCE_GRAPH_WEIGHT" in src
    assert "PROVENANCE_CHANNEL_WEIGHT" in src


def test_graph_weight_rises_from_original_to_provenance() -> None:
    """三类权重的方向：找原文 < 常规 < 溯源。

    用户后来改了指示：「除非要找原文，否则尽量查图」——
    所以**常规也升权**（1.5），不再是降权（0.5）。
    """
    from memory.config import Settings

    s = Settings()
    assert s.ORIGINAL_GRAPH_WEIGHT < 1.0, "找原文该降图"
    assert s.NORMAL_GRAPH_WEIGHT > 1.0, "常规该升图（用户：尽量查图）"
    assert s.PROVENANCE_GRAPH_WEIGHT > s.NORMAL_GRAPH_WEIGHT


def test_provenance_channel_is_strongest_on_provenance() -> None:
    """溯源时 provenance 通道权重应高于其它路。"""
    from memory.config import Settings

    s = Settings()
    assert s.PROVENANCE_CHANNEL_WEIGHT >= s.PROVENANCE_GRAPH_WEIGHT
    assert s.PROVENANCE_CHANNEL_WEIGHT > 1.0
