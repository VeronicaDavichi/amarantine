"""attention 的别名感知：同一实体的多个称呼要能对上（spec 077）。

## 用户的纠正

> 一个完全独立运行的 bot1 和另一个完全独立运行的 bot2 就是两个实体

我上一轮说「它们是 bot 自己，所以不在卡片实体里」—— 两处都错了：

1. **概念**：独立运行的 bot 各自就是一个实体，该像人一样进实体表、参与关系
2. **事实**：`🐟` 在 28 张卡的 `entity_names` 里（就是那个 bot 的显示名）

## 真正的问题：名字对不上

```
attention 表：  '鱼鱼子' 0.9    '鱼鱼子sleepy' 0.9
卡片实体里：    '🐟' 28 张      '鱼鱼子' 0 张
```

`subjects_with_attention` 按**精确名字**查 attention，
`🐟` 查不到 0.9 → 不建延伸节点。这不是「bot 不是实体」，
是**同一实体的多个称呼没有建立等价关系**。

## 解法

1. 别名来源两条：
   - 图里的 `ALIAS_OF` 边（项目既有机制）
   - 显式声明的等价组（用户口头说明的，如「🐟 就是鱼鱼子」）
2. 查 attention 时**沿别名组取 max** —— 组里任一名字有关注度，整组都有关注度
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Iterable

logger = logging.getLogger("memory.attention_alias")

#: 用 `ALIAS_OF` 两侧名字取等价组（无向）。
#:
#: 项目里 `ALIAS_OF` 是 `(Person)-[:ALIAS_OF]->(Alias)`，方向不重要 ——
#: 我们要的是「这两个名字指同一个东西」，所以两侧都收。
_ALIAS_PAIRS_CYPHER = """
MATCH (a)-[:ALIAS_OF]-(b)
WHERE a.namespace = $namespace AND b.namespace = $namespace
  AND coalesce(a.name, '') <> '' AND coalesce(b.name, '') <> ''
RETURN a.name AS left, b.name AS right
"""


@dataclass
class AliasGroup:
    """一个等价名字组。"""

    #: 组内全部名字（含传入的那个）
    names: list[str] = field(default_factory=list)

    def __contains__(self, name: str) -> bool:
        return name in self.names


def _union_find(pairs: Iterable[tuple[str, str]]) -> dict[str, str]:
    """并查集：把别名对合并成等价组。"""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in pairs:
        if not a or not b:
            continue
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra
    return {x: find(x) for x in parent}


def build_groups(
    namespace: str,
    *,
    settings: Any,
    driver: Any | None = None,
    extra_pairs: Iterable[tuple[str, str]] = (),
) -> dict[str, list[str]]:
    """构建「名字 → 同组全部名字」的映射。

    Args:
        namespace: 域。
        settings: 配置（取 Neo4j 连接）。
        extra_pairs: 额外的等价对（用户口头声明的，如
            `("🐟", "鱼鱼子")`）。**和图上别名合并**，不覆盖。

    Returns:
        `{名字: [同组名字...]}`。不在任何组里的名字不出现在结果中，
        查询方自行回退成 `[名字]`。
    """
    pairs: list[tuple[str, str]] = [
        (str(a).strip(), str(b).strip())
        for a, b in (extra_pairs or ())
        if str(a).strip() and str(b).strip()
    ]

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
            for row in session.run(_ALIAS_PAIRS_CYPHER,
                                  namespace=namespace):
                pairs.append((str(row["left"]), str(row["right"])))
    except Exception as exc:  # noqa: BLE001 - 别名是增强项
        logger.debug("读别名对失败（只用显式对）: %s", exc)
    finally:
        if owns:
            try:
                driver.close()  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                pass

    if not pairs:
        return {}

    roots = _union_find(pairs)
    groups: dict[str, list[str]] = {}
    for name, root in roots.items():
        groups.setdefault(root, []).append(name)
    out: dict[str, list[str]] = {}
    for members in groups.values():
        if len(members) < 2:
            continue
        for m in members:
            out[m] = list(members)
    return out
