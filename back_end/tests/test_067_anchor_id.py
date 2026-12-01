"""spec 067：event_id 锚定原文，summary 变成可更新字段。

## 核心断言

- 同一 anchor + 不同 summary → **同一个 id**
- 没有 anchor → 退回老规则（summary 参与哈希）
- 老规则不变（兼容）
"""

from __future__ import annotations

from datetime import date

import pytest

from memory.core.event_id import make_event_id

BASE = dict(
    namespace="work",
    date_start=date(2026, 11, 30),
    date_end=None,
    types=["general"],
    entity_names=["张三"],
    summary="张三说他要换工作",
)


# ---------------------------------------------------------------- 新规则


def test_same_anchor_different_summary_same_id() -> None:
    """**核心**：摘要改了，id 不变 —— 这是「summary 可改」的地基。"""
    a = make_event_id(**BASE, anchor="msg_abc123")
    b = make_event_id(**{**BASE, "summary": "张三说要换工作，原因是不满薪资"},
                      anchor="msg_abc123")
    assert a == b, "同一原文的不同摘要必须落到同一个 id"


def test_different_anchor_different_id() -> None:
    a = make_event_id(**BASE, anchor="msg_abc123")
    b = make_event_id(**BASE, anchor="msg_def456")
    assert a != b


def test_anchor_ignores_other_fields() -> None:
    """有 anchor 时，日期/类型/实体都不参与哈希（它们是可变的派生字段）。"""
    a = make_event_id(**BASE, anchor="msg_x")
    b = make_event_id(
        **{**BASE, "date_start": date(2020, 1, 1), "types": ["work"],
           "entity_names": ["李四"]},
        anchor="msg_x",
    )
    assert a == b


def test_anchor_id_format() -> None:
    got = make_event_id(**BASE, anchor="msg_abc")
    assert got.startswith("evt_")
    assert len(got) == len("evt_") + 16


# ---------------------------------------------------------------- 老规则兼容


def test_no_anchor_uses_summary() -> None:
    """没有 anchor 时，摘要仍参与哈希（老行为完全不变）。"""
    a = make_event_id(**BASE)
    b = make_event_id(**{**BASE, "summary": "完全不同的说法"})
    assert a != b


def test_no_anchor_same_input_same_id() -> None:
    assert make_event_id(**BASE) == make_event_id(**BASE)


def test_anchor_and_no_anchor_differ() -> None:
    """有/无 anchor 必须是不同空间（前缀 `a|` 区分）。"""
    with_anchor = make_event_id(**BASE, anchor="msg_abc")
    without = make_event_id(**BASE)
    assert with_anchor != without


# ---------------------------------------------------------------- 边界


def test_empty_anchor_falls_back() -> None:
    """空串 anchor 应退回老规则（与 None 等价）。"""
    assert make_event_id(**BASE, anchor="") == make_event_id(**BASE)
    assert make_event_id(**BASE, anchor=None) == make_event_id(**BASE)


def test_anchor_with_weird_chars() -> None:
    """anchor 里可能有特殊字符（quote_id 是 msg_ + hex，但别假设）。"""
    a = make_event_id(**BASE, anchor="msg_有中文")
    b = make_event_id(**BASE, anchor="msg_有中文")
    assert a == b
    assert a != make_event_id(**BASE, anchor="msg_有英")


def test_namespace_still_isolated_with_anchor() -> None:
    """即使有 anchor，跨域也要不同 id（防两个 agent 撞）。"""
    a = make_event_id(**BASE, anchor="msg_x")
    b = make_event_id(**{**BASE, "namespace": "personal"}, anchor="msg_x")
    assert a != b
