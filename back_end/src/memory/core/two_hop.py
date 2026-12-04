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

## 扩散范围的硬规则（spec 081）

用户：

> 二跳的逻辑应该不对锚点的一级查询结果以外的数据做二跳，
> 举例 a e 是锚点，a-b-c-d-e，二跳只对 a b d e 做，c 就不用做二跳了

即**只从「锚点 + 它们的一级邻居」扩散，中段节点不扩**。

现在的 Cypher 天然满足（种子是一级结果，二跳结果不会再当种子），
但这是巧合般成立。所以：

- 提供 `exclude_ids`，多跳时把已扩过的结果传进来
- 单测钉住「被 exclude 的 id 不会出现在种子里」
- 单测钉住「二跳结果的 id 不会在同一调用里被当成种子」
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
  AND NOT coalesce(n.name, '') IN $generic
RETURN DISTINCT elementId(n) AS nid,
       labels(n) AS nlabels,
       coalesce(n.name, n.verb, n.key, elementId(n)) AS nname,
       type(r1) AS rel
LIMIT $neighbor_limit
"""

#: 第二跳：经**任意中间节点**找其它事件
#:
#: ## 不区分节点类型（用户指示）
#:
#: > 二跳不区分是什么实体类型
#:
#: Person / Entity / Action / Time / Event 都算「连着」—— 与用户最早的
#: 要求一致：「这个第二层都不需要他们之间的具体关系的事情，
#: 只需要他们之间有什么关系就行」。
#:
#: 也**不按边类型过滤**（「不用区分」），但把两条边的类型都查出来
#: （「结果要有」）。
#:
#: ## 曾经排除过事件节点，现在不需要了
#:
#: spec 072 时加过 `NOT n:Event`，因为那时 `RELATED` 有 52091 条假边
#: （「共享任意实体」的产物），事件↔事件连成一张大网，`via_count` 到 29，
#: 覆盖全库零区分度。
#:
#: spec 073 把 `RELATED` 改成**子项包含**判定后只剩 17 条真边 ——
#: 那个理由消失了，所以放开类型限制。
_TWO_HOP_CYPHER = """
MATCH (e:Event {namespace: $namespace})-[r1]-(n)-[r2]-(e2:Event {namespace: $namespace})
WHERE e.event_id IN $seed_ids
  AND NOT coalesce(n.name, '') IN $generic
  AND e2.event_id <> e.event_id
  AND NOT e2.event_id IN $seed_ids
RETURN e2.event_id AS event_id,
       count(DISTINCT n) AS via_count,
       collect(DISTINCT {
         node: coalesce(n.name, n.verb, n.key, elementId(n)),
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
    #: 不该当种子的事件 id（spec 081）。
    #:
    #: 用户规则：「二跳只对**锚点 + 锚点的一级查询结果**做，
    #: 中段节点不做二跳」。现在单次调用结构上已经满足（结果不会再当种子），
    #: 但这是**巧合般成立** —— 将来做多跳时，把已扩过的结果传进来，
    #: 才能保证不从中段扩散。传了就一定被剔除。
    exclude_ids: Iterable[str] | None = None,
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
    # **不许从中段扩散**（spec 081，用户规则）：
    # 只从「锚点 + 锚点的一级结果」出发；二跳结果永远不进种子。
    banned = {str(x) for x in (exclude_ids or []) if str(x or "")}
    if banned:
        before = len(seeds)
        seeds = [x for x in seeds if x not in banned]
        if len(seeds) != before:
            logger.debug("两跳种子剔除 %d 个中段节点", before - len(seeds))
    if not seeds:
        return TwoHopResult()
    seeds = seeds[: int(max_seeds)]

    # 泛词不作为中间节点。
    #
    # **与「不区分实体类型」是两件事**：
    # - 类型（Person / Entity / Action / Time / Event）→ 一视同仁，不过滤
    # - 泛词（图片 / 群友 / 代词）→ 按**名字**排除
    #
    # 实测放开类型限制后，`图片` 成了高频中间节点（via=3~4）——
    # 它一个词就能把任意两张「发过图」的卡连起来，正是用户要排除的。
    from memory.core.generic_terms import generic_terms

    gen = sorted(generic_terms(settings))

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
                neighbor_limit=int(neighbor_limit), generic=gen,
            ).data())
            second = list(session.run(
                _TWO_HOP_CYPHER,
                namespace=namespace, seed_ids=seeds,
                total_limit=int(total), paths=PATHS_PER_HIT, generic=gen,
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
