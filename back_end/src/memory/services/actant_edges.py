"""主格/宾格边写入（spec 071 补）。

## 用户定义

> 事人关系下允许双方向数值不一样，即 A人主责做了B事小害了自己，
> `A -0.8-> B` 且 `B -0.2-> A`

## 落到图上的形状

同一个边类型 `INVOLVES`，两个方向：

```
(p:Person)-[:INVOLVES {subordination: 0.8}]->(e:Event)   主格：人主导这件事
(e:Event)-[:INVOLVES {subordination: 0.2}]->(p:Person)   宾格：这件事作用于人
```

**为什么复用 `INVOLVES` 而不新造类型**：
Neo4j 的边本身有方向，两个方向是两条边。复用类型后，
现有查询 `(e)-[:INVOLVES]->(p)` 仍然只匹配宾格方向（方向对了），
不会被主格边污染。

## 值和来源

| 端 | 值 | 来源 |
|---|---|---|
| 主格（Person→Event） | `0.8` 起 | `Action.subject` 匹配到的人 |
| 宾格（Event→Person） | `0.2` 起 | `Action.patient` 匹配到的人 |

**为什么主格 0.8 / 宾格 0.2**：用户例子就是这个量级（主责 vs 「小害了自己」）。
这只是**起始值**，真正该由 LLM 判（`label_subordination_batch` 已存在，
但它现在只处理「关系」，扩展到「事件-人」是后续）。

没有 `subject` / `patient` 的旧数据 → **不建这些边**，行为与加字段前一致。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("memory.actant_edges")

#: 边类型（复用 INVOLVES）
EDGE_TYPE = "INVOLVES"

#: 主格的**总权重**：这条事件里「主导」这件事的份额总和。
#:
#: **按参与人数均分**，不是每人都有这个值 ——
#: 3 个人共同主导时各得 `0.8/3`，加起来还是 0.8。
#: 用户要求：「没有谁更主导就是这条线上大家均分，不要写固定值」。
DEFAULT_SUBJECT_SUBORDINATION = 0.8
#: 宾格的**总权重**：这件事对外部人/物的影响份额总和。
#:
#: 用户例子 `B -0.2-> A`（「小害了自己」）就是单人 0.2。
DEFAULT_PATIENT_SUBORDINATION = 0.2


def share_evenly(total: float, n: int) -> float:
    """把总权重均分给 n 个参与者。

    Args:
        total: 总权重（单人时就是这个人拿到的值）。
        n: 参与人数。

    Returns:
        每人份额。`n<=0` 返回 0。

    Examples:
        >>> share_evenly(0.8, 1)
        0.8
        >>> round(share_evenly(0.8, 2), 3)
        0.4
    """
    if n <= 0:
        return 0.0
    return max(0.0, min(1.0, float(total))) / int(n)


def actant_links(
    actions: list[Any],
    *,
    subject_sub: float = DEFAULT_SUBJECT_SUBORDINATION,
    patient_sub: float = DEFAULT_PATIENT_SUBORDINATION,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """从 actions 推出主格/宾格两组边。

    Args:
        actions: `EventCard.actions`（含 `subject` / `patient` / `primary`）。
        subject_sub / patient_sub: 起始从属值。

    Returns:
        `(主格列表, 宾格列表)`，每项 `{"name": ..., "subordination": ...}`。
        **只取 primary 动作** —— 嵌套动作（primary=False）的主宾是子句的，
        挂到这张卡上会张冠李戴。

    Raises:
        SubordinationError: 值不合法（调用方应捕获并跳过整条边）。
    """
    from memory.core.subordination import validate_value

    subjects: list[dict[str, Any]] = []
    patients: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    # 先收集名字，最后按**各自人数**均分总权重
    subject_names: list[str] = []
    patient_names: list[str] = []

    for a in actions or ():
        if not bool(getattr(a, "primary", True)):
            continue
        sub = str(getattr(a, "subject", "") or "").strip()
        pat = str(getattr(a, "patient", "") or "").strip()
        # **不要在这里做 `sub != pat` 的互斥**：`甲反思甲` 这种自己对自己的
        # 动作，既是他主责（主格），也是他受影响（宾格）—— 两边都该有边，
        # 只是方向不同（`甲 -0.8-> Event` 与 `Event -0.2-> 甲`）。
        # 去重靠 `seen`，靠的是「同一方向的同一个人只建一条」。
        if sub and ("subject", sub) not in seen:
            seen.add(("subject", sub))
            subject_names.append(sub)
        if pat and ("patient", pat) not in seen:
            seen.add(("patient", pat))
            patient_names.append(pat)

    # **按人数均分总权重** —— 不是每人写同一个固定值。
    # 3 个人共同主导 → 各 0.8/3，加起来仍是 0.8。
    sub_each = validate_value(share_evenly(subject_sub, len(subject_names)))
    pat_each = validate_value(share_evenly(patient_sub, len(patient_names)))
    subjects = [{"name": n, "subordination": sub_each}
                for n in subject_names]
    patients = [{"name": n, "subordination": pat_each}
                for n in patient_names]
    return subjects, patients


#: 主格边：`(p:Person)-[:INVOLVES {subordination}]->(e:Event)`
#:
#: `MERGE` 两端（不 CREATE）：重复写同一对不产生第二条边。
#: 边属性用 `SET` 取较大值 —— 与 `subordination` 的 `merge_value` 口径一致
#: （从属是客观层级，不是证据累加）。
MERGE_SUBJECT_CYPHER = """
MATCH (e:Event {namespace: $namespace, event_id: $event_id})
UNWIND $items AS item
MERGE (p {namespace: $namespace, key: item.key})
ON CREATE SET p.name = item.name, p.first_seen = $created_at
SET p:Person
MERGE (p)-[r:INVOLVES]->(e)
ON CREATE SET r.created_at = $created_at, r.subordination = item.subordination
ON MATCH SET r.subordination = CASE
    WHEN r.subordination IS NULL THEN item.subordination
    WHEN item.subordination > r.subordination THEN item.subordination
    ELSE r.subordination END
RETURN count(*)
"""

#: 宾格边：`(e:Event)-[:INVOLVES {subordination}]->(p:Person)`
#:
#: **已存在的中性边**（没有 subordination 的老边）走 `ON MATCH` 补上值 ——
#: 那也是「这件事作用于这个人」，只是当初没记强度。
MERGE_PATIENT_CYPHER = """
MATCH (e:Event {namespace: $namespace, event_id: $event_id})
UNWIND $items AS item
MERGE (p {namespace: $namespace, key: item.key})
ON CREATE SET p.name = item.name, p.first_seen = $created_at
SET p:Person
MERGE (e)-[r:INVOLVES]->(p)
ON CREATE SET r.created_at = $created_at, r.subordination = item.subordination
ON MATCH SET r.subordination = CASE
    WHEN r.subordination IS NULL THEN item.subordination
    WHEN item.subordination > r.subordination THEN item.subordination
    ELSE r.subordination END
RETURN count(*)
"""


def write_actant_edges(
    session: Any,
    *,
    namespace: str,
    event_id: str,
    actions: list[Any],
    created_at: str,
    key_of: Any,
) -> tuple[int, int]:
    """写主格/宾格边，返回 `(主格条数, 宾格条数)`。

    Args:
        session: Neo4j session。
        key_of: `name -> key` 的规范化函数（与 `write_event_node` 共用，
            保证同一个人在图上只有一个节点）。

    Returns:
        `(n_subject, n_patient)`。**单侧失败不影响另一侧**（图是增强项）。
    """
    try:
        subjects, patients = actant_links(actions)
    except Exception as exc:  # noqa: BLE001 - 值不合法就整批跳过
        logger.warning("主宾边：推导失败（跳过 event=%s）: %s", event_id, exc)
        return 0, 0

    params = {
        "namespace": namespace,
        "event_id": event_id,
        "created_at": created_at,
    }
    n_sub = n_pat = 0

    if subjects:
        items = [{**x, "key": key_of(x["name"])} for x in subjects]
        try:
            session.run(MERGE_SUBJECT_CYPHER, **params,
                        items=items).consume()
            n_sub = len(items)
        except Exception as exc:  # noqa: BLE001
            logger.warning("主格边写入失败 event=%s: %s", event_id, exc)

    if patients:
        items = [{**x, "key": key_of(x["name"])} for x in patients]
        try:
            session.run(MERGE_PATIENT_CYPHER, **params,
                        items=items).consume()
            n_pat = len(items)
        except Exception as exc:  # noqa: BLE001
            logger.warning("宾格边写入失败 event=%s: %s", event_id, exc)

    return n_sub, n_pat

def write_known_subjects(
    session: Any,
    *,
    namespace: str,
    event_id: str,
    names: list[str],
    created_at: str,
    key_of: Any,
) -> int:
    """把**已确认的主体**建为主格边（不依赖 actions）。

    用于重建图：原文前缀里的说话人是结构性事实（「这句话是谁说的」），
    比从句子结构推 subject 更可靠。但它只有「是谁」，没有「做了什么」，
    所以只能建主格边，不能建 ACTION 边。

    Returns:
        写入条数。失败返回 0（增强项）。
    """
    picked = [str(n).strip() for n in (names or ()) if str(n or "").strip()]
    if not picked:
        return 0
    # **按人数均分** —— 与 `actant_links` 同一口径。
    # 重建时一张卡常有多个说话人（群里多人对话），
    # 每人都是主导的话，各得 0.8/N。
    unique = list(dict.fromkeys(picked))
    each = share_evenly(DEFAULT_SUBJECT_SUBORDINATION, len(unique))
    items = [
        {"name": n, "key": key_of(n), "subordination": each}
        for n in unique
    ]
    try:
        session.run(
            MERGE_SUBJECT_CYPHER,
            namespace=namespace,
            event_id=event_id,
            created_at=created_at,
            items=items,
        ).consume()
        return len(items)
    except Exception as exc:  # noqa: BLE001 - 增强项
        logger.warning("已知主体写入失败 event=%s: %s", event_id, exc)
        return 0

