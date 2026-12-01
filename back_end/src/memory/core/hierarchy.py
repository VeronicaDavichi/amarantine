# -*- coding: utf-8 -*-
"""层级查询：按从属矢量走边（spec 071 T5/T6）。

## 与其它通道的区别

| 通道 | 靠什么找 |
|---|---|
| vector / bm25 / raw_text | 内容相似 |
| graph | 实体直连 |
| intersection | 两个实体之间有关系 |
| **hierarchy** | **从属方向**（谁的下级、某物的组成、某事的子项） |

## 用户为什么需要它

`subordination` 表达的是「谁在上」这类结构信息。用内容相似度查
「张三的下级是谁」是查不到的 —— 除非恰好有张卡写了这句话。
但图里如果存了 `张三 -0.9-> 李四`（上级），就能直接走。

## 意图识别

中文里「层级」有稳定的触发词：

```
下级 / 下属 / 手下 / 属下 / 团队 / 组员 / 成员
上级 / 领导 / 老板 / 主管 / 头儿 / 谁管
子项 / 子任务 / 拆分 / 包含 / 包括 / 属于 / 归属
```

**只在这些词出现时**才走层级查询 —— 否则这一路必然返回噪声
（spec 069 C 的教训：无条件扩展 = 噪声放大器）。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Iterable

logger = logging.getLogger("memory.hierarchy")

#: 「找下级/成员/子项」的触发词 —— 顺**正方向**走边
_DOWN_WORDS = (
    "下级", "下属", "手下", "属下", "团队", "组员", "成员", "部下",
    "子项", "子任务", "拆分", "包含", "包括", "属于", "归属", "组成",
    "谁在", "管着谁", "负责哪些",
)

#: 「找上级/父项」的触发词 —— 顺**反方向**走边
_UP_WORDS = (
    "上级", "领导", "老板", "主管", "头儿", "谁管", "归谁", "谁负责",
    "父项", "上级部门", "汇报给",
)

#: 层级边类型（与 `core/graph_ops.SEMANTIC_PREDICATES` 保持一致 + 未来可扩）
HIERARCHY_PREDICATES = (
    "OWNS",
    "MAINTAINS",
    "DEPENDS_ON",
    "COLLABORATES_WITH",
)

#: 低于此值不算「有从属」，视为平级（不值得走进来）
DEFAULT_MIN_SUBORDINATION = 0.3


@dataclass(frozen=True)
class HierarchyDirection:
    """query 想要的方向。"""

    #: `down` = 找下级/成员/子项；`up` = 找上级/父项
    direction: str
    #: 命中的触发词（诊断用）
    trigger: str


@dataclass
class HierarchyHit:
    event_id: str
    #: 这条从属边的强度
    subordination: float
    #: `a -sub-> b` 里的另一端名字
    other: str
    predicate: str


@dataclass
class HierarchyResult:
    hits: list[HierarchyHit] = None  # type: ignore[assignment]
    direction: str = ""
    error: str | None = None

    def __post_init__(self) -> None:
        if self.hits is None:
            self.hits = []

    @property
    def ok(self) -> bool:
        return self.error is None

    @property
    def event_ids(self) -> list[str]:
        return [h.event_id for h in self.hits]


def detect_direction(
    query: str, known_names: Iterable[str] | None = None
) -> HierarchyDirection | None:
    """识别 query 里的层级意图。

    没有触发词 → `None`（这一路不启用，避免无条件扩展成噪声源）。

    ## 为什么要 `known_names`

    实体名本身可能含层级词：「**上级**甲的下级是谁」里，
    「上级」是名字的一部分，不是查询意图。不挖掉就会把 `down` 误判成 `up`
    （实测踩过）。

    Args:
        query: 用户 query。
        known_names: 已经从 query 里识别出的实体名。传了就先把它们
            从 query 中删掉再找触发词。

    Returns:
        `HierarchyDirection` 或 `None`。
    """
    q = str(query or "")
    if not q:
        return None
    # 先把已知实体名挖掉 —— 名字里的层级词不算意图
    for name in (known_names or ()):
        n = str(name or "").strip()
        if n and n in q:
            q = q.replace(n, " ")

    # 先看「向上」，因为它更具体（「谁管」不应被「管着谁」吃掉）
    for w in _UP_WORDS:
        if w in q:
            return HierarchyDirection(direction="up", trigger=w)
    for w in _DOWN_WORDS:
        if w in q:
            return HierarchyDirection(direction="down", trigger=w)
    return None


_CYPHER = """
MATCH (anchor)-[r:%(preds)s]->(other)
WHERE anchor.namespace = $namespace
  AND other.namespace = $namespace
  AND anchor.name IN $names
  AND r.subordination IS NOT NULL
  AND r.subordination >= $min_sub
MATCH (e:Event {namespace: $namespace})-[:INVOLVES|MENTIONS]->(anchor)
WHERE NOT EXISTS {
  MATCH (e)-[:INVOLVES|MENTIONS]->(other)
}
RETURN DISTINCT e.event_id AS event_id,
       max(r.subordination) AS subordination,
       other.name AS other,
       head(collect(type(r))) AS predicate
ORDER BY subordination DESC
LIMIT $limit
"""

#: 反方向：找「谁是我的上级」
_CYPHER_REVERSE = """
MATCH (other)-[r:%(preds)s]->(anchor)
WHERE anchor.namespace = $namespace
  AND other.namespace = $namespace
  AND anchor.name IN $names
  AND r.subordination IS NOT NULL
  AND r.subordination >= $min_sub
MATCH (e:Event {namespace: $namespace})-[:INVOLVES|MENTIONS]->(anchor)
WHERE NOT EXISTS {
  MATCH (e)-[:INVOLVES|MENTIONS]->(other)
}
RETURN DISTINCT e.event_id AS event_id,
       max(r.subordination) AS subordination,
       other.name AS other,
       head(collect(type(r))) AS predicate
ORDER BY subordination DESC
LIMIT $limit
"""


def find_hierarchy(
    names: Iterable[str],
    namespace: str,
    *,
    direction: str,
    settings: Any,
    min_subordination: float = DEFAULT_MIN_SUBORDINATION,
    limit: int = 30,
    driver: Any | None = None,
) -> HierarchyResult:
    """按从属矢量走一层边，找「只涉及锚点、不涉及另一端」的事件。

    ## 为什么要 `NOT EXISTS { ... other }`

    如果一张卡**同时**涉及锚点和另一端，那它已经被普通 graph 通道
    找到了，层级查询没必要重复贡献（否则又是重复投票 —— spec 069 C 的教训）。

    层级查询要的是「**只有**锚点、但通过从属关系与另一端有关」的事件 ——
    那是别的通道找不到的。

    Args:
        names: query 里识别到的实体（锚点）。
        direction: `down`（找下级/成员/子项）或 `up`（找上级/父项）。
        min_subordination: 低于此值视为平级，不走。

    Returns:
        `HierarchyResult`。失败返回带 error 的空结果。
    """
    seeds = [str(n).strip() for n in (names or ()) if str(n or "").strip()]
    if not seeds:
        return HierarchyResult(direction=direction)
    if direction not in ("up", "down"):
        return HierarchyResult(direction=direction,
                               error=f"未知方向：{direction}")

    tpl = _CYPHER if direction == "down" else _CYPHER_REVERSE
    query = tpl % {"preds": "|".join(HIERARCHY_PREDICATES)}

    owns = False
    try:
        if driver is None:
            from neo4j import GraphDatabase

            driver = GraphDatabase.driver(
                str(settings.NEO4J_URI),
                auth=(str(settings.NEO4J_USER),
                      str(settings.NEO4J_PASSWORD)),
            )
            owns = True
        with driver.session() as session:
            rows = list(session.run(
                query, names=seeds, namespace=namespace,
                min_sub=float(min_subordination), limit=int(limit),
            ).data())
    except Exception as exc:  # noqa: BLE001 - 增强项
        logger.warning("层级查询失败（忽略）: %s", exc)
        return HierarchyResult(direction=direction,
                               error=f"{type(exc).__name__}: {exc}")
    finally:
        if owns:
            try:
                driver.close()  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                pass

    hits: list[HierarchyHit] = []
    for row in rows:
        eid = str(row.get("event_id") or "")
        if not eid:
            continue
        try:
            sub = float(row.get("subordination") or 0.0)
        except (TypeError, ValueError):
            continue
        hits.append(HierarchyHit(
            event_id=eid,
            subordination=sub,
            other=str(row.get("other") or ""),
            predicate=str(row.get("predicate") or ""),
        ))
    hits.sort(key=lambda h: (-h.subordination, h.event_id))
    return HierarchyResult(hits=hits, direction=direction)
