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

| 类型 | 触发词 | 走哪个方向 | 是否只查图 |
|---|---|---|---|
| **活动** | 在忙什么/最近在忙/在做什么/近况 | 人→事件（按时间倒序） | **是** |
| 参与者 | 参与者/参与/有哪些人/谁在场/都有谁/涉及谁 | 事件→人（两端都要） | 否 |
| 受影响 | 谁受伤/谁受影响/影响到谁/害了谁 | 事件→人（宾格） | 否 |
| 主导者 | 谁做的/谁干的/谁主责/谁负责/谁主导 | 人→事件（主格） | 否 |

**「活动」类只查图**（用户明确要求）—— 它要的是「这个人参与过什么」，
内容相似度在这里是纯噪声。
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

#: 「某人最近在忙什么」—— **纯图查询**（用户：这类理论上只该查图）。
#:
#: 答案就是「这个人参与的事件，按时间倒序」。内容通道在这里是纯噪声：
#: 实测「便携式最近在忙什么东西」的 top1 是「询问小鲸鱼能做什么」——
#: vector/bm25 被「东西」「忙」带偏，而正确答案在图里是精确的。
_ACTIVITY_WORDS = (
    "在忙什么", "忙什么", "最近在忙", "在做什么", "做什么呢",
    "最近做什么", "最近干", "在干嘛", "干嘛呢", "近况",
    "最近怎么样", "最近有啥", "最近有什么", "最近都在",
)

#: 溯源类边：主宾格都落在 `INVOLVES` 上（spec 071）
PROVENANCE_EDGE = "INVOLVES"

#: 低于此从属值不算「主导/受影响」，视为弱关联
DEFAULT_MIN_SUBORDINATION = 0.3

#: **只查图的意图**（spec 074）。
#:
#: 用户：「按照我们对这个问题的记忆检索，理论上应该只查图」。
#:
#: `activity`（某人最近在忙什么）要的是「这个人参与过的事件，按时间倒序」——
#: 纯结构，内容通道只会带入噪声（实测「便携式最近在忙什么东西」的 top1
#: 是「询问小鲸鱼能做什么」，被「东西」「忙」带偏）。
GRAPH_ONLY_INTENTS: frozenset[str] = frozenset({"activity"})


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

    # 顺序：最具体的先判。
    #
    # activity 放**最前**：它同时含「忙什么」这类宽词，
    # 若排在 agent 之后，「谁在忙什么」会被误判成 agent。
    for w in _ACTIVITY_WORDS:
        if w in q:
            return ProvenanceIntent(kind="activity", trigger=w)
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


def _find_activity(
    seeds: list[str],
    namespace: str,
    *,
    settings: Any,
    limit: int,
    driver: Any | None = None,
) -> "ProvenanceResult":
    """「某人最近在忙什么」：他参与的事件，按时间倒序。

    **不分主格/宾格** —— 「他主导的事」和「他被卷进去的事」都是他在忙的事。

    与 `participant` 的区别：那个问「这件事有哪些人」，这个问
    「这个人都干过什么」—— 方向相反，且要时间排序。
    """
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
                _ACTIVITY_CYPHER,
                namespace=namespace, names=seeds,
                limit=int(limit),
            ).data())
    except Exception as exc:  # noqa: BLE001 - 增强项
        logger.warning("活动查询失败（忽略）: %s", exc)
        return ProvenanceResult(intent="activity",
                                error=f"{type(exc).__name__}: {exc}")
    finally:
        if owns:
            try:
                driver.close()  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                pass

    hits: list[ProvenanceHit] = []
    seen: set[str] = set()
    for row in rows:
        eid = str(row.get("event_id") or "")
        if not eid or eid in seen:
            continue
        seen.add(eid)
        # **按时间倒序名次给递减分数**。
        #
        # 不能给 0 —— `_finish` 会用分数过闸门，0 分全被丢掉（实测 materials=0）。
        # 最近的最相关：第 1 条 1.0，之后线性衰减到 0.5。
        _rank = len(hits)
        _n = max(1, len(rows))
        hits.append(ProvenanceHit(
            event_id=eid,
            subordination=max(0.5, 1.0 - 0.5 * (_rank / _n)),
            other=str(row.get("summary") or "")[:40],
            role=str(row.get("rel") or ""),
        ))
    return ProvenanceResult(hits=hits, intent="activity")


#: 活动查询：这个人参与过的事件，**按时间倒序**
#:
#: 比主格/宾格更宽 —— 不分主宾，只要 INVOLVES 就说明「与他有关」。
#: 这正是「在忙什么」要的：他在场的事，不论他主导还是被影响。
_ACTIVITY_CYPHER = """
MATCH (p {namespace: $namespace})-[r:INVOLVES]-(e:Event {namespace: $namespace})
WHERE p.name IN $names AND e.time_start IS NOT NULL
RETURN DISTINCT e.event_id AS event_id,
       coalesce(e.time_end, e.time_start) AS ts,
       e.summary AS summary,
       type(r) AS rel
ORDER BY ts DESC
LIMIT $limit
"""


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
    _raw = [str(n).strip() for n in (names or ()) if str(n or "").strip()]
    # **泛词不能当种子**（spec 073：「泛词……不从它出发构成任何关联关系」）。
    #
    # 实测：「便携式最近在忙什么东西」里 `extract_entities` 抽出 `东西`
    # （它被当成人），而 `东西` 连 30 个事件 —— 结果 top1 全是
    # 「XX 询问是什么东西」的无关卡，正确答案被挤掉。
    # 去掉泛词后 top1 恢复为「便携式说内穿不稳定」。
    from memory.core.generic_terms import filter_specific

    seeds = filter_specific(_raw, settings)
    if not seeds:
        return ProvenanceResult(intent=kind)
    if kind not in ("activity", "participant", "impact", "agent"):
        return ProvenanceResult(intent=kind, error=f"未知类型：{kind}")

    # activity（在忙什么）：**不分主宾**，只要 INVOLVES 就说明与他有关，
    # 按时间倒序取最近 N 条。这条路径不查主格/宾格 —— 见下方提前返回。
    if kind == "activity":
        return _find_activity(
            seeds, namespace, settings=settings, limit=limit,
            driver=driver,
        )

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

#: 从图里找 query 提到的名字 —— **锚点也从图来**。
#:
#: ## 为什么不能只靠 jieba
#:
#: 实测 `extract_entities('便携式在忙什么')` 返回 `[]`，而图里
#: `便携式🦆🍗` 有 47 件事。原因：名字带 emoji，词典/分词对不稳。
#:
#: 而「这类问题只查图」（用户）—— 那么锚点也该从图里取：
#: 图里有的名字，在 query 里出现了，就是锚点。
#:
#: ## 排序
#:
#: 按**度数降序**（连的事件越多越可能是用户指的那个），
#: 这样 `便携式🦆🍗`(47) 会排在噪声节点 `便携式`(3) 前面。
#: 取候选名字（不在这里做匹配 —— 匹配在 Python 侧做前缀判断）
#:
#: 为什么不在 Cypher 里 `CONTAINS`：query 里写的是名字的**前缀**
#: （用户说「便携式」，图里是 `便携式🦆🍗`），方向是「图名以 query 片段开头」，
#: 用 `CONTAINS` 表达不了。Python 侧遍历前缀更长也更准。
_CANDIDATE_NAMES_CYPHER = """
MATCH (n)
WHERE n.namespace = $namespace
  AND coalesce(n.name, '') <> ''
  AND size(n.name) >= 2
RETURN n.name AS name, labels(n) AS labels,
       count { (n)-[:INVOLVES|MENTIONS]-(:Event) } AS degree
ORDER BY degree DESC
LIMIT $limit
"""


def resolve_names_from_graph(
    query: str,
    namespace: str,
    *,
    settings: Any,
    limit: int = 5,
    min_degree: int = 1,
    driver: Any | None = None,
) -> list[str]:
    """从图里找出 query 提到的实体名（按度数降序）。

    Args:
        query: 用户 query 原文。
        limit: 最多返回几个锚点。
        min_degree: 至少连几个事件才算（滤掉孤立噪声节点）。

    Returns:
        名字列表（可能为空）。失败返回 `[]` —— 调用方应回退到 jieba 结果。
    """
    q = str(query or "").strip()
    if len(q) < 2:
        return []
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
                _CANDIDATE_NAMES_CYPHER,
                namespace=namespace, limit=3000,
            ).data())
    except Exception as exc:  # noqa: BLE001 - 增强项
        logger.debug("从图解析锚点失败（忽略）: %s", exc)
        return []
    finally:
        if owns:
            try:
                driver.close()  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                pass

    # 前缀匹配：图名以 query 里出现的片段开头，就算提到。
    #
    # 例：用户写「便携式」，图名 `便携式🦆🍗` → 匹配
    #     （名字带 emoji/后缀，用户通常只写前半段）
    # 泛词不能当锚点（spec 073：「泛词……不从它出发构成任何关联关系」）。
    #
    # 实测：「便携式最近在忙什么东西」里 `东西` 被解析成锚点（度数高），
    # 结果 top1 变成「乌角鲨发了图片…」—— 完全跑偏。
    from memory.core.generic_terms import is_generic

    q_low = q.lower()
    scored: list[tuple[int, int, str]] = []
    for row in rows:
        name = str(row.get("name") or "").strip()
        if not name or is_generic(name, settings):
            continue
        try:
            deg = int(row.get("degree") or 0)
        except (TypeError, ValueError):
            deg = 0
        if deg < int(min_degree):
            continue
        n_low = name.lower()
        if n_low in q_low:
            scored.append((deg, len(name), name))
            continue
        # 图名的前缀出现在 query 里（至少 2 字）
        hit = False
        for cut in range(len(n_low) - 1, 1, -1):
            if n_low[:cut] in q_low:
                hit = True
                break
        if hit:
            scored.append((deg, len(name), name))

    scored.sort(key=lambda x: (-x[0], -x[1]))
    out: list[str] = []
    for _, _, name in scored:
        if name not in out:
            out.append(name)
    return out[: int(limit)]
