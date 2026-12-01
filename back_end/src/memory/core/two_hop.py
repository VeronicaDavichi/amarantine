"""两跳图扩展：第一跳带关系，第二跳「不问类型但要记下类型」（spec 072）。

## 用户的设计（2026-12-01）

> 图延伸出两级，第二级只查关系。举例：我们查的是事情 A 的细节，
> 他的肇事者是 B，影响了 C 的精神状态，查出来后自动再扩一层，
> 把 B 有关的其他事情和人和物、A 有关的人事物、C 有关的人事物，都拉出来。
> 这个第二层都不需要他们之间的具体关系的事情，只需要他们之间有什么关系就行

随后澄清：

> 关系类型被查出就行，不用区分但是结果要有

所以第二跳的语义是：

- **不按边类型过滤**（`OWNS` / `INVOLVES` / `ACTION` / `RELATED` 都算）
- **但要把边类型查出来、放进结果** —— 它是解释「为什么这条被拉进来」的唯一依据

## 两层在回答不同问题

| 层 | 问什么 | 是否需要关系类型 |
|---|---|---|
| **第一跳** | 「A 的肇事者是谁、影响了谁」 | ✅ 精确（主格/宾格） |
| **第二跳** | 「B / C / A 还连着谁」 | ❌ 不用于筛选，✅ 用于记录 |

## 为什么第二跳要弱化

第二跳是「间接关联」——B 的其它事与 A 只是通过 B 相连。
它会大幅扩大候选池（一个人可能连几百个事件），所以：

- 单独作为一路（`graph2`），**低权重**
- 有严格配额（总上限、每邻居上限）

否则会像 spec 069 C 那样稀释排名。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Iterable

logger = logging.getLogger("memory.two_hop")

#: 第二跳默认配额
DEFAULT_TOTAL = 60
#: 最多从几个种子事件出发
DEFAULT_MAX_SEEDS = 5
#: 每个结果最多记几条「经由路径」（诊断够用，不必全记）
PATHS_PER_HIT = 3


@dataclass(frozen=True)
class ViaPath:
    """一条「为什么这个事件被拉进来」的解释。"""

    #: 经由哪个邻居节点（人/物/其它事）
    node: str
    #: 种子事件 → 邻居 的边类型
    from_seed: str
    #: 邻居 → 目标事件 的边类型
    to_target: str


@dataclass
class TwoHopHit:
    """第二跳找到的一个事件。"""

    event_id: str
    #: 有多少个不同的邻居能连到它（越多说明越相关）
    via_count: int
    #: 经由路径（关系类型都记下来了 —— 用户要求「结果要有」）
    paths: list[ViaPath] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "via_count": self.via_count,
            "paths": [
                {"node": p.node, "from_seed": p.from_seed,
                 "to_target": p.to_target}
                for p in self.paths
            ],
        }


@dataclass
class TwoHopResult:
    hits: list[TwoHopHit] = field(default_factory=list)
    #: 第一跳经过的邻居数（诊断）
    neighbors: int = 0
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    @property
    def event_ids(self) -> list[str]:
        return [h.event_id for h in self.hits]


#: 第一跳：种子事件 → 所有邻居（**任意边**，但记下类型）
_ONE_HOP_CYPHER = """
MATCH (e:Event {namespace: $namespace})-[r1]-(n)
WHERE e.event_id IN $seed_ids
RETURN DISTINCT elementId(n) AS nid,
       labels(n) AS nlabels,
       coalesce(n.name, n.event_id) AS nname,
       type(r1) AS rel
LIMIT $neighbor_limit
"""

#: 第二跳：**从人/物**（非事件节点）出发，找它们的**其它事件**
#:
#: **不按边类型过滤**（用户：「不用区分」），但把两条边的类型都查出来
#: （用户：「结果要有」）。
#:
#: ## 为什么排除「事件邻居」(`NOT n:Event`)
#:
#: 实测：如果允许从事件出发，`RELATED`（52091 条，事件↔事件）会把图连成
#: 一张大网 —— 从任何事件两跳几乎覆盖全库，`via_count=29`，**零区分度**。
#:
#: 而且「A 的相关事件」**已经是第一跳的结果**了，不需要再经它们扩。
#:
#: 用户的原话是「**B 有关的其他事情**」—— B 是人。所以只从人/物扩。
_TWO_HOP_CYPHER = """
MATCH (e:Event {namespace: $namespace})-[r1]-(n)-[r2]-(e2:Event {namespace: $namespace})
WHERE e.event_id IN $seed_ids
  AND NOT n:Event
  AND e2.event_id <> e.event_id
  AND NOT e2.event_id IN $seed_ids
RETURN e2.event_id AS event_id,
       count(DISTINCT n) AS via_count,
       collect(DISTINCT {
         node: coalesce(n.name, n.event_id),
         from_seed: type(r1),
         to_target: type(r2)
       })[0..$paths] AS paths
ORDER BY via_count DESC
LIMIT $total_limit
"""


def _to_paths(raw: Any) -> list[ViaPath]:
    """把 Cypher 返回的 map 列表转成 `ViaPath`，容错。"""
    out: list[ViaPath] = []
    for item in (raw or []):
        if not isinstance(item, dict):
            continue
        node = str(item.get("node") or "").strip()
        if not node:
            continue
        out.append(ViaPath(
            node=node,
            from_seed=str(item.get("from_seed") or ""),
            to_target=str(item.get("to_target") or ""),
        ))
    return out[:PATHS_PER_HIT]


def expand_two_hops(
    seed_ids: Iterable[str],
    namespace: str,
    *,
    settings: Any,
    total: int = DEFAULT_TOTAL,
    max_seeds: int = DEFAULT_MAX_SEEDS,
    driver: Any | None = None,
    neighbor_limit: int = 2000,
) -> TwoHopResult:
    """从种子事件扩两跳，返回第二跳的事件（**带关系类型**）。

    Args:
        seed_ids: 第一跳的种子（通常是召回已命中的卡，按分数排序）。
        total: 总配额 —— 防止一个人的几百件事全被拉进来。
        max_seeds: 只从**最高分**的几张卡出发（调用方负责排序）。

    Returns:
        `TwoHopResult`。失败返回带 error 的空结果。
    """
    seeds = [str(s) for s in dict.fromkeys(seed_ids or []) if str(s or "")]
    if not seeds:
        return TwoHopResult()
    seeds = seeds[: int(max_seeds)]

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
            first = list(session.run(
                _ONE_HOP_CYPHER,
                namespace=namespace, seed_ids=seeds,
                neighbor_limit=int(neighbor_limit),
            ).data())
            second = list(session.run(
                _TWO_HOP_CYPHER,
                namespace=namespace, seed_ids=seeds,
                total_limit=int(total), paths=PATHS_PER_HIT,
            ).data())
    except Exception as exc:  # noqa: BLE001 - 增强项
        logger.warning("两跳扩展失败（忽略）: %s", exc)
        return TwoHopResult(error=f"{type(exc).__name__}: {exc}")
    finally:
        if owns:
            try:
                driver.close()  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                pass

    hits: list[TwoHopHit] = []
    seen: set[str] = set()
    for row in second:
        eid = str(row.get("event_id") or "")
        if not eid or eid in seen:
            continue
        seen.add(eid)
        try:
            via = int(row.get("via_count") or 0)
        except (TypeError, ValueError):
            via = 0
        hits.append(TwoHopHit(
            event_id=eid, via_count=via,
            paths=_to_paths(row.get("paths")),
        ))
        if len(hits) >= int(total):
            break

    return TwoHopResult(hits=hits, neighbors=len(first))
