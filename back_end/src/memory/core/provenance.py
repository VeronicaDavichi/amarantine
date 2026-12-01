"""溯源类检索：优先走图，回答「谁参与 / 谁受影响 / 谁主导」。

## 用户的方案（2026-12-01）

> 在常规检索的时候图候选降权，但是在溯源类检索的时候图优先，
> 例如「A这件事有哪些参与者？」「谁受伤了？」这样的问题，就优先走图

## 为什么这类问题图更靠谱

常规检索问「和这句话像的还有哪些」，答案是**内容相似** ——
vector/bm25/raw_text 比图强得多（实测图独有候选 0% 准确率）。

但溯源类问的是**结构**：

```
「这件事有哪些参与者」 → 答案在 Event -[:INVOLVES]-> Person 里
「谁受伤了」          → 答案在 Event -[:INVOLVES {sub}]-> Person（宾格）里
「谁主责」            → 答案在 Person -[:INVOLVES {sub}]-> Event（主格）里
```

**这些信息与「问题措辞像不像」无关** —— 问「谁受伤了」时，
答案卡里可能一个「受伤」两个字都没有（只有「他膝盖磕破了」）。

## 三类意图

| 类型 | 触发词 | 走哪个方向 |
|---|---|---|
| 参与者 | 参与者/参与/有哪些人/谁在场/都有谁/涉及谁 | 事件→人（两端都要） |
| 受影响 | 谁受伤/谁受影响/影响到谁/害了谁 | 事件→人（宾格） |
| 主导者 | 谁做的/谁干的/谁主责/谁负责/谁主导 | 人→事件（主格） |
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Iterable

logger = logging.getLogger("memory.provenance")

#: 「这件事有哪些参与者」—— 两端都要（谁主导 + 谁受影响）
_PARTICIPANT_WORDS = (
    "参与者", "参与", "谁参加", "有哪些人", "谁在场", "都有谁",
    "涉及谁", "关系到谁", "哪些人", "谁在",
)

#: 「谁受伤了」—— 只看宾格（事件作用于人）
_IMPACT_WORDS = (
    "谁受伤", "谁受影响", "影响到谁", "害了谁", "伤到谁",
    "谁倒霉", "谁被", "谁吃亏", "影响最大",
)

#: 「谁干的」—— 只看主格（人主导事件）
_AGENT_WORDS = (
    "谁做的", "谁干的", "谁主责", "谁负责", "谁主导",
    "谁发起", "是谁做",
)

#: 溯源类边：主宾格都落在 `INVOLVES` 上（spec 071）
PROVENANCE_EDGE = "INVOLVES"

#: 低于此从属值不算「主导/受影响」，视为弱关联
DEFAULT_MIN_SUBORDINATION = 0.3


@dataclass(frozen=True)
class ProvenanceIntent:
    """识别出的溯源意图。"""

    #: `participant` / `impact` / `agent`
    kind: str
    #: 命中的触发词（诊断用）
    trigger: str


@dataclass
class ProvenanceHit:
    """一条溯源结果。"""

    event_id: str
    subordination: float
    other: str
    #: `subject`（人主导）或 `patient`（事影响人）
    role: str


@dataclass
class ProvenanceResult:
    hits: list[ProvenanceHit] = field(default_factory=list)
    intent: str = ""
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    @property
    def event_ids(self) -> list[str]:
        return [h.event_id for h in self.hits]


def detect_provenance(query: str, known_names: Iterable[str] | None = None
                      ) -> ProvenanceIntent | None:
    """识别溯源意图；不是这类 query 返回 `None`。

    Args:
        query: 用户 query。
        known_names: 已识别的实体名。传了就先把它们从 query 里挖掉 ——
            否则「参与者甲」这种名字里的触发词会误判（spec 071 踩过）。

    Returns:
        `ProvenanceIntent` 或 `None`。
    """
    q = str(query or "")
    if not q:
        return None
    for name in (known_names or ()):
        n = str(name or "").strip()
        if n and n in q:
            q = q.replace(n, " ")

    # 顺序：最具体的先判
    for w in _IMPACT_WORDS:
        if w in q:
            return ProvenanceIntent(kind="impact", trigger=w)
    for w in _AGENT_WORDS:
        if w in q:
            return ProvenanceIntent(kind="agent", trigger=w)
    for w in _PARTICIPANT_WORDS:
        if w in q:
            return ProvenanceIntent(kind="participant", trigger=w)
    return None


#: 主格：人主导事件（`Person -[INVOLVES]-> Event`）
_SUBJECT_CYPHER = """
MATCH (p:Person {namespace: $namespace})-[r:INVOLVES]->(e:Event {namespace: $namespace})
WHERE p.name IN $names AND r.subordination >= $min_sub
RETURN e.event_id AS event_id, r.subordination AS subordination,
       p.name AS other, 'subject' AS role
ORDER BY subordination DESC
LIMIT $limit
"""

#: 宾格：事件作用于人（`Event -[INVOLVES]-> Person`）
_PATIENT_CYPHER = """
MATCH (e:Event {namespace: $namespace})-[r:INVOLVES]->(p:Person {namespace: $namespace})
WHERE p.name IN $names AND r.subordination >= $min_sub
RETURN e.event_id AS event_id, r.subordination AS subordination,
       p.name AS other, 'patient' AS role
ORDER BY subordination DESC
LIMIT $limit
"""


def find_provenance(
    names: Iterable[str],
    namespace: str,
    *,
    kind: str,
    settings: Any,
    min_subordination: float = DEFAULT_MIN_SUBORDINATION,
    limit: int = 50,
    driver: Any | None = None,
) -> ProvenanceResult:
    """按溯源意图查主宾格边。

    Args:
        names: query 里识别到的实体（锚点）。
        kind: `participant`（两端都要）/ `impact`（只看宾格）/
            `agent`（只看主格）。
        min_subordination: 低于此值视为弱关联，不返回。

    Returns:
        `ProvenanceResult`。失败返回带 error 的空结果。
    """
    seeds = [str(n).strip() for n in (names or ()) if str(n or "").strip()]
    if not seeds:
        return ProvenanceResult(intent=kind)
    if kind not in ("participant", "impact", "agent"):
        return ProvenanceResult(intent=kind, error=f"未知类型：{kind}")

    # participant 两端都要；impact 只看宾格；agent 只看主格
    want_subject = kind in ("participant", "agent")
    want_patient = kind in ("participant", "impact")

    rows: list[dict[str, Any]] = []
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
            params = {
                "namespace": namespace,
                "names": seeds,
                "min_sub": float(min_subordination),
                "limit": int(limit),
            }
            if want_subject:
                rows.extend(session.run(_SUBJECT_CYPHER, **params).data())
            if want_patient:
                rows.extend(session.run(_PATIENT_CYPHER, **params).data())
    except Exception as exc:  # noqa: BLE001 - 增强项
        logger.warning("溯源查询失败（忽略）: %s", exc)
        return ProvenanceResult(intent=kind,
                                error=f"{type(exc).__name__}: {exc}")
    finally:
        if owns:
            try:
                driver.close()  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                pass

    # 按 event 去重，取最高从属值
    best: dict[str, ProvenanceHit] = {}
    for row in rows:
        eid = str(row.get("event_id") or "")
        if not eid:
            continue
        try:
            sub = float(row.get("subordination") or 0.0)
        except (TypeError, ValueError):
            continue
        cur = best.get(eid)
        if cur is None or sub > cur.subordination:
            best[eid] = ProvenanceHit(
                event_id=eid,
                subordination=sub,
                other=str(row.get("other") or ""),
                role=str(row.get("role") or ""),
            )
    hits = sorted(best.values(), key=lambda h: (-h.subordination, h.event_id))
    return ProvenanceResult(hits=hits[:limit], intent=kind)
