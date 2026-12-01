"""图上的两种边用法：交集查询 vs 并集扩展（spec 070）。

## 用户给的定义（2026-12-01）

> 一个 0.8 强度的边附带出两个向量，一个和问题 0.4 相似度，
> 一个和问题 0.8 相似度。
>
> **交集查询**：它查询顺序是 0 就是一个 0.8 强度的关系 ——
> 两个内容同时被查出，排序按**边强度本身**。
>
> **并集扩展**：先找到一个类似 0.4 的，然后找到有一个 0.8 的边，
> 拉出来一个 0.8 相似度的内容，那么这个 0.8 相似度的状态就视为 **0.64**。

## 两者不是一回事

| | 交集 | 并集 |
|---|---|---|
| 找什么 | 同时涉及两端的事 | 从已命中点顺边摸过去 |
| 排序键 | **边强度本身** | 目标相似度 **×** 边强度 |
| 结果性质 | 「有关系」是独立证据 | 「传导来的相关性」，要打折 |
| 进 RRF？ | ✅ 独立通道 | ❌ 只做分数修正 |

## 为什么并集不能进 RRF

spec 069 C 的教训：扩展结果当独立通道投票，会把「关系人的所有卡」
重复计入，稀释原本正确的排名。并集只是**同一份相关性的传导**，
不该被当成第二票。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Iterable

logger = logging.getLogger("memory.graph_ops")

#: 语义边类型。**不含 `RELATED`**（事件↔事件）和 **`ALIAS_OF`**（别名映射）——
#: 前者已有独立通道，后者不是「相关性」。
SEMANTIC_PREDICATES = (
    "OWNS",
    "MAINTAINS",
    "DEPENDS_ON",
    "COLLABORATES_WITH",
)

#: 端点可能是人的边。交集查询要求「卡同时涉及两端」，
#: 人的连接（`INVOLVES`）和实体的连接（`MENTIONS`）都要认。
_END_REL = "INVOLVES|MENTIONS"


@dataclass(frozen=True)
class IntersectionHit:
    """交集查询的一条结果：一张卡，它同时涉及一对有关系的实体。"""

    event_id: str
    #: 这条关系的强度 —— **交集查询的排序键**（用户要求「权重按自身数据出」）
    confidence: float
    left: str
    right: str
    predicate: str


@dataclass
class IntersectionResult:
    hits: list[IntersectionHit] = field(default_factory=list)
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    @property
    def event_ids(self) -> list[str]:
        return [h.event_id for h in self.hits]


@dataclass(frozen=True)
class UnionEdge:
    """并集扩展的一条边：从某个已命中实体连出去。"""

    target: str
    confidence: float
    predicate: str
    #: 从哪个已命中实体连出去的（诊断用）
    via: str = ""


@dataclass
class UnionResult:
    edges: list[UnionEdge] = field(default_factory=list)
    #: 低于阈值的边条数（证明「弱边被跳过」）
    skipped_low: int = 0
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


def _run(cypher: str, params: dict[str, Any], settings: Any,
         driver: Any) -> list[dict[str, Any]]:
    """跑一条 Cypher，失败统一转成异常让调用方包。"""
    owns = False
    if driver is None:
        from neo4j import GraphDatabase

        driver = GraphDatabase.driver(
            str(settings.NEO4J_URI),
            auth=(str(settings.NEO4J_USER), str(settings.NEO4J_PASSWORD)),
        )
        owns = True
    try:
        with driver.session() as session:
            return list(session.run(cypher, **params).data())
    finally:
        if owns:
            try:
                driver.close()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------- 交集查询

_INTERSECTION_CYPHER = """
MATCH (a)-[r:%(preds)s]-(b)
WHERE a.namespace = $namespace
  AND b.namespace = $namespace
  AND a.name IN $names
  AND b.name IN $names
  AND a.name < b.name
  AND r.confidence IS NOT NULL
MATCH (e:Event {namespace: $namespace})-[m1:%(end_rel)s]->(a)
MATCH (e)-[m2:%(end_rel)s]->(b)
RETURN DISTINCT e.event_id AS event_id,
       max(r.confidence) AS confidence,
       a.name AS left,
       b.name AS right,
       head(collect(type(r))) AS predicate
ORDER BY confidence DESC
LIMIT $limit
"""


def find_intersections(
    names: Iterable[str],
    namespace: str,
    *,
    settings: Any,
    min_confidence: float = 0.0,
    limit: int = 50,
    driver: Any | None = None,
) -> IntersectionResult:
    """找「同时涉及一对有关系的实体」的卡，按**边强度**排序。

    ## 用户的口径

    > 在交集查询的时候，它查询顺序是 0 就是一个 0.8 强度的关系

    排序键是 `r.confidence` —— 不是内容与 query 的相似度。
    「A 和 B 之间有 0.8 的关系」这件事本身就是**独立证据**。

    Args:
        names: query 涉及的实体名（至少两个才有交集）。
        namespace: 域（Cypher 里强制参与匹配）。
        min_confidence: 低于此强度的关系不用。
        limit: 返回上限。

    Returns:
        `IntersectionResult`。**失败返回带 error 的空结果** —— 增强项。
    """
    picked = [str(n).strip() for n in (names or ()) if str(n or "").strip()]
    if len(picked) < 2:
        # 一个实体谈不上「交集」—— 这是设计上的边界，不是错误
        return IntersectionResult()

    query = _INTERSECTION_CYPHER % {
        "preds": "|".join(SEMANTIC_PREDICATES),
        "end_rel": _END_REL,
    }
    try:
        rows = _run(query, {
            "namespace": namespace,
            "names": picked,
            "limit": int(limit),
        }, settings, driver)
    except Exception as exc:  # noqa: BLE001
        logger.warning("交集查询失败（忽略）: %s", exc)
        return IntersectionResult(error=f"{type(exc).__name__}: {exc}")

    hits: list[IntersectionHit] = []
    seen: set[str] = set()
    for row in rows:
        eid = str(row.get("event_id") or "")
        if not eid or eid in seen:
            continue
        try:
            conf = float(row.get("confidence") or 0.0)
        except (TypeError, ValueError):
            continue
        if conf < min_confidence:
            continue
        seen.add(eid)
        hits.append(IntersectionHit(
            event_id=eid,
            confidence=conf,
            left=str(row.get("left") or ""),
            right=str(row.get("right") or ""),
            predicate=str(row.get("predicate") or ""),
        ))
    hits.sort(key=lambda h: (-h.confidence, h.event_id))
    return IntersectionResult(hits=hits)


# ---------------------------------------------------------------- 并集扩展

_UNION_CYPHER = """
MATCH (a)-[r:%(preds)s]-(b)
WHERE a.namespace = $namespace
  AND b.namespace = $namespace
  AND a.name IN $names
  AND b.name IS NOT NULL
  AND b.name <> a.name
  AND r.confidence IS NOT NULL
RETURN DISTINCT b.name AS target,
       max(r.confidence) AS confidence,
       head(collect(type(r))) AS predicate,
       a.name AS via
ORDER BY confidence DESC
LIMIT $limit
"""


def union_expand(
    names: Iterable[str],
    namespace: str,
    *,
    settings: Any,
    min_confidence: float = 0.0,
    limit: int = 50,
    driver: Any | None = None,
) -> UnionResult:
    """从这些实体出发，顺语义边找「还能摸到什么」。

    `names` 应该是**已命中卡涉及的实体**（不是 query 实体）——
    这是 spec 069 C 失败后修正的关键：锚点必须在「已证明相关的内容」上，
    相关性才能传导。

    Args:
        names: 已命中材料涉及的实体名。
        min_confidence: 低于此强度的边**直接丢弃**（不发起后续向量搜索）。

    Returns:
        `UnionResult`。失败返回带 error 的空结果。
    """
    picked = [str(n).strip() for n in (names or ()) if str(n or "").strip()]
    if not picked:
        return UnionResult()

    query = _UNION_CYPHER % {"preds": "|".join(SEMANTIC_PREDICATES)}
    try:
        rows = _run(query, {
            "namespace": namespace,
            "names": picked,
            "limit": int(limit),
        }, settings, driver)
    except Exception as exc:  # noqa: BLE001
        logger.warning("并集扩展失败（忽略）: %s", exc)
        return UnionResult(error=f"{type(exc).__name__}: {exc}")

    edges: list[UnionEdge] = []
    skipped = 0
    seen: set[str] = set()
    for row in rows:
        target = str(row.get("target") or "").strip()
        if not target or target in seen:
            continue
        try:
            conf = float(row.get("confidence") or 0.0)
        except (TypeError, ValueError):
            continue
        if conf < min_confidence:
            skipped += 1
            continue
        seen.add(target)
        edges.append(UnionEdge(
            target=target,
            confidence=conf,
            predicate=str(row.get("predicate") or ""),
            via=str(row.get("via") or ""),
        ))
    return UnionResult(edges=edges, skipped_low=skipped)


# ---------------------------------------------------------------- 分值传播


def propagate_score(similarity: float, confidence: float) -> float:
    """并集扩展的分值传播：`相似度 × 边强度`。

    ## 用户给的口径

    > 一个 0.8 强度的边……拉出来一个 0.8 相似度的内容，
    > 那么这个 0.8 相似度的状态就视为 0.64

    乘法：边只传递 80% 的相关性。两层 0.8 只剩 64% ——
    符合「关系越远越弱」的直觉。

    Args:
        similarity: 目标内容与 query 的相似度。
        confidence: 边的强度。

    Returns:
        传播后的分数，落在 [0, 1]。
    """
    try:
        s = max(0.0, min(1.0, float(similarity)))
        c = max(0.0, min(1.0, float(confidence)))
    except (TypeError, ValueError):
        return 0.0
    return s * c


def merge_by_max(
    base: list[dict[str, Any]],
    extra: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """按 `event_id` 取**较高分**合并，然后按分降序。

    ## 为什么取 max 而不是相加

    同一张卡如果既是原始命中、又被扩展摸到，它的相关性**上限**就是
    两者中的较大者。相加会让「被摸到两次」的卡虚高 ——
    那正是 spec 069 C 稀释排名的机制。

    Args:
        base: 主结果（含 `event_id` / `score`）。
        extra: 扩展结果（同样字段，score 已乘过边强度）。

    Returns:
        合并后的新列表（不改原对象）。
    """
    merged: dict[str, dict[str, Any]] = {}
    for item in list(base or []) + list(extra or []):
        eid = str(item.get("event_id") or "")
        if not eid:
            continue
        try:
            score = float(item.get("score") or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        cur = merged.get(eid)
        if cur is None or score > float(cur.get("score") or 0.0):
            merged[eid] = {**item, "score": score}
    return sorted(merged.values(), key=lambda m: -(m.get("score") or 0.0))
