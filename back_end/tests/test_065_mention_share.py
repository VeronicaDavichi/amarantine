"""spec 065 选项 5 + 2：当日提及占比加成 + importance 归一化。

## 用户的设计

> 短时间内反复提及，用一天吧，一天内提及数量超过当日抽取实体总数，
> 按比例算强度加进去

形式化（用户确认过参数）：

```
share(e, D) = mention_count(e, D) / mention_total(D)
boost(card) = min(0.5, max over e ∈ card.entity_names of share(e, D))
importance  = min(1.0, 非提及部分 + 0.5 × boost)
```

## 用户明确接受的两个失真

1. **低活动日失真**（分母小 → 占比虚高）：「正常」
2. **实体重复切碎占比**（`海嗣` / `海嗣（考驾照/减肥中）`）：
   「没关系，真正重要的事情比重要的人更多」

所以本实现**不做**实体归并、**不做**额外的低量抑制（只用 `MIN_DAY_TOTAL` 挡极小样本）。

## 实测区分度

| 指标 | boost | 旧 importance | 新 importance |
|---|---|---|---|
| 跨度 | 0.644 | 0.135 | **0.355** |
"""

from __future__ import annotations

import inspect

import pytest

from memory.core.mention_share import (
    MIN_DAY_TOTAL,
    RAW_CAP,
    W_REPEAT,
    build_index,
    boosted_importance,
    card_boost,
    day_of,
    plan_updates,
)
from memory.core.scoring import normalize_importance


def _card(eid: str, day: str, names: list[str],
          importance: float = 0.5, boost: float = 0.0) -> dict:
    return {"event_id": eid, "date_start": f"{day}T00:00:00Z",
            "entity_names": names, "importance": importance,
            "mention_boost": boost}


# ---------------------------------------------------------------- 参数


def test_params_are_the_agreed_ones() -> None:
    """用户确认的三个参数不能被悄悄改。"""
    assert W_REPEAT == 0.5
    assert RAW_CAP == 0.5
    assert MIN_DAY_TOTAL == 30


# ---------------------------------------------------------------- 索引


def test_day_of_extracts_date() -> None:
    assert day_of("2026-12-04T10:00:00Z") == "2026-12-04"
    assert day_of("2026-12-04") == "2026-12-04"
    assert day_of(None) == ""


def test_build_index_counts_mentions() -> None:
    cards = [_card("a", "2026-01-01", ["甲", "乙"]),
             _card("b", "2026-01-01", ["甲"])]
    idx = build_index(cards)
    assert idx.totals["2026-01-01"] == 3
    assert idx.counts["2026-01-01"]["甲"] == 2
    assert idx.counts["2026-01-01"]["乙"] == 1


def test_build_index_skips_cards_without_entities_or_day() -> None:
    cards = [_card("a", "2026-01-01", []),
             {"event_id": "b", "entity_names": ["甲"]}]
    idx = build_index(cards)
    assert idx.totals == {}


def test_share_respects_min_day_total() -> None:
    """**小样本日不参与** —— 用户说低活动日失真「正常」，但仍要挡极小样本。"""
    # 只有 2 次提及（< 30）
    idx = build_index([_card("a", "2026-01-02", ["甲", "乙"])])
    assert idx.share("甲", "2026-01-02") == 0.0


def test_share_computed_when_enough_volume() -> None:
    names = [f"e{i}" for i in range(MIN_DAY_TOTAL)]
    cards = [_card(f"c{i}", "2026-01-03", [n]) for i, n in enumerate(names)]
    idx = build_index(cards)
    assert idx.share("e0", "2026-01-03") == pytest.approx(1 / MIN_DAY_TOTAL)


# ---------------------------------------------------------------- 卡片加成


def test_card_boost_takes_max_entity() -> None:
    """取卡上**最强实体** —— 多实体平均会稀释掉真正集中的那张。"""
    names = ["主"] * 40 + [f"其他{i}" for i in range(40)]
    cards = [_card(f"c{i}", "2026-01-04", [n]) for i, n in enumerate(names)]
    idx = build_index(cards)
    # 40/80 = 50%，被 RAW_CAP 封顶
    assert card_boost(["主", "其他0"], "2026-01-04", idx) == pytest.approx(
        RAW_CAP)


def test_card_boost_zero_for_unknown_day() -> None:
    idx = build_index([])
    assert card_boost(["甲"], "2026-01-05", idx) == 0.0


def test_card_boost_zero_for_cardless_input() -> None:
    idx = build_index([_card(f"c{i}", "2026-01-06", [f"x{i}"])
                       for i in range(40)])
    assert card_boost([], "2026-01-06", idx) == 0.0


# ---------------------------------------------------------------- 幂等


def test_boosted_importance_adds() -> None:
    got = boosted_importance(importance_old=0.5, mention_boost_old=0.0,
                             boost_new=0.2)
    assert got == pytest.approx(0.5 + 0.5 * 0.2)


def test_boosted_importance_is_idempotent() -> None:
    """**核心**：同数据重跑，importance 不变。

    做法是先减掉上次的加成再加新的 —— 否则每重跑一次就叠一次。
    """
    first = boosted_importance(importance_old=0.5, mention_boost_old=0.0,
                               boost_new=0.2)
    second = boosted_importance(importance_old=first, mention_boost_old=0.2,
                                boost_new=0.2)
    assert second == pytest.approx(first)


def test_boosted_importance_caps_at_one() -> None:
    got = boosted_importance(importance_old=0.95, mention_boost_old=0.0,
                             boost_new=0.5)
    assert got == pytest.approx(1.0)


def test_boosted_importance_can_lower_when_boost_shrinks() -> None:
    """当日总量变了 → boost 下降 → importance 应当跟着降（不是只能涨）。"""
    old = boosted_importance(importance_old=0.5, mention_boost_old=0.0,
                             boost_new=0.4)
    new = boosted_importance(importance_old=old, mention_boost_old=0.4,
                             boost_new=0.1)
    assert new < old


# ---------------------------------------------------------------- 计划


def test_plan_updates_flags_changed() -> None:
    cards = [_card("a", "2026-01-07", ["甲"], importance=0.5)]
    plan = plan_updates(cards)
    assert len(plan) == 1
    assert plan[0]["event_id"] == "a"


def test_plan_updates_marks_unchanged() -> None:
    """已经算过的卡（boost 相同）不应标成 changed。"""
    names = [f"e{i}" for i in range(MIN_DAY_TOTAL)]
    cards = [_card(f"c{i}", "2026-01-08", [n]) for i, n in enumerate(names)]
    first = plan_updates(cards)
    # 把结果写回卡片再跑一遍
    for card, p in zip(cards, first):
        card["importance"] = p["new_importance"]
        card["mention_boost"] = p["boost"]
    second = plan_updates(cards)
    assert all(not p["changed"] for p in second), "重跑不应再有变动"


# ---------------------------------------------------------------- 归一化


def test_normalize_importance_spreads_values() -> None:
    got = normalize_importance([0.50, 0.55, 0.60, 0.635])
    assert got[0] == pytest.approx(0.0)
    assert got[-1] == pytest.approx(1.0)
    assert 0.0 < got[1] < got[2] < 1.0


def test_normalize_importance_degenerate_returns_half() -> None:
    """跨度太小 → 全部 0.5（**不要假装能区分**）。"""
    got = normalize_importance([0.500, 0.501, 0.502], min_span=0.02)
    assert got == [0.5, 0.5, 0.5]


def test_normalize_importance_identical_values() -> None:
    assert normalize_importance([0.55, 0.55]) == [0.5, 0.5]


def test_normalize_importance_empty() -> None:
    assert normalize_importance([]) == []


# ---------------------------------------------------------------- 接线


def test_config_flags_exist_and_are_used() -> None:
    from memory.config import Settings

    # pydantic v2 不把字段暴露成类属性 —— 要查 model_fields
    fields = Settings.model_fields
    assert "IMPORTANCE_NORMALIZE_ENABLED" in fields
    assert "IMPORTANCE_MIN_SPAN" in fields
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "IMPORTANCE_NORMALIZE_ENABLED" in src
    assert "IMPORTANCE_MIN_SPAN" in src


def test_recall_traces_normalization() -> None:
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "importance_normalized" in src
    assert "importance_degenerate" in src


def test_backfill_script_exists() -> None:
    from pathlib import Path

    p = Path(__file__).resolve().parents[2] / "harness" / "apply_mention_boost.py"
    assert p.exists()
    src = p.read_text(encoding="utf-8")
    assert "plan_updates" in src
    assert "--apply" in src
