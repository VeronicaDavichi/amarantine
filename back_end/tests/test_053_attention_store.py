"""spec 053 第①层：entity_attention 存储与三档映射。"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from memory.services.entity_attention import (
    PROTECT_ATTENTION,
    TIER_HIGH,
    TIER_LOW,
    AttentionStore,
    detail_level,
)


@pytest.fixture()
def store(tmp_path) -> AttentionStore:
    return AttentionStore(tmp_path / "a.db")


# ---------------------------------------------------------------- 三档映射


@pytest.mark.parametrize(
    ("value", "want"),
    [
        (0.0, "brief"),
        (0.29, "brief"),
        (TIER_LOW, "normal"),
        (0.5, "normal"),
        (0.69, "normal"),
        (TIER_HIGH, "rich"),
        (1.0, "rich"),
    ],
)
def test_detail_level_boundaries(value: float, want: str) -> None:
    assert detail_level(value) == want


def test_detail_level_bad_input_is_brief() -> None:
    """脏输入退回默认档，不抛 —— 它在 ingest 热路径上。"""
    assert detail_level(None) == "brief"
    assert detail_level("abc") == "brief"


# ---------------------------------------------------------------- CRUD


def test_set_and_get(store) -> None:
    store.set("ns", "小张", 0.8, note="核心同事")
    got = store.get("ns", "小张")
    assert got is not None
    assert got.attention == 0.8
    assert got.note == "核心同事"
    assert got.decided_by == "manual"


def test_get_missing_returns_none(store) -> None:
    assert store.get("ns", "不存在") is None


def test_set_overwrites(store) -> None:
    store.set("ns", "小张", 0.2)
    store.set("ns", "小张", 0.9)
    assert store.get("ns", "小张").attention == 0.9


def test_since_stable_when_value_unchanged(store) -> None:
    """反复设同一个值是「再确认」，不该把 since 往前推。"""
    t1 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    t2 = datetime(2026, 6, 1, tzinfo=timezone.utc)
    a = store.set("ns", "小张", 0.8, now=t1)
    b = store.set("ns", "小张", 0.8, now=t2)
    assert a.since == b.since, "值没变，since 不该动"


def test_since_updates_when_value_changes(store) -> None:
    t1 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    t2 = datetime(2026, 6, 1, tzinfo=timezone.utc)
    a = store.set("ns", "小张", 0.1, now=t1)
    b = store.set("ns", "小张", 0.9, now=t2)
    assert a.since != b.since, "值变了，since 该更新"
    assert b.since > a.since


def test_out_of_range_rejected(store) -> None:
    with pytest.raises(ValueError):
        store.set("ns", "小张", 1.5)
    with pytest.raises(ValueError):
        store.set("ns", "小张", -0.1)


def test_empty_name_rejected(store) -> None:
    with pytest.raises(ValueError):
        store.set("ns", "   ", 0.5)


def test_delete(store) -> None:
    store.set("ns", "小张", 0.8)
    assert store.delete("ns", "小张") is True
    assert store.get("ns", "小张") is None
    assert store.delete("ns", "小张") is False


def test_namespace_isolation(store) -> None:
    store.set("a", "小张", 0.9)
    store.set("b", "小张", 0.1)
    assert store.get("a", "小张").attention == 0.9
    assert store.get("b", "小张").attention == 0.1


# ---------------------------------------------------------------- max / tier


def test_max_attention_takes_max(store) -> None:
    store.set("ns", "A", 0.9)
    store.set("ns", "B", 0.1)
    assert store.max_attention("ns", ["A", "B"]) == 0.9


def test_max_attention_empty_list(store) -> None:
    assert store.max_attention("ns", []) == 0.0


def test_max_attention_unknown_names(store) -> None:
    """都是没配的 → 0.0（默认低档），不报错。"""
    assert store.max_attention("ns", ["甲", "乙"]) == 0.0


def test_max_attention_mixed_known_unknown(store) -> None:
    store.set("ns", "A", 0.6)
    assert store.max_attention("ns", ["A", "没配的"]) == 0.6


def test_max_attention_dedups(store) -> None:
    store.set("ns", "A", 0.5)
    assert store.max_attention("ns", ["A", "A", "A"]) == 0.5


def test_tier_for_names(store) -> None:
    store.set("ns", "A", 0.9)
    store.set("ns", "B", 0.1)
    assert store.tier_for_names("ns", ["A", "B"]) == "rich"
    assert store.tier_for_names("ns", ["B"]) == "brief"
    assert store.tier_for_names("ns", []) == "brief"


def test_protect_threshold_is_between_tiers() -> None:
    """保护阈值应低于高档边界：明确关注就该拦一下自动清理。"""
    assert TIER_LOW <= PROTECT_ATTENTION <= TIER_HIGH


# ---------------------------------------------------------------- 列表


def test_list_all_sorted_desc(store) -> None:
    store.set("ns", "低", 0.1)
    store.set("ns", "高", 0.9)
    got = store.list_all("ns")
    assert [a.name for a in got] == ["高", "低"]


def test_list_all_empty(store) -> None:
    assert store.list_all("ns") == []
