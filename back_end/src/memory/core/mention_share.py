"""当日提及占比 → 重要度加成（spec 065 选项 5）。

## 用户的设计

> 短时间内反复提及，用一天吧，一天内提及数量超过当日抽取实体总数，
> 按比例算强度加进去

形式化（用户确认过参数）：

```
share(e, D) = mention_count(e, D) / mention_total(D)      D = 自然日
raw(card)   = max over e ∈ card.entity_names  of share(e, D)
boost(card) = min(RAW_CAP, raw(card))
importance  = min(1.0, prior + W_REPEAT × boost)
```

## 为什么用「占比」而不是「次数」

绝对次数会让活跃日的一切都「重要」—— 一天 600 条消息的日子，
任何被提到 20 次的东西都比平静日被提到 5 次的更低频。
除以当日总量之后，两天可比。

## 实测区分度（2026-12-04，本域 3016 张卡）

| 指标 | boost | 现有 importance |
|---|---|---|
| P50 | 7.41% | 0.530 |
| P90 | **32.6%** | 0.575 |
| max | 64.5% | 0.635 |
| **跨度** | **0.644** | **0.135** |

**跨度是现有 importance 的 4.8 倍** —— 这个信号真的能拉开卡片。

## 用户明确接受的两个失真

1. **低活动日会失真**：分母小 → 占比虚高（实测某天 64.5%）。
   用户说「正常」，所以只用 `MIN_DAY_TOTAL` 挡掉极小样本，不做别的抑制。
2. **实体重复会切碎占比**（`海嗣` / `海嗣（考驾照/减肥中）` 是两个节点）。
   用户说「没关系，真正重要的事情比重要的人更多」，所以**不做实体归并**。

## 幂等性

必须能反复重算而不叠加。所以卡片上存 `mention_boost`：

```
非提及部分 = importance_old - W_REPEAT × mention_boost_old
importance_new = min(1.0, 非提及部分 + W_REPEAT × boost_new)
```

重跑同一批数据 → `boost_new == mention_boost_old` → `importance_new == importance_old`。
"""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Iterable

logger = logging.getLogger("memory.mention_share")

#: 权重（用户确认）。P90 boost 32.6% × 0.5 = +0.163。
W_REPEAT = 0.5

#: 封顶（用户确认）。抑制「分母小」导致的 60%+ 异常值。
RAW_CAP = 0.5

#: 当日提及总量下限（用户确认）。低于这个量，比例不可信。
MIN_DAY_TOTAL = 30


@dataclass(frozen=True)
class DailyIndex:
    """按自然日聚合的实体提及索引。"""

    #: 日 → 实体 → 次数
    counts: dict[str, Counter]
    #: 日 → 提及总数
    totals: dict[str, int]

    def share(self, entity: str, day: str) -> float:
        """某实体在某日的占比；日不存在或样本太小时返回 0。"""
        total = self.totals.get(day, 0)
        if total < MIN_DAY_TOTAL:
            return 0.0
        return self.counts.get(day, Counter()).get(entity, 0) / total


def day_of(value: Any) -> str:
    """从 `date_start`（ISO 串或 date）取自然日 `YYYY-MM-DD`。"""
    s = str(value or "")
    return s[:10] if len(s) >= 10 else ""


def build_index(cards: Iterable[dict]) -> DailyIndex:
    """从卡片列表建索引。

    Args:
        cards: 每条含 `date_start` 与 `entity_names`（list）。

    Returns:
        `DailyIndex`。**没有实体或没有日期的卡会被跳过** —— 它们算不出占比。
    """
    counts: dict[str, Counter] = defaultdict(Counter)
    totals: dict[str, int] = defaultdict(int)
    for c in cards:
        day = day_of(c.get("date_start"))
        names = c.get("entity_names") or []
        if not day or not names:
            continue
        for n in names:
            key = str(n)
            if not key:
                continue
            counts[day][key] += 1
            totals[day] += 1
    return DailyIndex(counts=dict(counts), totals=dict(totals))


def card_boost(entity_names: Iterable[Any], day: str,
               index: DailyIndex) -> float:
    """一张卡的加成（封顶后）。

    取卡上**最强实体**的占比 —— 一张卡讲的事围绕哪个实体最集中，
    就按那个算。多实体平均会稀释掉真正集中的那张。
    """
    best = 0.0
    for n in entity_names or []:
        s = index.share(str(n), day)
        if s > best:
            best = s
    return min(RAW_CAP, best)


def boosted_importance(
    *,
    importance_old: float,
    mention_boost_old: float,
    boost_new: float,
    w_repeat: float = W_REPEAT,
) -> float:
    """算新的 importance（**幂等**）。

    Args:
        importance_old: 卡上现有的 importance。
        mention_boost_old: 卡上现有的 `mention_boost`（没算过就是 0）。
        boost_new: 本次算出的 boost。

    Returns:
        新的 importance，封顶 1.0。

    推导：

        base = importance_old - w × boost_old     （减掉上次的提及加成）
        new  = min(1.0, base + w × boost_new)
             = min(1.0, importance_old + w × (boost_new - boost_old))

    所以同数据重跑时 `boost_new == boost_old` → 结果不变。
    """
    base = float(importance_old) - w_repeat * float(mention_boost_old)
    # 防御：历史数据可能没有 boost 字段，base 不应低于 0
    base = max(0.0, base)
    return min(1.0, base + w_repeat * float(boost_new))


def plan_updates(cards: Iterable[dict],
                 *,
                 w_repeat: float = W_REPEAT) -> list[dict]:
    """算出每张卡要写的新值（不写库）。

    Returns:
        每项 `{event_id, old_importance, new_importance, boost, changed}`。
        只有 `changed` 的才值得写。
    """
    cards = [c for c in cards if c.get("event_id")]
    index = build_index(cards)
    out: list[dict] = []
    for c in cards:
        day = day_of(c.get("date_start"))
        # **先取整再算**：写库时存的就是这四位小数，重跑必须能得到同一个数。
        # 否则每次浮点尾数的微小差异都会让 `changed` 恒为 True，
        # 幂等性只写在文档里、实际做不到。
        boost = round(card_boost(c.get("entity_names") or [], day, index), 4)
        old_imp = float(c.get("importance") or 0.0)
        old_boost = float(c.get("mention_boost") or 0.0)
        new_imp = round(boosted_importance(
            importance_old=old_imp, mention_boost_old=old_boost,
            boost_new=boost, w_repeat=w_repeat,
        ), 4)
        out.append({
            "event_id": str(c["event_id"]),
            "old_importance": round(old_imp, 4),
            "new_importance": round(new_imp, 4),
            "boost": round(boost, 4),
            "changed": abs(new_imp - old_imp) > 1e-4
            or abs(boost - old_boost) > 1e-6,
        })
    return out
