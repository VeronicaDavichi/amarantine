"""延伸节点的图写入 + LLM 调用（spec 076）。

## 落库形状

```cypher
(Person {name:'a'})-[:EXTENDS {relation:'母亲', created_at}]->(Satellite {...})
```

`Satellite` 节点：
- `namespace` / `key`（唯一）
- `name` / `state` / `relation`
- **不带 `RELATED`，也不参与两跳中间节点** —— 它是主体的属性，不是关系网成员

## 为什么单独一个标签而不是复用 Entity

复用 `Entity` 会让它进入 `MENTIONS` / `RELATED` 的语义，
被两跳扩展当成「共同实体」拖进无关事件。用独立标签 `Satellite`
就天然被所有「按节点类型」的查询排除（除非显式要看）。
"""

from __future__ import annotations

import logging
from typing import Any

from memory.core.satellite import (
    normalize_predicate as _normalize,
    DEFAULT_MAX_PER_EVENT,
    _SATELLITE_SYSTEM,
    SatelliteFact,
    build_prompt,
    parse_facts,
)

logger = logging.getLogger("memory.satellite")

#: `(Person)-[:EXTENDS {relation}]->(Satellite)`
#:
#: **MERGE 两端**：同一个人同一种关系只建一条边（重复写不膨胀）。
#: `state` 用 `SET` 覆盖 —— 状态会变（「在读高中」→「在读大学」），
#: 以最新一次观察为准。
MERGE_SATELLITE_CYPHER = """
MATCH (p {namespace: $namespace, name: $subject})
UNWIND $items AS item
MERGE (s:Satellite {namespace: $namespace, key: item.key})
ON CREATE SET s.name = item.name, s.first_seen = $created_at
SET s.state = item.state, s.relation = item.relation,
    s.last_seen = $created_at
MERGE (p)-[r:EXTENDS]->(s)
ON CREATE SET r.created_at = $created_at
SET r.relation = item.relation,
    r.predicate = item.predicate,
    r.reliability = item.reliability
RETURN count(*)
"""


def satellite_key(fact: SatelliteFact) -> str:
    """延伸节点的唯一键：主体 + 关系 + 名字。

    **主体必须进 key** —— 「a 的母亲」和「b 的母亲」是两个不同的人。
    """
    return f"{fact.subject}\x1f{fact.key_part()}"


def extract_with_llm(
    *,
    text: str,
    subject: str,
    settings: Any,
    client: Any | None = None,
) -> list[SatelliteFact]:
    """调一次 LLM 挖「关于主体的长期事实」。

    失败返回 `[]` —— 延伸节点是增强项，**绝不能阻断写卡**。

    复用项目已有的 `llm_labeler.chat()`（同一套配置/超时/错误类型），
    只换 system prompt：它问的是「长期事实」，不是「打标」。
    """
    from memory.services.llm_labeler import LLMError, chat

    try:
        raw = chat(
            [{"role": "user", "content": build_prompt(subject, text)}],
            settings,
            system=_SATELLITE_SYSTEM,
            max_tokens=int(getattr(settings, "SATELLITE_MAX_TOKENS", 800)),
            temperature=float(getattr(settings, "LABEL_LLM_TEMP", 0.0)),
            client=client,
            timeout_s=float(getattr(settings, "LLM_TIMEOUT_S", 60.0)),
        )
    except LLMError as exc:
        logger.debug("延伸节点 LLM 失败（忽略）: %s", exc)
        return []
    except Exception as exc:  # noqa: BLE001 - 增强项
        logger.debug("延伸节点 LLM 异常（忽略）: %s", exc)
        return []

    return parse_facts(
        raw, subject=subject,
        max_facts=int(getattr(settings, "SATELLITE_MAX_PER_EVENT",
                              DEFAULT_MAX_PER_EVENT)),
    )


def write_satellite_edges(
    session: Any,
    *,
    namespace: str,
    facts: list[SatelliteFact],
    created_at: str,
) -> int:
    """把延伸事实写进图，返回写入条数。失败返回 0（增强项）。"""
    items = [
        {
            "key": satellite_key(f),
            "name": f.name,
            "state": f.state,
            "relation": f.relation,
            # 归一谓词（有限集）：查询用它，`relation` 保留原文可审计
            "predicate": f.predicate or _normalize(f.relation),
            # 可靠性是**边的属性**（用户要求）—— 留痕，便于事后审计
            # 「这条边当初凭多少把握建出来的」。
            "reliability": float(f.reliability),
        }
        for f in facts
    ]
    if not items:
        return 0

    # 按主体分组（一条事件可能有多个高 attention 主体）
    by_subject: dict[str, list[dict[str, Any]]] = {}
    for f, item in zip(facts, items):
        by_subject.setdefault(f.subject, []).append(item)

    done = 0
    for subject, group in by_subject.items():
        try:
            session.run(
                MERGE_SATELLITE_CYPHER,
                namespace=namespace,
                subject=subject,
                items=group,
                created_at=created_at,
            ).consume()
            done += len(group)
        except Exception as exc:  # noqa: BLE001 - 增强项
            logger.warning("延伸节点写入失败 subject=%s: %s", subject, exc)
    return done
