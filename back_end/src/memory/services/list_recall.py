# -*- coding: utf-8 -*-
"""列表模式（spec 064）：把「最近有什么重要的事」这类当**列表查询**，不当相似度查询。

## 为什么

spec 063 实测：「最近有什么重要的事」返回 35 条噪声（「玖念嗷询问画图有什么插件」）。
根因是**用错了工具** —— 这句话里没有任何可匹配的内容，

```
最近 / 什么 / 重要 / 事
```

这些词在语料里到处都是，BM25 和向量都「有理由」返回结果，
但返回的东西跟用户想问的毫无关系。

**用户的真实意图是「给我看看最近有什么」，优化目标是「时间 + 重要性」，
不是「与这句话多像」。**

## 判据（两条都要满足）

1. **含时间词**：最近 / 近期 / 这几天 / 上个月 / 昨天 …
2. **含泛问词、且不含具体实体**：什么 / 聊 / 忙 / 事 / 干嘛
   — 一旦 query 里有可识别实体（「最近 AI 怎么样」），就还是精确查询

第 2 条是关键：它把「最近有什么重要的事」（列表）和
「最近 AI 怎么样」（精确）区分开。没有它，所有带「最近」的查询
都会被当成列表，那是另一种误判。

## 排序

```
score = freshness × (0.5 + 0.5 × importance)
```

- `freshness` 复用 `core/scoring.py` 的半衰期公式（180 天）
- `importance` 只做加权不做主导：即使 importance=0 也保留 0.5 系数，
  否则「重要但稍旧」的记忆会被「不重要但今天」的全压掉

**注意这里没有 `relevance`** —— 列表模式下用户没说想找什么，
相关性无意义。这是它与相似度查询的根本区别。
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

logger = logging.getLogger("memory.list_recall")

#: 时间词 → 回看天数。**顺序要紧**：先匹配长的（「上个月」先于「个月」）。
_TIME_WORDS: list[tuple[str, int]] = [
    ("上个月", 60),
    ("上上周", 21),
    ("上周", 14),
    ("这周", 7),
    ("本周", 7),
    ("这两天", 3),
    ("这几天", 7),
    ("今天", 1),
    ("昨天", 2),
    ("最近", 30),
    ("近期", 30),
    # 「之前」「上次」很泛（「之前买金买贵了」也是「之前」），但判据是
    # **两条同时满足**（时间词 + 泛问词 + 无实体），精确查询会被
    # `has_entity` 拦住：「之前那个 bug 怎么修的」抽出 bug → 走精确路径。
    ("之前", 30),
    ("上次", 14),
    ("什么时候", 30),
    ("哪天", 14),
]

#: 泛问词：出现这些说明用户在问「有什么」，不是「是什么」
_VAGUE_WORDS = (
    "什么", "哪些", "都聊", "聊了", "忙", "干嘛", "做什么", "干了",
    "事", "情况", "值得", "重要",
    # 指代词：用户说「那个」说明他自己也不知道具体是什么 ——
    # 这正是列表模式要接的场景（「上次说的那个怎么样了」）
    "那个", "这个", "那件", "那事", "怎么样",
)

#: **强列表短语**：不含时间词也能判定为列表查询。
#: 这些短语的语义本身就是「给我看看有什么」，没有别的解释空间。
#: 命中后回看 `LIST_MODE_DEFAULT_DAYS` 天。
_LIST_PHRASES = (
    "值得记住", "重要的事", "都聊了什么", "有什么", "回想",
)


#: 无时间词时的兜底回看天数（与 config.LIST_MODE_DEFAULT_DAYS 默认值一致）
DEFAULT_DAYS = 30


def has_time_word(query: str) -> bool:
    """query 里有没有时间词（纯子串匹配，零成本）。

    召回热路径上的**快速筛**：没有时间词就一定不是列表查询，
    不值得为它跑 jieba 抽取去判「有没有实体」。
    """
    q = query or ""
    if any(w in q for w, _ in _TIME_WORDS):
        return True
    # 强列表短语也要放行 —— 否则「有什么值得记住的」在快速筛就被挡住了
    return any(ph in q for ph in _LIST_PHRASES)


def detect_list_intent(
    query: str,
    *,
    has_entity: bool = False,
    default_days: int = DEFAULT_DAYS,
) -> int | None:
    """判断是不是「列表查询」，是则返回回看天数。

    Args:
        query: 用户 query。
        has_entity: query 里是否含可识别的实体（人/主题）。
            **含实体就不是列表查询** —— 「最近 AI 怎么样」是精确查询。
        default_days: 无时间词时（只命中强列表短语）的兜底天数，
            来自 `settings.LIST_MODE_DEFAULT_DAYS`。

    Returns:
        回看天数；不是列表查询则 None。
    """
    q = (query or "").strip()
    if not q or has_entity:
        return None
    days: int | None = None
    for word, d in _TIME_WORDS:
        if word in q:
            days = d
            break
    if days is None:
        # 无时间词：只有**强列表短语**才继续（「有什么值得记住的」）
        if not any(ph in q for ph in _LIST_PHRASES):
            return None
        if not any(w in q for w in _VAGUE_WORDS) and "有什么" not in q:
            return None
        return int(default_days)
    if not any(w in q for w in _VAGUE_WORDS):
        return None
    return days


def _as_date(raw: Any) -> date | None:
    if not raw:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    try:
        return datetime.fromisoformat(
            str(raw).replace("Z", "+00:00")).date()
    except ValueError:
        return None


def score_row(
    row: dict,
    *,
    today: date,
    half_life_days: float = 180.0,
    attention: float | None = None,
) -> float:
    """列表模式的排序分：`freshness × (0.5 + 0.5 × attention)`。

    ## 为什么用 attention 而不是 importance（spec 066）

    用户的类比：importance 是「老师上课你用力记笔记，但你未必记得」，
    attention 是「你本身就很在意，随口就能说出来」。

    列表模式问的是「我随口能想起什么」—— 那是 **attention** 的领域。
    importance 在这里没有意义（它代表「我记了笔记」，不代表「我想得起」）。

    没配 attention（`None`）时退回 importance —— 保持与改造前一致，
    不会因为「还没开始用 attention」就变差。

    没有 relevance —— 用户没说想找什么，相关性无意义。
    """
    from memory.core.scoring import freshness

    day = _as_date(row.get("date_start")) or today
    age = max(0, (today - day).days)
    fresh = freshness(age, half_life_days=half_life_days)
    if attention is not None:
        driver = float(attention)
    else:
        try:
            driver = float(row.get("importance") or 0.0)
        except (TypeError, ValueError):
            driver = 0.0
    base = fresh * (0.5 + 0.5 * max(0.0, min(1.0, driver)))
    # 同天内 importance 往往相同（实测最近 60 天 500 张全是 0.5），
    # 只剩两个「重要性」硬信号能提供区分度：钉住 / 未解决。
    if row.get("pinned"):
        base *= 1.15
    if row.get("unresolved"):
        base *= 1.05
    return base


def list_recent(
    *,
    namespace: str,
    days: int,
    limit: int,
    settings: Any,
    store: Any = None,
    today: date | None = None,
) -> list[dict]:
    """按时间范围拉最近的卡，按 `score_row` 排序。

    Returns:
        `[{"event_id", "score", ...}]`，id 降序分。**失败返回空列表**。
    """
    from memory.services.weaviate_store import COLLECTION, WeaviateStore

    if days <= 0 or limit <= 0:
        return []
    now = today or datetime.now(timezone.utc).date()
    # **必须是完整 RFC3339**：Weaviate 的 `valueDate` 解析器要
    # `2006-01-02T15:04:05Z07:00` 格式，只给 `2026-10-31` 会报
    # 「cannot parse "" as "T"」（实测踩过）。
    since = (now - timedelta(days=days)).strftime("%Y-%m-%dT00:00:00Z")

    own = store is None
    st = store or WeaviateStore(settings)
    try:
        where = (
            "{operator: And, operands: ["
            '{path: ["namespace"], operator: Equal, valueText: '
            + __import__("json").dumps(namespace, ensure_ascii=False) + "},"
            '{path: ["is_deleted"], operator: Equal, valueBoolean: false},'
            '{path: ["date_start"], operator: GreaterThanEqual, valueDate: "'
            + since + '"}'
            "]}"
        )
        query = (
            "query { Get { "
            f"{COLLECTION}(limit: {int(max(limit * 10, 200))}, where: {where}, "
            'sort: [{path: ["date_start"], order: desc}]) '
            "{ event_id date_start importance summary pinned unresolved "
            "entity_names } } }"
        )
        data = st._graphql(query)
        rows = (data.get("Get") or {}).get(COLLECTION) or []
    except Exception as exc:  # noqa: BLE001 - 列表模式是增强，失败退回常规召回
        logger.warning("列表模式拉卡失败: %s", exc)
        return []
    finally:
        if own:
            try:
                st.close()
            except Exception:  # noqa: BLE001
                pass

    # spec 066：批量取关注度（一张卡取它实体里最高的）。
    # 与 `_detail_level_for` / `forget_scan` 用同一套「取 max」语义。
    att_map: dict[str, float] = {}
    try:
        from memory.services.entity_attention import AttentionStore

        for a in AttentionStore(
                __import__("memory.services.raw_quote", fromlist=["x"])
                .db_path_from_settings(settings)).list_all(namespace):
            if a.name:
                att_map[a.name] = a.attention
    except Exception as exc:  # noqa: BLE001 - 关注度表不可用就退回 importance
        logger.debug("列表模式取关注度失败（退回 importance）: %s", exc)

    def _att_of(row: dict) -> float | None:
        if not att_map:
            return None
        names = [str(n) for n in (row.get("entity_names") or []) if n]
        if not names:
            return None
        return max((att_map.get(n, 0.0) for n in names), default=0.0)

    scored = [
        {**r, "score": score_row(r, today=now, attention=_att_of(r))}
        for r in rows
        if r.get("event_id")
    ]
    scored.sort(key=lambda r: (-r["score"], r["event_id"]))
    # 归一化到最高 1.0（与其它路径一致，避免下游阈值语义错位）
    if scored:
        peak = scored[0]["score"] or 1.0
        for r in scored:
            r["score"] = r["score"] / peak
    return scored[:limit]
