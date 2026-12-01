"""语义边增强召回（spec 069 C）。

## 用户的设计（原话）

> 让语义边参与召回，做，不然我做边关系干嘛。但语义边带出来的信息
> **要再进向量库搜索**，其向量值需要**乘语义边强度**，
> 语义边强度很低的**直接就别乘**了，反正也 hit 不到它

## 两阶段

```
query 实体（人/主题）
  → 语义边扩展：走 OWNS / MAINTAINS / DEPENDS_ON / COLLABORATES_WITH
     得到 [(相关实体名, confidence, 边类型), ...]
  → 过滤 confidence < 阈值（省一次向量搜索 —— 用户明确要求）
  → 这些实体名再进向量库搜索
  → 结果分 × 对应边的 confidence
```

## 为什么「再进向量搜索」而不是让图直接给卡

图只知道「谁和谁有关系」，不知道「关于这件事说了什么」。
用户要的是「顺着关系找到相关实体，再去看关于那个实体的记忆」——
**关系是桥梁，向量是内容**。

## 为什么乘而不加

边越弱，它带出来的实体越不可信。乘是把「可信度」直接压到分数上，
加则会让弱边也能贡献一个正向增量（等于奖励噪声）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Iterable

logger = logging.getLogger("memory.semantic_expand")

#: 参与扩展的语义边类型。
#:
#: **不含 `RELATED`** —— 那是事件↔事件，不是「实体关系」，
#: 而且已有独立通道在用。
#: **不含 `ALIAS_OF` / `DISPLAYED_AS`** —— 那是别名映射，不是「相关性」。
SEMANTIC_PREDICATES = (
    "OWNS",
    "MAINTAINS",
    "DEPENDS_ON",
    "COLLABORATES_WITH",
)

#: 一条边带出的实体，参与向量搜索的最少 confidence。
#:
#: 低于这个值的边**直接跳过**（用户要求「很低的直接就别乘了，
#: 反正也 hit 不到它」）。跳过的收益是省一次 embedding + 一次向量搜索。
DEFAULT_MIN_CONFIDENCE = 0.6

#: 最多用几个扩展实体去搜。每次扩一个就是一次 embedding + 一次向量搜索，
#: 3 个在 1500ms 预算内可控。
DEFAULT_MAX_EXPAND = 3


@dataclass(frozen=True)
class ExpandedEntity:
    """语义边带出来的一个相关实体。"""

    name: str
    confidence: float
    predicate: str
    #: 从哪个 query 实体扩出来的（诊断用）
    via: str = ""


@dataclass
class ExpansionResult:
    """扩展结果。"""

    entities: list[ExpandedEntity] = field(default_factory=list)
    #: 被阈值挡掉的条数（诊断：证明「低强度不搜索」真的发生了）
    skipped_low: int = 0
    #: 扩展查询本身失败时的原因（不影响主流程）
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    @property
    def names(self) -> list[str]:
        return [e.name for e in self.entities]


_EXPAND_CYPHER = """
MATCH (seed)-[r:%(preds)s]-(peer)
WHERE seed.name IN $names
  AND seed.namespace = $namespace
  AND peer <> seed
  AND peer.name IS NOT NULL
  AND r.confidence IS NOT NULL
RETURN DISTINCT peer.name AS name,
       max(r.confidence) AS confidence,
       head(collect(type(r))) AS predicate,
       seed.name AS via
ORDER BY confidence DESC
LIMIT $limit
"""


def expand_semantic_neighbors(
    names: Iterable[str],
    namespace: str,
    *,
    settings: Any,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    limit: int = 50,
    driver: Any | None = None,
) -> ExpansionResult:
    """从这些实体出发，走语义边找相关实体。

    Args:
        names: query 里识别的实体/人名（种子）。
        namespace: 域 —— Cypher 里强制参与匹配（防跨域）。
        min_confidence: 低于此值的边**直接丢弃**（不参与后续向量搜索）。
            用户要求：强度太低「反正也 hit 不到」，不如省一次搜索。
        limit: 最多取几条（按 confidence 降序）。

    Returns:
        `ExpansionResult`。**任何失败返回带 error 的空结果** ——
        扩展是增强项，不能拖垮召回。
    """
    seeds = [str(n).strip() for n in (names or ()) if str(n or "").strip()]
    if not seeds:
        return ExpansionResult()

    preds = "|".join(SEMANTIC_PREDICATES)
    query = _EXPAND_CYPHER % {"preds": preds}

    owns_driver = False
    try:
        if driver is None:
            from neo4j import GraphDatabase

            driver = GraphDatabase.driver(
                str(settings.NEO4J_URI),
                auth=(str(settings.NEO4J_USER),
                      str(settings.NEO4J_PASSWORD)),
            )
            owns_driver = True
        with driver.session() as session:
            rows = session.run(
                query, names=seeds, namespace=namespace,
                limit=int(limit),
            ).data()
    except Exception as exc:  # noqa: BLE001 - 增强项，失败退回无扩展
        logger.warning("语义边扩展失败（忽略）: %s", exc)
        return ExpansionResult(error=f"{type(exc).__name__}: {exc}")
    finally:
        if owns_driver:
            try:
                driver.close()  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                pass

    kept: list[ExpandedEntity] = []
    skipped = 0
    seen: set[str] = set()
    for row in rows:
        name = str(row.get("name") or "").strip()
        if not name or name in seen:
            continue
        try:
            conf = float(row.get("confidence") or 0.0)
        except (TypeError, ValueError):
            continue
        if conf < min_confidence:
            skipped += 1
            continue
        seen.add(name)
        kept.append(ExpandedEntity(
            name=name,
            confidence=conf,
            predicate=str(row.get("predicate") or ""),
            via=str(row.get("via") or ""),
        ))

    return ExpansionResult(entities=kept, skipped_low=skipped)


def score_with_confidence(
    hits: list[dict[str, Any]],
    *,
    confidence: float,
    event_ids_containing: set[str] | None = None,
) -> list[dict[str, Any]]:
    """把一路向量结果的分**乘以**语义边强度。

    用户要求：`向量值需要乘语义边强度`。

    Args:
        hits: `search_near_vector` 的结果（每项有 `event_id` / `score`）。
        confidence: 这条边的强度（0–1）。
        event_ids_containing: 该扩展实体真正涉及的卡。传了就**只乘这些**，
            其余原样返回（避免把不相关的卡也压分）。

    Returns:
        新列表（不改原对象），`score` 已乘过。
    """
    out: list[dict[str, Any]] = []
    for h in hits or []:
        item = dict(h)
        eid = str(item.get("event_id") or "")
        if event_ids_containing is None or eid in event_ids_containing:
            try:
                item["score"] = float(item.get("score") or 0.0) * confidence
            except (TypeError, ValueError):
                item["score"] = 0.0
            item["semantic_confidence"] = confidence
        out.append(item)
    return out
