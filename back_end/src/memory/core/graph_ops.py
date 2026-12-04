"""图操作：候选合并的公共工具。

## 这里曾经有什么

预定义语义谓词（`OWNS` / `MAINTAINS` / `DEPENDS_ON` / `COLLABORATES_WITH`）
的交集查询、并集扩展、分数传播都在这儿。

**已删除**（用户决策）：活动域里这些边是 0 条，四个消费方全部空转 ——
`find_intersections` / `union_expand` / `propagate_score` /
`SEMANTIC_PREDICATES` 及它们的三条 Cypher 常量都已移除。

替代方案是**用事做桥接**：`(A)-[INVOLVES]->(Event)-[INVOLVES]->(B)`，
不预计算实体间关系，查询时按共同参与的事件推导。

## 只剩什么

`merge_by_max`：把扩展出来的候选合并回主结果，**只补不加分**。
spec 072 的两跳扩展还在用它 —— 那个是事件桥接，保留。
"""

from __future__ import annotations

from typing import Any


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
