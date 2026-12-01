"""spec 071：原文只在「需要细节」时才带进材料。

## 用户的判断

> 查图查出来的广度应该足够，也有足够的关系去应对聊天，
> 只有需要细节补充完善某事时，才应当查原文，
> 原文数据量相对较大，也会增加回复时参考的数据量

## 分工

| 场景 | 材料内容 | 理由 |
|---|---|---|
| 日常聊天 | **只有摘要** | 图给的广度+关系够用，原文会撑爆上下文 |
| 找原文 / 要细节 | 摘要 + **原文** | 用户要看字面、要补充完善 |

实测：默认路径 `raw_text_used_chars=0`，要细节时 667–793 字符。
"""

from __future__ import annotations

import inspect

import pytest

from memory.core.query_kind import is_original_lookup, needs_detail


# ---------------------------------------------------------------- 识别


def test_normal_queries_do_not_need_detail() -> None:
    """日常 query 不要原文 —— 这是用户明确的分工。"""
    for q in ("关于乌角鲨的事", "猫猫糕", "最近的安排",
              "乌角鲨这件事有哪些参与者", "谁受伤了"):
        hit, sig = needs_detail(q)
        assert not hit, f"{q} 不该要细节"
        assert sig == ""


def test_original_lookup_implies_detail() -> None:
    """**找原文也算要细节** —— 用户要找那句话，当然得给原文。"""
    hit, sig = needs_detail("「上厕所不冲厕所」原文怎么说")
    assert hit
    assert sig.startswith("找原文:")


def test_detail_words_triggers() -> None:
    for q in ("详细说说那件事", "具体怎么回事", "前因后果是什么",
              "展开讲讲", "一字不差地说"):
        hit, sig = needs_detail(q)
        assert hit, q
        assert sig


def test_detail_after_names_stripped() -> None:
    """实体名里的「细节」不算（「细节甲」是名字）。"""
    hit, _ = needs_detail("细节甲最近怎么样", known_names=["细节甲"])
    assert not hit


def test_original_lookup_still_works() -> None:
    """`needs_detail` 不改变 `is_original_lookup` 的行为。"""
    assert is_original_lookup("「某句话」原文")[0]
    assert not is_original_lookup("关于乌角鲨的事")[0]


# ---------------------------------------------------------------- 接入


def test_recall_gates_attach_raw_quotes() -> None:
    """`_attach_raw_quotes` 必须被条件包住 —— 默认路径不跑。"""
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    pos = src.find("_attach_raw_quotes(")
    assert pos > 0
    prior = src[max(0, pos - 400):pos]
    assert "if _want_detail" in prior, (
        "_attach_raw_quotes 没有被「要细节」条件包住 —— 默认会带原文"
    )


def test_default_path_skips_raw() -> None:
    """默认分支的 trace 必须显示 raw_text_used_chars=0。

    注意：不能用 `src.find("else:")` —— 那会命中文件里**第一个** else
    （在别的函数里）。要锚在 `if _want_detail:` 之后的那个 else。
    """
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    gate = src.find("if _want_detail:")
    assert gate > 0, "找不到 if _want_detail 分支"
    seg_start = src.find("else:", gate)
    assert seg_start > gate, "找不到它的 else 分支"
    seg = src[seg_start:seg_start + 900]
    assert '"raw_text_used_chars": 0' in seg
    assert '"detail_carried": False' in seg


def test_trace_records_detail_decision() -> None:
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "detail_carried" in src
    assert "detail_signal" in src


# ---------------------------------------------------------------- 配置一致性


def test_raw_material_config_still_exists() -> None:
    """原文预算配置还在 —— 要细节时仍受它约束。"""
    from memory.config import Settings

    s = Settings()
    assert s.RAW_MATERIAL_MAX_CHARS > 0
