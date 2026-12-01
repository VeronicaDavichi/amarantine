"""spec 071：图作为默认主路径，「找原文」时降图。

## 用户的指示

> 查询操作除非要找原文，否则还是尽量查图

## 权重依据（实测扫描）

句子级 60 条（**这批是「找原文」类**）：

```
权重 0.5 / 1.0 / 1.5 → hit@1 0.867, hit@5 0.983, MRR 0.912（完全相同）
权重 2.0 / 3.0 / 5.0 → 0.850 / 0.833 / 0.833（开始掉）
```

所以 1.5 是「不伤害找原文」的上限，图影响力是 0.5 时的 3 倍。
"""

from __future__ import annotations

import inspect

import pytest

from memory.core.query_kind import is_original_lookup


# ---------------------------------------------------------------- 识别


def test_quote_marks_detected() -> None:
    for q in ("「上厕所不冲厕所」原文怎么说",
              '他说过"这个方案不行"',
              "“猫猫糕”是哪来的"):
        hit, sig = is_original_lookup(q)
        assert hit, q
        assert sig


def test_original_words_detected() -> None:
    for q in ("乌角鲨的原话是什么", "他怎么说的", "我记得有句话",
              "那个句子出自哪", "搜一下这句话"):
        hit, _ = is_original_lookup(q)
        assert hit, q


def test_normal_query_not_original() -> None:
    for q in ("关于乌角鲨的事", "猫猫糕", "最近的安排",
              "乌角鲨这件事有哪些参与者"):
        hit, sig = is_original_lookup(q)
        assert not hit, f"{q} 被误判为找原文"
        assert sig == ""


def test_short_fragment_not_flagged() -> None:
    """原文片段（无引号无措辞）不判 —— 它走常规 1.5，实测不伤害。"""
    hit, _ = is_original_lookup("上厕所不冲厕所")
    assert not hit


def test_known_names_stripped() -> None:
    """实体名里的「原话」不算信号。"""
    hit, _ = is_original_lookup("原话甲最近怎么样", known_names=["原话甲"])
    assert not hit


def test_empty_query() -> None:
    hit, sig = is_original_lookup("")
    assert not hit and sig == ""


def test_signal_is_diagnosable() -> None:
    """返回信号要能说清「为什么判成找原文」。"""
    _, sig = is_original_lookup("他说过\"某个方案\"")
    assert sig.startswith("引用:")


# ---------------------------------------------------------------- 权重


def test_normal_weight_is_1_5() -> None:
    from memory.config import Settings

    assert Settings().NORMAL_GRAPH_WEIGHT == pytest.approx(1.5)


def test_original_weight_is_lower() -> None:
    from memory.config import Settings

    s = Settings()
    assert s.ORIGINAL_GRAPH_WEIGHT == pytest.approx(0.5)
    assert s.ORIGINAL_GRAPH_WEIGHT < s.NORMAL_GRAPH_WEIGHT


def test_provenance_higher_than_normal() -> None:
    from memory.config import Settings

    s = Settings()
    assert s.PROVENANCE_GRAPH_WEIGHT > s.NORMAL_GRAPH_WEIGHT


def test_weight_order_complete() -> None:
    """三类权重的完整顺序：找原文 < 常规 < 溯源。"""
    from memory.config import Settings

    s = Settings()
    assert (s.ORIGINAL_GRAPH_WEIGHT
            < s.NORMAL_GRAPH_WEIGHT
            < s.PROVENANCE_GRAPH_WEIGHT)


# ---------------------------------------------------------------- 接入


def test_recall_uses_original_lookup() -> None:
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "is_original_lookup" in src
    assert "ORIGINAL_GRAPH_WEIGHT" in src


def test_original_branch_checked_before_provenance() -> None:
    """「找原文」优先于溯源 —— 引号引述时该降图，不该升图。

    注意：`_rrf_weights` 是 `recall()` 里的**嵌套函数**，
    不能 `inspect.getsource(mod._rrf_weights)`。取 recall 源码再定位。
    """
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    pos_orig = src.find("if orig:")
    pos_prov = src.find("elif prov:")
    assert pos_orig > 0 and pos_prov > 0
    assert pos_orig < pos_prov, "找原文的分支必须在溯源之前"


def test_trace_records_original_lookup() -> None:
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "original_lookup" in src
    assert "original_signal" in src
