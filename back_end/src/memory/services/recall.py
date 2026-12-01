"""C1/C5/C7 `memory_recall` 编排。

ADR D3 的三条硬约束，这里逐条落地：

**并行扇出**：三路并发，不串行。串行两跳的 P99 不可控，且错误会级联。

**超时降级矩阵**：

| 通道 | 超时 | 失败处理 |
|---|---|---|
| Weaviate | 800ms | 整体失败 → 503 |
| Neo4j | 200ms | 丢弃该路，`degraded=true` |
| 整体 | `budget_ms` | 返回已就绪部分，`partial=true` |

`degraded` 与 `partial` 必须**分开上报**：调用方据此决定「重试」还是「降级展示」。

**空结果显式**：200 + `materials: []` + `trace.empty_reason`，
绝不用低分材料凑数，也绝不返回 404（调用方要能区分「没有」和「失败」）。
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from typing import Any

from memory.config import Settings
from memory.core.dynamic_k import Candidate, decide_k
from memory.core.rrf import rrf_fuse
from memory.core.scoring import normalize_relevance, weighted_score
from memory.core.time_resolver import DateRange, resolve_from_query
from memory.services.embedding import EmbeddingError, embed_texts
# ↑ `embed_texts` 是 spec 069 C 的语义扩展通道用的。
# **必须在模块级导入** —— 在函数内 import 会遮蔽模块级符号，
# 而完全没导入则抛 NameError 被 except 吞掉（静默失效，比报错更难查）。
from memory.services.graph_search import search_by_entities
from memory.services.labeler import extract_entities
from memory.core.chunker import keep_top_n
from memory.services.chunk_store import ChunkStore
from memory.services.rerank import rerank
from memory.services.weaviate_store import WeaviateStore, WeaviateStoreError

#: chunk collection 的检索条数。
#: **与 `RERANK_CANDIDATES` 无关**：那个是「送进 rerank 的候选上限」（决定成本），
#: 这个是「为聚合留多少余量」（决定召回广度）。两者碰巧都叫「候选数」，不要合并。
CHUNK_SEARCH_LIMIT = 100

#: 图通道命中、但不在元数据索引里的 id，最多回填多少个。
#:
#: **这个常量曾经漏定义**（`NameError: GRAPH_META_LIMIT`），而回填整段被
#: `except Exception` 包着 → 静默降级：图通道单独命中的卡（别名展开就是典型）
#: 永远进不了返回集。日志里只有一行「图通道元数据回填失败（已降级）」。
#: 图通道最多给 50 个 id，回填上限取 50 即可一次覆盖。
GRAPH_META_LIMIT = 50

logger = logging.getLogger("memory.recall")

#: `need_detail` 未显式传入时的**进程级**默认值（spec 075）。
#:
#: `None` = 读配置 `RECALL_GRAPH_ONLY_DEFAULT`（生产默认只查图）。
#: 测试用 `monkeypatch.setattr(recall, "_NEED_DETAIL_DEFAULT", True)` 一行切换 ——
#: 比改 pydantic FieldInfo 可靠（那个对已建实例无效）。
_NEED_DETAIL_DEFAULT: bool | None = None

#: Weaviate 通道超时（ADR D3）；超时即整体 503
WEAVIATE_TIMEOUT_MS = 800
#: 整体预算上限；耗尽则返回部分结果
DEFAULT_BUDGET_MS = 1500


class RecallUnavailableError(RuntimeError):
    """事实源不可用——调用方应返回 503，而不是空结果。"""


@dataclass
class RecallResult:
    """召回结果。`materials` 为空时必须带 `empty_reason`。"""

    materials: list[dict[str, Any]] = field(default_factory=list)
    degraded: bool = False
    partial: bool = False
    trace: dict[str, Any] = field(default_factory=dict)
    #: 本次召回的引用凭据。`memory_feedback` 靠它校验「是不是真的返回过」。
    #: 空结果也给 —— 否则 LLM 无法上报「一条都没用」。
    trace_id: str | None = None
    #: 本次召回总耗时（毫秒）。**单调时钟测量**，不受系统时钟调整影响。
    #: 所有返回路径都有值，包括「空结果」和「partial」。
    elapsed_ms: float = 0.0
    #: 各通道耗时（毫秒），从扇出开始算到该通道返回。
    #: 这些值是**并行**的，相加没有意义 —— 总耗时由最慢的通道决定。
    channel_ms: dict[str, float] = field(default_factory=dict)

    def to_payload(self) -> dict[str, Any]:
        return {
            "materials": self.materials,
            "degraded": self.degraded,
            "partial": self.partial,
            "trace": self.trace,
            "trace_id": self.trace_id,
            "elapsed_ms": round(self.elapsed_ms, 1),
            "channel_ms": {k: round(v, 1) for k, v in self.channel_ms.items()},
        }


def reserve_expand_budget(total_ms: int, settings: Any, *, has_expansions: bool) -> int:
    """算出给别名扩展预留的毫秒数（0 = 不预留）。

    **必须从总预算里扣**，不能额外加：`RECALL_BUDGET_MS` 的语义是
    「一次召回最多花多久」，扩展是增强，不该让它突破 SLA。

    Args:
        total_ms: 本次召回的总预算。
        settings: 读 `ABBR_EXPAND_BUDGET_MS`。
        has_expansions: 没有扩展词就不预留（否则主通道白少一半时间）。

    Returns:
        预留毫秒数，取值范围 `[0, total_ms // 2]`。
    """
    if not has_expansions or total_ms <= 0:
        return 0
    want = int(getattr(settings, "ABBR_EXPAND_BUDGET_MS", 800))
    return max(0, min(want, total_ms // 2))


def recall(
    query: str,
    *,
    namespace: str,
    settings: Settings,
    now: datetime | None = None,
    today: date | None = None,
    store: WeaviateStore | None = None,
    embedder: Any | None = None,
    graph_searcher: Any | None = None,
    counter: Any | None = None,
    budget_ms: int | None = None,
    trace_store: Any | None = None,
    rerank_client: Any | None = None,
    #: **要不要细节**（spec 075）。由调用方判定，不由 query 关键词猜。
    #:
    #: - `False`（**默认**）→ 只查图：graph / provenance / hierarchy
    #:   + 交集 / 并集 / 两跳。不跑向量、不跑原文、不附原文。
    #: - `True` → 追加 vector / bm25 / raw_text，并且把原文带进材料。
    #:
    #: 用户：「recall 的时候默认状态就是只查图，只有意图判定是细节再拉向量」。
    need_detail: bool | None = None,
) -> RecallResult:
    """召回与 query 相关的记忆材料。

    Args:
        query: 用户查询（可含时间词，会被摘出来解析）。
        namespace: 记忆域（强制参与所有通道的过滤）。
        settings: 配置。
        now: 当前时刻，缺省系统 UTC。
        today: 「今天」基准日，缺省取 now 的日期。
        store: 可注入的 Weaviate 封装。
        embedder: 可替换的编码函数 ``(text, settings) -> list[float]``。
        graph_searcher: 可替换的图通道函数。
        counter: 召回计数器（`RecallCounter`）；None 表示不回写。
        budget_ms: 整体预算，缺省取 `RECALL_BUDGET_MS`。
        trace_store: 引用凭据存储（`RecallTraceStore`）。传了才会产出
            `trace_id` 并落快照；None 表示不需要 feedback 能力（测试/内部调用）。

    Raises:
        RecallUnavailableError: 事实源（Weaviate / embedding）不可用 → 503。
    """
    if not query or not query.strip():
        raise ValueError("query 不能为空")

    # spec 048 T5：用 SAME_SENSE 别名对双向扩展**检索用** query。
    #
    # 只扩展 `search_query`：时间意图解析仍用原文（别名不带时间词，扩了也没用），
    # 而 embedding / BM25 / 实体抽取都应该看到两种写法 —— 否则
    # 「查恋与深空召回不到 lysk 那张卡」。
    search_query = query
    _expansions: list[str] = []
    if getattr(settings, "ABBR_EXPAND_ENABLED", False):
        try:
            from memory.services.abbr import expand_query, load_alias_pairs

            _pairs = load_alias_pairs(namespace)
            search_query, _expansions = expand_query(query, _pairs)
        except Exception as exc:  # noqa: BLE001 - 扩展失败不影响召回
            logger.warning("查询扩展失败（忽略）: %s", exc)

    # 单调时钟：测量时长必须用它，`time.time()` 会被系统时钟调整影响。
    # 取在函数最开头 —— 抛 `RecallUnavailableError` 时也要能在 finally 里算到耗时。
    t0 = time.monotonic()
    channel_ms: dict[str, float] = {}

    moment = now or datetime.now(timezone.utc)
    base_day = today or moment.date()
    budget = budget_ms if budget_ms is not None else settings.RECALL_BUDGET_MS

    # 别名扩展要用独立份额，但**必须从总预算里预留**，否则总耗时会突破
    # `RECALL_BUDGET_MS`（踩过：给 800ms 独立预算后，总时长 = 主预算 + 800）。
    # 预留上限取一半预算：扩展是增强，不该吃掉主通道的时间。
    _expand_reserved = reserve_expand_budget(
        budget, settings, has_expansions=bool(_expansions))
    if _expand_reserved:
        budget -= _expand_reserved

    # 1) 时间意图（规则层；解析不出就给全库）
    date_range: DateRange = resolve_from_query(query, today=base_day)
    # ADR C.B9：`confidence < TIME_CONF_MIN` → **不设 date filter**（退回全库），
    # 标 `time_unresolved=true`。
    #
    # 为什么「低置信宁可不设」而不是「按低置信设」：时间过滤器是硬 AND，
    # 窗口设窄了，窗口外的正确材料就永远回不来（后面所有通道都在窗口内）。
    # 全库搜至少还能靠语义命中。
    #
    # `date_range.end is None` 不算 unresolved —— 那是「单日/持续中」的正常形态，
    # 不是解析失败。
    #
    # `TIME_CONF_MIN <= 0` = 关闭这道闸门（沿用 A10/A25 的「0 = 关信号」约定），
    # 否则 0 会被误读成「全部不通过」。
    date_from = None
    time_unresolved = False
    time_threshold = settings.TIME_CONF_MIN
    if date_range.end is not None:
        if time_threshold <= 0 or date_range.confidence >= time_threshold:
            date_from = f"{date_range.start.isoformat()}T00:00:00Z"
        else:
            time_unresolved = True

    owns_store = store is None
    active_store = store or WeaviateStore(settings)
    candidates_limit = settings.RECALL_CANDIDATES

    def _merge_expanded(result: RecallResult) -> RecallResult:
        """用扩展后的 query 再跑一次召回，按 event_id 合并（取高分）。

        为什么不直接替换 query：实测 `恋与深空` 换成 `恋与深空 lysk` 后，
        原本 5 张全称卡全掉出结果，只剩 1 张缩写卡 —— 语义偏移不是相加。
        二次召回 + 合并才是「两种写法都能召回」。
        """
        if not _expansions or not result.materials:
            return result
        # 用**预留**的份额（见上方 `_expand_reserved`）。
        # 踩过两次：① 用 `budget - elapsed` → 主召回耗尽预算，remain=-430ms，
        # 扩展从未执行；② 改成完全独立 800ms → 总耗时突破 RECALL_BUDGET_MS。
        # 正确做法是「预留」：总量不透支，扩展也有份额。
        expand_budget = _expand_reserved
        if expand_budget <= 0:
            return result
        try:
            sec_settings = settings.model_copy(update={"ABBR_EXPAND_ENABLED": False})
        except Exception:  # noqa: BLE001 - pydantic v1 兜底
            sec_settings = settings
        try:
            sec = recall(
                search_query,
                namespace=namespace,
                settings=sec_settings,
                now=moment,
                today=base_day,
                store=store,
                embedder=embedder,
                graph_searcher=graph_searcher,
                counter=None,
                budget_ms=expand_budget,
                trace_store=None,
                rerank_client=rerank_client,
            )
        except Exception as exc:  # noqa: BLE001 - 扩展失败不影响主结果
            logger.warning("扩展召回失败（忽略）: %s", exc)
            return result
        merged = {m["event_id"]: m for m in result.materials}
        for m in sec.materials:
            cur = merged.get(m["event_id"])
            if cur is None or (m.get("score") or 0) > (cur.get("score") or 0):
                merged[m["event_id"]] = m
        ordered = sorted(merged.values(), key=lambda m: -(m.get("score") or 0))
        result.materials = ordered[: settings.RECALL_TOP_K_MAX]
        result.trace["abbr_expanded"] = list(_expansions)
        return result

    def _apply_intersection(result: RecallResult) -> RecallResult:
        """交集查询：补充「同时涉及一对有关系的实体」的卡（spec 070）。

        ## 用户的口径

        > 在交集查询的时候，它查询顺序是 0 就是一个 0.8 强度的关系

        排序键是**边强度** —— 所以本函数按 `confidence × base_weight`
        给分，取 max 并入主结果。

        ## 为什么不进 RRF

        实测：进 RRF 会「新增 0、挤掉 41」（净 -41）。原因与 spec 069 C
        相同 —— 交集候选本来就可能被别的通道找到，再投一票就是
        **重复投票**，把原本正确的排名挤掉。

        取 max 合并不提高已有卡的分，只**补进来原本没有的卡**。
        """
        if not bool(getattr(settings, "INTERSECTION_ENABLED", True)):
            return result
        mats = result.materials or []
        if not mats:
            return result
        try:
            from memory.core.graph_ops import find_intersections, merge_by_max

            # 输入用 **query 实体**：交集本身就是「query 提到的两个东西
            # 之间有什么关系」，用命中卡的实体反而绕远。
            _names = list(persons) + list(entities)
            if len(_names) < 2:
                result.trace["intersection"] = {
                    "intersection_enabled": True,
                    "intersection_entities": len(_names),
                    "intersection_note": "少于 2 个实体，谈不上交集",
                }
                return result
            got = find_intersections(
                _names, namespace, settings=settings,
                min_confidence=float(getattr(
                    settings, "INTERSECTION_MIN_CONFIDENCE", 0.0)),
                limit=int(getattr(settings, "INTERSECTION_LIMIT", 50)),
            )
            if not got.ok or not got.hits:
                result.trace["intersection"] = {
                    "intersection_enabled": True,
                    "intersection_hits": 0,
                    "intersection_error": got.error,
                }
                return result
            base_w = float(getattr(
                settings, "INTERSECTION_BASE_WEIGHT", 0.6))
            extra = [
                {"event_id": h.event_id,
                 "score": h.confidence * base_w,
                 "intersection_confidence": h.confidence}
                for h in got.hits
            ]
            old_ids = {m.get("event_id") for m in mats}
            merged = merge_by_max(mats, extra)
            result.materials = merged[: settings.RECALL_TOP_K_MAX]
            new_ids = {m.get("event_id") for m in result.materials}
            result.trace["intersection"] = {
                "intersection_enabled": True,
                "intersection_entities": len(_names),
                "intersection_hits": len(got.hits),
                "intersection_added": len(new_ids - old_ids),
                "intersection_before": len(mats),
                "intersection_after": len(result.materials),
                "intersection_top_conf": round(got.hits[0].confidence, 3),
            }
        except Exception as exc:  # noqa: BLE001 - 增强项
            logger.warning("交集查询失败（忽略）: %s", exc)
            result.trace["intersection"] = {
                "intersection_error": f"{type(exc).__name__}"}
        return result

    def _apply_two_hops(result: RecallResult) -> RecallResult:
        """两跳图扩展（spec 072）：从命中卡再扩一层，只用「有连接」这个事实。

        ## 用户的设计

        > 我们查的是事情 A 的细节，他的肇事者是 B，影响了 C 的精神状态，
        > 查出来后自动再扩一层，把 B 有关的其他事情和人和物、
        > A 有关的人事物、C 有关的人事物，都拉出来

        ## 关键约束

        - **种子是已命中的卡**（不是 query 实体）—— 与并集同一个道理
        - 第二跳**只从人/物出发**（实测从事件出发会被 `RELATED` 大网淹没）
        - 关系类型**查出来但不用于过滤**（用户：「不用区分但结果要有」）

        ## 为什么取 max 合并、不进 RRF

        第二跳是间接关联。进 RRF 会给它投票权，稀释直接命中的排名 ——
        正是 spec 069 C 犯过的错。
        """
        if not bool(getattr(settings, "TWO_HOP_ENABLED", True)):
            return result
        mats = result.materials or []
        if not mats:
            return result
        try:
            from memory.core.graph_ops import merge_by_max
            from memory.core.two_hop import expand_two_hops

            seeds = [str(m.get("event_id")) for m in mats[: int(getattr(
                settings, "TWO_HOP_SEEDS", 5))] if m.get("event_id")]
            if not seeds:
                return result
            got = expand_two_hops(
                seeds, namespace, settings=settings,
                total=int(getattr(settings, "TWO_HOP_TOTAL", 60)),
                max_seeds=int(getattr(settings, "TWO_HOP_SEEDS", 5)),
            )
            if not got.ok or not got.hits:
                result.trace["two_hop"] = {
                    "two_hop_enabled": True, "two_hop_hits": 0,
                    "two_hop_error": got.error,
                }
                return result

            base = float(getattr(settings, "TWO_HOP_BASE_SCORE", 0.4))
            peak = max(1, max(h.via_count for h in got.hits))
            extra = [
                {"event_id": h.event_id,
                 "score": base * (h.via_count / peak),
                 "two_hop_via": h.via_count,
                 "two_hop_paths": [
                     {"node": p.node, "from_seed": p.from_seed,
                      "to_target": p.to_target} for p in h.paths
                 ]}
                for h in got.hits
            ]
            old_ids = {m.get("event_id") for m in mats}
            merged = merge_by_max(mats, extra)
            result.materials = merged[: settings.RECALL_TOP_K_MAX]
            new_ids = {m.get("event_id") for m in result.materials}
            result.trace["two_hop"] = {
                "two_hop_enabled": True,
                "two_hop_seeds": len(seeds),
                "two_hop_neighbors": got.neighbors,
                "two_hop_hits": len(got.hits),
                "two_hop_added": len(new_ids - old_ids),
                # 关系类型：用户要求「结果要有」
                "two_hop_relations": sorted({
                    f"{p.from_seed}->{p.to_target}"
                    for h in got.hits[:10] for p in h.paths
                })[:8],
            }
        except Exception as exc:  # noqa: BLE001 - 增强项
            logger.warning("两跳扩展失败（忽略）: %s", exc)
            result.trace["two_hop"] = {
                "two_hop_error": f"{type(exc).__name__}"}
        return result

    def _apply_union_expansion(result: RecallResult) -> RecallResult:
        """并集扩展：从**已命中的卡**出发，顺语义边摸到相关实体，再搜一轮。

        ## 用户的口径

        > 先找到一个类似 0.4 的，然后找到有一个 0.8 的边，
        > 拉出来一个 0.8 相似度的内容，那么这个 0.8 相似度的状态就视为 0.64

        即：`新分 = 目标相似度 × 边强度`。

        ## 为什么锚点必须是「已命中的卡」

        spec 069 C 从 **query 实体**直接扩，扩出来的东西与 query 无必然联系
        → 变成噪声（实测新增 3、挤掉 20）。本版从「已证明与 query 相关的内容」
        出发，扩展才有相关性传导。

        ## 为什么取 max 合并、不进 RRF

        同一张卡若既是原始命中、又被扩展摸到，它的相关性**上限**是两者较大者。
        相加/重复投票会让它虚高 —— 那是 069 C 稀释排名的机制。
        """
        if not bool(getattr(settings, "UNION_EXPANSION_ENABLED", True)):
            return result
        mats = result.materials or []
        if not mats:
            return result
        try:
            from memory.core.graph_ops import (
                merge_by_max,
                propagate_score,
                union_expand,
            )

            # 1) 取 top-K 命中卡的**实体**做锚点
            top_k = int(getattr(settings, "UNION_EXPANSION_ANCHORS", 5))
            anchor_ids = [str(m.get("event_id")) for m in mats[:top_k]
                          if m.get("event_id")]
            if not anchor_ids:
                return result
            ents: list[str] = []
            try:
                ents = active_store.entity_names_of(
                    namespace, anchor_ids)
            except AttributeError:
                # store 不支持批量取实体名（测试里的 fake）→ 跳过扩展
                return result
            except Exception as exc:  # noqa: BLE001
                logger.debug("并集：取实体名失败: %s", exc)
                return result
            if not ents:
                return result

            # 2) 顺边走一步
            uni = union_expand(
                ents, namespace, settings=settings,
                min_confidence=float(getattr(
                    settings, "UNION_EXPANSION_MIN_CONFIDENCE", 0.6)),
                limit=int(getattr(settings, "UNION_EXPANSION_LIMIT", 20)),
            )
            if not uni.ok or not uni.edges:
                result.trace["union"] = {
                    "union_enabled": True, "union_targets": 0,
                    "union_error": uni.error,
                }
                return result
            picks = uni.edges[: int(getattr(
                settings, "UNION_EXPANSION_MAX", 3))]

            # 3) 对目标实体做向量搜索，分数 × 边强度
            try:
                vecs = embed_texts([e.target for e in picks], settings)
            except Exception as exc:  # noqa: BLE001
                logger.warning("并集：编码失败（本路跳过）: %s", exc)
                return result
            extra: list[dict[str, Any]] = []
            for edge, vec in zip(picks, vecs):
                try:
                    hits = active_store.search_near_vector(
                        vec, namespace,
                        limit=int(getattr(
                            settings, "UNION_EXPANSION_HITS", 20)),
                        date_from=date_from, timeout_s=_vec_timeout)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("并集：搜 %s 失败: %s", edge.target, exc)
                    continue
                for h in hits:
                    eid = str(h.get("event_id") or "")
                    if not eid:
                        continue
                    extra.append({
                        "event_id": eid,
                        "score": propagate_score(
                            h.get("score") or 0.0, edge.confidence),
                    })

            # 4) 取 max 合并
            before = len(result.materials)
            merged = merge_by_max(result.materials, extra)
            result.materials = merged[: settings.RECALL_TOP_K_MAX]
            new_ids = {m.get("event_id") for m in result.materials}
            old_ids = {m.get("event_id") for m in mats}
            result.trace["union"] = {
                "union_enabled": True,
                "union_anchors": len(anchor_ids),
                "union_targets": len(picks),
                "union_candidates": len(extra),
                "union_added": len(new_ids - old_ids),
                "union_before": before,
                "union_after": len(result.materials),
                "union_edges": [
                    {"target": e.target, "confidence": round(e.confidence, 3),
                     "predicate": e.predicate} for e in picks
                ],
            }
        except Exception as exc:  # noqa: BLE001 - 增强项不能拖垮召回
            logger.warning("并集扩展失败（忽略）: %s", exc)
            result.trace["union"] = {"union_error": f"{type(exc).__name__}"}
        return result

    def _finish(result: RecallResult) -> RecallResult:
        """填耗时并落 trace —— 四个 return 路径全部经过这里。

        集中在一处而不是逐个 return 填，是因为有 4 个返回点
        （全超时 / 无候选 / 空结果 / 正常），漏一个那条路径的
        `elapsed_ms` 就永远是 0，而 0 看起来像「很快」而不是「没测」。
        """
        result = _merge_expanded(result)
        # spec 070：并集扩展在**所有通道与融合之后**、计时之前。
        # 它依赖主结果（要从命中的卡里拿实体做锚点），不能并行。
        result = _apply_intersection(result)
        result = _apply_union_expansion(result)
        # spec 072：两跳扩展放在最后 —— 它要用**已完成**的材料当种子。
        result = _apply_two_hops(result)
        result.elapsed_ms = (time.monotonic() - t0) * 1000
        result.channel_ms = dict(channel_ms)
        return _with_trace(result, trace_store=trace_store, namespace=namespace, query=query)

    # spec 071 修：`persons` / `entities` 必须在**所有** return 路径之前定义。
    #
    # 它们原本在「并行扇出」那段才赋值，但列表模式（spec 064）在更早处
    # return → `_finish` → `_apply_intersection` 访问它们 → UnboundLocalError。
    # 异常被 `except` 吞掉，只留一条 warning —— 差点没发现。
    persons: list[str] = []
    entities: list[str] = []

    try:
        # 1.9) 列表模式（spec 064）：把「最近有什么重要的事」当列表查询
        #
        # **位置在 embedding 之前**：这类查询按「时间 + 重要性」排，
        # 与 query 语义无关，不需要 query 向量。
        # 放这儿还顺带解决一件事：embedding 服务挂掉时，
        # 「最近有什么」仍然能答（不该因向量故障就失明）。
        #
        # **为什么不能在多路召回之后分流**：那时已经付了 embedding +
        # 四路检索的代价，而且返回的是字面巧合的噪声（spec 063 实测
        # 25–53 条全不相干）。
        list_trace: dict[str, Any] = {"list_mode": False}
        if getattr(settings, "LIST_MODE_ENABLED", False):
            try:
                from memory.services.list_recall import (
                    detect_list_intent,
                    has_time_word,
                    list_recent,
                )

                # 快速筛：绝大多数 query 不含时间词，零成本跳过
                if has_time_word(query):
                    # **不要在这里 import `extract_entities`** ——
                    # 函数内的 import 会让它变成局部变量，遮蔽模块级同名符号，
                    # 于是第 367 行（多路扇出前）报 UnboundLocalError，
                    # 所有召回全挂。模块级已导入（见文件头部）。
                    _q_ents: list[Any] = []
                    try:
                        _q_ents = extract_entities(query) or []
                    except Exception:  # noqa: BLE001 - 抽不出来按列表处理
                        _q_ents = []
                    _days = detect_list_intent(
                        query,
                        has_entity=bool(_q_ents),
                        default_days=int(getattr(
                            settings, "LIST_MODE_DEFAULT_DAYS", 30)),
                    )
                    if _days is not None:
                        _rows = list_recent(
                            namespace=namespace,
                            days=_days,
                            limit=int(getattr(settings, "LIST_MODE_LIMIT", 20)),
                            settings=settings,
                        )
                        if _rows:
                            _mats = [
                                {
                                    "event_id": r["event_id"],
                                    "summary": r.get("summary"),
                                    "date_start": r.get("date_start"),
                                    "importance": r.get("importance"),
                                    "pinned": False,
                                    "unresolved": [],
                                    "score": r["score"],
                                    "tokens": _estimate_tokens(
                                        str(r.get("summary") or "")),
                                    "forced": False,
                                }
                                for r in _rows
                            ]
                            logger.info(
                                "列表模式命中 | 回看 %d 天 | %d 条",
                                _days, len(_mats),
                            )
                            return _finish(
                                RecallResult(
                                    materials=_mats,
                                    degraded=False,
                                    partial=False,
                                    trace={
                                        # **结构必须与常规路径一致** ——
                                        # trace 是契约，任何 return 点缺键
                                        # 都会让调用方在特定 query 上崩
                                        # （踩过：列表模式漏了 time_unresolved，
                                        # test_time_confidence 三条 KeyError）
                                        "empty_reason": None,
                                        "time_unresolved": time_unresolved,
                                        "time_confidence": (
                                            date_range.confidence
                                            if date_range else 0.0
                                        ),
                                        "date_range": _range_dict(date_range),
                                        # `errors` 在后面的多路召回处才累积，
                                        # 这里列表模式还没跑到那儿 —— 用空列表，
                                        # 保持 trace 键集一致（否则 KeyError）。
                                        "errors": [],
                                        "list_mode": True,
                                        "list_days": _days,
                                        "list_materials": len(_mats),
                                        "top_k_decision": {
                                            "k": len(_mats),
                                            "reason": "list_mode",
                                        },
                                        "channels": {},
                                    },
                                )
                            )
                        list_trace = {"list_mode": True, "list_days": _days,
                                      "list_materials": 0, "list_empty": True}
            except Exception as exc:  # noqa: BLE001 - 增强项，失败走常规召回
                logger.warning("列表模式失败（退回常规召回）: %s", exc)
                list_trace = {"list_mode": False,
                              "list_error": type(exc).__name__}

        # 2) query 向量（事实源挂 → 503，不是空结果）
        encode = embedder or _default_embedder
        try:
            query_vec = encode(query, settings)
        except EmbeddingError as exc:
            raise RecallUnavailableError(f"embedding 不可用: {exc}") from exc

        # 3) 并行扇出
        #    人跟实体要分开传：人和实体在图通道走不同的路
        #    （实体命中后会挖动作和相关人，人则直接收工，见 graph_search 文档）
        _query_ents = extract_entities(query)
        # 用 `+=` 而不是 `=`：上面的初始化是兜底，这里是真实赋值。
        # 写成 `=` 也行，但 `extend` 更明确表示「在已初始化基础上填」。
        persons.extend(e.name for e in _query_ents if e.kind == "person")
        entities.extend(e.name for e in _query_ents if e.kind != "person")

        # spec 074：**锚点也从图来**。
        #
        # 实测 `extract_entities('便携式在忙什么')` 返回 `[]` —— 名字带 emoji，
        # jieba 对不稳。而图里 `便携式🦆🍗` 有 47 件事。
        #
        # 放在**这里**（而不是只放在跑通道时）：后面有「没实体就返回空」的
        # 早退逻辑，晚补就来不及了。
        try:
            from memory.core.provenance import (
                detect_provenance as _det,
                resolve_names_from_graph as _resolve,
            )

            _early = _det(query, known_names=list(persons) + list(entities))
            # **无条件兜底**（不只限意图）。
            #
            # 实测 `need_detail=False`（只查图）时「猫猫糕」返回 0 条：
            # 图里它是实体，但 jieba 没抽出来 → graph 通道无事可做。
            # 图解析能救回来。含 emoji 的名字（`便携式🦆🍗`）同理。
            #
            # 有意图时放宽到 3 个锚点（活动查询可能要「这个人 + 他的角色」），
            # 无意图时只取 1 个（避免把泛指的别名都拉进来）。
            if _early is not None or not (persons or entities):
                for _n in _resolve(
                    query, namespace, settings=settings,
                    limit=3 if _early is not None else 1,
                ):
                    _n_str = str(_n)
                    if _n_str not in persons and _n_str not in entities:
                        persons.append(_n_str)
        except Exception as exc:  # noqa: BLE001 - 增强项
            logger.debug("图解析锚点失败（忽略）: %s", exc)
        graph_fn = graph_searcher or search_by_entities

        # `VECTOR_TIMEOUT_MS` 是 ADR 给向量通道定的超时（默认 800ms）。
        # 它对齐的是 ADR C.B12 里 800ms 的**优化目标**，而 `COLD_QUERY_P95_MS`
        # 现在是 3000ms 的 SLA 护栏 —— 两者已不相等，也不该相等。
        # 不接的话实际超时是 client 的 20 秒，「召回预算 1500ms」就成了纸面数字。
        #
        # `<= 0` 表示不限（沿用项目「0 = 关信号」的约定），传 None 走 client 默认；
        # 传 0 的话 httpx 会当成「立即超时」，语义完全相反。
        _vec_timeout = (
            settings.VECTOR_TIMEOUT_MS / 1000.0
            if settings.VECTOR_TIMEOUT_MS > 0
            else None
        )

        # 每个通道在**自己的线程里**计时。
        #
        # 不能在 `for name, future in futures.items()` 里记 —— `wait()` 返回时
        # 所有已完成的 future 都完成了，遍历又是顺序的，三个通道会拿到同一个值
        # （实测三个都 P50=25.5 / P95=271.3）。那条埋点测的是「遍历顺序」。
        def _timed(name, fn):
            def wrapper():
                started = time.monotonic()
                try:
                    return fn()
                finally:
                    channel_ms[name] = (time.monotonic() - started) * 1000

            return wrapper

        def run_provenance():
            """溯源查询（spec 071）：回答「谁参与 / 谁受影响 / 谁主导」。

            **为什么它和常规检索不同**：这类问题问的是**结构**，
            答案在 `INVOLVES` 的主宾格边上，与「问题措辞像不像」无关。
            问「谁受伤了」时，答案卡里可能一个「受伤」都没有。
            """
            from memory.core.provenance import find_provenance

            _names = list(persons) + list(entities)

            # spec 074：**锚点也从图来**。
            #
            # 实测 `extract_entities('便携式在忙什么')` 返回 `[]` ——
            # 名字带 emoji，jieba 对不稳。而图里 `便携式🦆🍗` 有 47 件事。
            #
            # 「这类问题只查图」（用户）→ 锚点也从图取：
            # 图里有的名字、在 query 里出现了，就是锚点。
            if _prov_intent in _GRAPH_ONLY:
                try:
                    from memory.core.provenance import (
                        resolve_names_from_graph,
                    )

                    _g = resolve_names_from_graph(
                        query, namespace, settings=settings, limit=3)
                    for _n in _g:
                        if _n not in _names:
                            _names.append(_n)
                except Exception as exc:  # noqa: BLE001 - 增强项
                    logger.debug("图解析锚点失败（忽略）: %s", exc)

            # 诊断：把种子写进 trace（排查「为什么不命中」时最需要这个）
            nonlocal _prov_seeds
            _prov_seeds = list(_names)
            if not _names or not _prov_intent:
                return []
            got = find_provenance(
                _names, namespace, kind=_prov_intent,
                settings=settings,
                min_subordination=float(getattr(
                    settings, "PROVENANCE_MIN_SUBORDINATION", 0.3)),
                limit=int(getattr(settings, "PROVENANCE_LIMIT", 50)),
            )
            if not got.ok:
                return []
            return got.event_ids

        def run_hierarchy():
            """层级查询（spec 071）：按 `subordination` 走边。

            - `down`：找下级/组成人员/子项 —— 顺正方向走
            - `up`：找上级/所有者/父项 —— 顺反方向走

            只在 query 有层级触发词时被注册（`_hier_dir` 非空）。
            """
            from memory.core.hierarchy import find_hierarchy

            _names = list(persons) + list(entities)
            if not _names or not _hier_dir:
                return []
            got = find_hierarchy(
                _names, namespace, direction=_hier_dir,
                settings=settings,
                min_subordination=float(getattr(
                    settings, "HIERARCHY_MIN_SUBORDINATION", 0.3)),
                limit=int(getattr(settings, "HIERARCHY_LIMIT", 30)),
            )
            if not got.ok:
                return []
            return got.event_ids

        def run_intersection():
            """交集查询（spec 070）：找同时涉及一对有关系的实体的卡。

            ## 与 semantic 通道的区别

            - `semantic`（069，已默认关）：从 query 实体**并集**扩展所有邻居
              → 引入与 query 无关的卡 → 噪声
            - `intersection`（本函数）：要求卡**同时**涉及两端，
              排序按**边强度**（用户：「权重本身按照自身数据出」）

            ## 为什么需要 2 个以上实体

            「交集」至少要两个实体。一个实体谈不上交集 —— 这是设计边界，
            不是失败，返回空即可。
            """
            from memory.core.graph_ops import find_intersections

            _names = list(persons) + list(entities)
            if len(_names) < 2:
                return []
            got = find_intersections(
                _names, namespace, settings=settings,
                min_confidence=float(getattr(
                    settings, "INTERSECTION_MIN_CONFIDENCE", 0.0)),
                limit=int(getattr(settings, "INTERSECTION_LIMIT", 50)),
            )
            if not got.ok:
                return []
            # 已经是按边强度降序的，直接给 id
            return got.event_ids

        def run_semantic():
            """语义边扩展 → 相关实体 → 再向量搜索 → 分数乘强度（spec 069 C）。

            ## 用户的原始要求

            > 语义边带出来的信息要再进向量库搜索，其向量值需要乘语义边强度，
            > 语义边强度很低的直接就别乘了，反正也 hit 不到它

            ## 实现要点

            - `min_confidence` 以下的边**直接跳过**，不发起向量搜索（省延迟）
            - 最多扩 `max_expand` 个实体（每个都要一次向量搜索）
            - 分数 **乘** confidence（弱边的结果自然排后）
            - 失败返回空列表 —— 增强项不能拖垮主流程
            """
            from memory.core.semantic_expand import expand_semantic_neighbors

            _seeds = list(persons) + list(entities)
            if not _seeds:
                return []
            exp = expand_semantic_neighbors(
                _seeds, namespace, settings=settings,
                min_confidence=float(getattr(
                    settings, "SEMANTIC_EXPAND_MIN_CONFIDENCE", 0.6)),
                limit=int(getattr(settings, "SEMANTIC_EXPAND_LIMIT", 20)),
            )
            if not exp.ok or not exp.entities:
                return []
            picks = exp.entities[: int(getattr(
                settings, "SEMANTIC_EXPAND_MAX", 3))]
            # 批量编码：一次请求给多个实体名，比逐个 encode 快得多
            try:
                vecs = embed_texts([e.name for e in picks], settings)
            except Exception as exc:  # noqa: BLE001 - 增强项
                # 用 warning 不用 debug：这条通道静默失效过一次
                # （embed_texts 没导入 → NameError 被吞 → 永远返回空却没人发现）
                logger.warning("语义扩展编码失败（本路返回空）: %s", exc)
                return []
            best: dict[str, float] = {}
            for ent, vec in zip(picks, vecs):
                try:
                    hits = active_store.search_near_vector(
                        vec, namespace,
                        limit=int(getattr(
                            settings, "SEMANTIC_EXPAND_HITS", 30)),
                        date_from=date_from,
                        timeout_s=_vec_timeout,
                    )
                except Exception as exc:  # noqa: BLE001 - 单实失败跳过
                    logger.debug("语义扩展搜索失败 %s: %s", ent.name, exc)
                    continue
                for h in hits:
                    eid = str(h.get("event_id") or "")
                    if not eid:
                        continue
                    try:
                        sc = float(h.get("score") or 0.0) * ent.confidence
                    except (TypeError, ValueError):
                        continue
                    if sc > best.get(eid, 0.0):
                        best[eid] = sc
            # 按分数降序，返回 event_id 列表（与其它通道同形）
            return [eid for eid, _ in sorted(
                best.items(), key=lambda kv: (-kv[1], kv[0]))]
    
        def run_vector():
            return active_store.search_near_vector(
                query_vec,
                namespace,
                limit=candidates_limit,
                date_from=date_from,
                timeout_s=_vec_timeout,
            )

        def run_bm25():
            return active_store.search_bm25(
                query, namespace, limit=candidates_limit, date_from=date_from
            )

        def run_raw_text():
            # spec 051：只搜窗口内原文（不是摘要）。命中代表「这句话在这张卡里出现过」。
            return active_store.search_bm25_raw(
                query, namespace, limit=candidates_limit, date_from=date_from
            )

        def run_graph():
            return graph_fn(
                entities, namespace, person_names=persons, settings=settings
            )

        channel_results: dict[str, Any] = {}
        errors: dict[str, str] = {}
        partial = False
        # 三个通道**并行**跑，所以「等最多 budget」应该用并行原语表达。
        # 旧写法是「顺序 future.result(全预算)」，最坏 3 × budget（实测 3791ms / budget 1500ms），
        # 而且 only 第一个撞线的通道会被标 partial（后面的「借」到时间就不标了）。
        #
        # **不能用 `with ThreadPoolExecutor(...)`**：它的 __exit__ 是 shutdown(wait=True)，
        # 会把没跑完的线程等到结束 —— 那样 wait 只等 1.5s 也白搭，总时长仍是最慢通道的时间。
        # spec 051：第 4 路（原文 BM25）。**开关关闭时不建 future** ——
        # 这样「关掉时行为逐条一致」是结构上成立的，不靠运行时 if 兜。
        raw_text_on = bool(getattr(settings, "RAW_TEXT_INDEX_ENABLED", False))
        # spec 069 C：语义边扩展通道（可关）。它自己要发 embedding + N 次
        # 向量搜索，所以占一个并发槽。
        # spec 071：溯源意图识别（谁参与/谁受伤/谁做的）。
        #
        # **这类 query 图优先** —— 用户明确要求。问「谁受伤了」时，
        # 内容相似度完全无效（答案卡里可能没有「受伤」二字）。
        # spec 071：判断是不是「找原文」（用户明确在引述字面）。
        # 这类要**降图** —— 内容通道强，图是噪声。
        _orig_lookup, _orig_signal = False, ""
        try:
            from memory.core.query_kind import is_original_lookup

            _orig_lookup, _orig_signal = is_original_lookup(
                query, known_names=list(persons) + list(entities))
        except Exception as exc:  # noqa: BLE001
            logger.debug("找原文意图识别失败（忽略）: %s", exc)

        _prov_intent = ""
        _prov_seeds: list[str] = []
        if bool(getattr(settings, "PROVENANCE_ENABLED", True)):
            try:
                from memory.core.provenance import detect_provenance

                _det_p = detect_provenance(
                    query, known_names=list(persons) + list(entities))
                if _det_p is not None:
                    _prov_intent = _det_p.kind
            except Exception as exc:  # noqa: BLE001 - 增强项
                logger.debug("溯源意图识别失败（忽略）: %s", exc)

        # spec 071：层级意图识别。没有触发词就**不建 future** ——
        # 无条件扩展会变成噪声源（069 C 的教训）。
        _hier_dir = ""
        if bool(getattr(settings, "HIERARCHY_ENABLED", True)):
            try:
                from memory.core.hierarchy import detect_direction

                _det = detect_direction(
                    query, known_names=list(persons) + list(entities))
                if _det is not None:
                    _hier_dir = _det.direction
            except Exception as exc:  # noqa: BLE001 - 增强项
                logger.debug("层级意图识别失败（忽略）: %s", exc)

        # spec 074：**只查图**的意图（用户：「理论上应该只查图」）。
        #
        # `activity`（某人最近在忙什么）的答案是「这个人参与的事件，
        # 按时间倒序」—— 纯结构。内容通道实测只会带入噪声：
        # 「便携式最近在忙什么东西」的 top1 是「询问小鲸鱼能做什么」。
        #
        # 所以**不注册** vector/bm25/raw_text，不是给它们调权重。
        # spec 075：**默认只查图**（用户指示），由 `need_detail` 入参决定。
        #
        # 之前是「只有 activity 意图才只查图」，其余 query 全跑内容通道。
        # 用户改为：默认只查图，调用方判定要细节时才拉向量。
        #
        # `_graph_only` 这个名字保留：下面所有「跳过内容通道」的判断都复用它。
        # `None` 表示「调用方没表态」→ 用配置的默认值。
        #
        # 生产默认 `RECALL_GRAPH_ONLY_DEFAULT=True`（只查图，用户要求）；
        # 测试里 conftest 把它设 False，等价于旧行为 —— 存量 49 条
        # 验证内容通道的测试就不用逐条改。
        if need_detail is not None:
            _eff_need_detail = bool(need_detail)
        elif _NEED_DETAIL_DEFAULT is not None:
            _eff_need_detail = bool(_NEED_DETAIL_DEFAULT)
        else:
            _eff_need_detail = not bool(
                getattr(settings, "RECALL_GRAPH_ONLY_DEFAULT", True))
        _graph_only = not _eff_need_detail
        # activity 意图即使 need_detail=True 也不该拉向量 ——
        # 它问的是「这个人参与过什么」，内容相似度是纯噪声。
        from memory.core.provenance import GRAPH_ONLY_INTENTS as _GRAPH_ONLY

        if _prov_intent in _GRAPH_ONLY:
            _graph_only = True

        # 「跳过 graph 通道」只针对**活动意图**，不能跟 `_graph_only` 绑。
        #
        # `_graph_only` 现在是默认值（need_detail=False），如果用它决定是否
        # 跑 graph 通道，那普通查询（「关于乌角鲨的事」）就一条候选都没有 ——
        # 实测 materials=0。graph 通道恰恰是图的主路，graph-only 模式下必须跑。
        _skip_graph_channel = _prov_intent in _GRAPH_ONLY

        semantic_on = bool(getattr(settings, "SEMANTIC_EXPAND_ENABLED", False))
        # spec 070：交集查询默认**开** —— 它要求「同时涉及两端」，
        # 天然带约束，不会像 069 的并集那样噪。
        intersection_on = bool(getattr(
            settings, "INTERSECTION_ENABLED", True))
        workers = (3 + (1 if raw_text_on and not _graph_only else 0)
                   + (1 if semantic_on else 0)
                   + (1 if _hier_dir else 0)
                   + (1 if _prov_intent else 0))
        pool = ThreadPoolExecutor(max_workers=workers)
        try:
            futures: dict[str, Any] = {}
            # spec 074：只查图的意图**不注册内容通道** —— 不是调权重。
            #
            # `activity`（某人最近在忙什么）的答案是「此人参与的事件按时间倒序」，
            # 内容通道只会带入噪声（实测 top1 变成「询问小鲸鱼能做什么」）。
            if not _graph_only:
                futures["vector"] = pool.submit(
                    _timed("vector", run_vector))
                futures["bm25"] = pool.submit(_timed("bm25", run_bm25))
            # spec 074：只查图的意图**不再走 `graph` 通道**。
            #
            # `graph` 通道是「按共享实体扩展」，它会把 query 里的
            # 噪声实体（如 `东西`）当成锚点扩展，产出无关候选，
            # 在 RRF 里与 provenance 的正确答案**平票**（都是第 1 名）。
            # 实测：加入 graph 通道后 top1 变成「乌角鲨发了图片…」。
            if not _skip_graph_channel:
                futures["graph"] = pool.submit(
                    _timed("graph", run_graph))
            if raw_text_on and not _graph_only:
                futures["raw_text"] = pool.submit(
                    _timed("raw_text", run_raw_text)
                )
            if semantic_on:
                futures["semantic"] = pool.submit(
                    _timed("semantic", run_semantic)
                )
            # spec 070 修正：交集**不进 RRF**（实测进 RRF 会挤掉 41 条、
            # 新增 0 条 —— 与 069 C 同一个毛病：重复投票稀释排名）。
            # 它改为在 `_finish` 里做「候选补充」，见 `_apply_intersection`。

            # spec 071：层级通道。**可以**进 RRF —— 它返回的是
            # 「只涉及锚点、不涉及另一端」的卡，别的通道找不到，
            # 不构成重复投票。
            if _hier_dir:
                futures["hierarchy"] = pool.submit(
                    _timed("hierarchy", run_hierarchy)
                )
            # spec 071：溯源通道。只在识别到溯源意图时注册 ——
            # 无条件跑会变成噪声源（069 C 的教训）。
            if _prov_intent:
                futures["provenance"] = pool.submit(
                    _timed("provenance", run_provenance)
                )
            done, not_done = wait(futures.values(), timeout=budget / 1000.0)

            for name, future in futures.items():
                if future in not_done:
                    partial = True
                    errors[name] = "budget exhausted"
                    future.cancel()
                    continue
                try:
                    channel_results[name] = future.result()
                except WeaviateStoreError as exc:
                    # Weaviate 是事实源：挂了必须 503，不能当空结果
                    if name in ("vector", "bm25"):
                        raise RecallUnavailableError(f"{name} 通道失败: {exc}") from exc
                    errors[name] = str(exc)
                except Exception as exc:  # noqa: BLE001
                    errors[name] = f"{type(exc).__name__}: {exc}"
                    logger.warning("通道 %s 失败: %s", name, exc)
        finally:
            # 不等未完成的通道：它们各自的 HTTP 超时兜底
            # （向量通道 800ms 由 spec 017 接管；BM25 仍是 client 默认 20s，见 spec 019 非目标）
            pool.shutdown(wait=False, cancel_futures=True)

        # 4) 图通道失败只降级
        degraded = False
        graph_hits = channel_results.get("graph")
        if graph_hits is None or not getattr(graph_hits, "ok", True):
            degraded = True

        # 5) 组装通道排名（空通道直接不放进去——ADR：移除而非补偿）
        #
        # ⚠️ 这里必须先做**绝对相似度闸门**，再交给 RRF。
        # 原因：RRF 只用排名，`normalize_relevance` 又把 top-1 归一成 1.0，
        # 于是「矮子里拔将军」的候选也会拿到接近满分的融合分。绝对余弦是
        # 唯一还能区分「真的像」和「都不像」的信号，只能在融合前用。
        channels: dict[str, list[str]] = {}
        vector_hits = channel_results.get("vector") or []
        bm25_hits = channel_results.get("bm25") or []
        sim_floor = settings.RECALL_VECTOR_MIN_SIM
        kept_vector = [
            h for h in vector_hits
            if h.get("event_id") and float(h.get("score") or 0.0) >= sim_floor
        ]
        dropped_vector = len(vector_hits) - len(kept_vector)
        # BM25 分没有上界，>0 就表示真的命中过词；不设额外阈值
        kept_bm25 = [
            h for h in bm25_hits
            if h.get("event_id") and float(h.get("score") or 0.0) > 0.0
        ]
        if kept_vector:
            channels["vector"] = [h["event_id"] for h in kept_vector]
        if kept_bm25:
            channels["bm25"] = [h["event_id"] for h in kept_bm25]

        # spec 051：原文通道。与摘要 BM25 **分开打分**（两个通道各自排名，
        # RRF 等权融合）—— 塞进同一条 BM25 就是 005 担心的长文本稀释。
        raw_hits = channel_results.get("raw_text") or []
        kept_raw = [
            h for h in raw_hits
            if h.get("event_id") and float(h.get("score") or 0.0) > 0.0
        ]
        if kept_raw:
            channels["raw_text"] = [h["event_id"] for h in kept_raw]
        raw_text_trace: dict[str, Any] = {
            "raw_text_enabled": raw_text_on,
            "raw_text_hits": len(raw_hits),
            "raw_text_kept": len(kept_raw),
        }
        # 图通道是实体扩展，天然带有相关性假设，不额外设闸
        if graph_hits is not None and getattr(graph_hits, "event_ids", None):
            channels["graph"] = list(graph_hits.event_ids)

        # spec 069 C：语义边扩展通道。
        #
        # 它返回的是**已经排好序的 event_id 列表**（分数已乘过边强度），
        # 所以这里不做额外闸门 —— 阈值在 `run_semantic` 里按 confidence 做过了。
        #
        # ⚠️ 这一路**必须显式写进 channels**：channels 是逐通道手工拼的，
        # 只注册 future 不组装的话，通道跑了（channel_ms 有数）却不出现在
        # 结果里 —— 我第一次就是这么漏的，花了半小时才定位。
        sem_hits = channel_results.get("semantic") or []
        if sem_hits:
            channels["semantic"] = list(sem_hits)
        semantic_trace: dict[str, Any] = {
            "semantic_enabled": semantic_on,
            "semantic_hits": len(sem_hits),
        }

        # spec 070 修正：交集不再是通道（见 `_apply_intersection`）。
        intersection_trace: dict[str, Any] = {
            "intersection_enabled": intersection_on,
        }

        # spec 071：层级通道。按从属方向走，返回「只有锚点」的卡。
        hier_ids = channel_results.get("hierarchy") or []
        if hier_ids:
            channels["hierarchy"] = list(hier_ids)
        hierarchy_trace: dict[str, Any] = {
            "hierarchy_direction": _hier_dir or None,
            "hierarchy_hits": len(hier_ids),
        }

        # spec 071：溯源通道（谁参与/谁受伤/谁做的）
        prov_ids = channel_results.get("provenance") or []
        if prov_ids:
            channels["provenance"] = list(prov_ids)
        provenance_trace: dict[str, Any] = {
            "provenance_intent": _prov_intent or None,
            "provenance_hits": len(prov_ids),
            "provenance_seeds": list(_prov_seeds),
            "graph_only": _graph_only,
            "need_detail": _eff_need_detail,
            "original_lookup": _orig_lookup,
            "original_signal": _orig_signal or None,
        }

        # spec 059：收集倒排原始分数，留给「rerank 不可用」时的精排用。
        #
        # `kept_bm25` / `kept_raw` 都带 score —— RRF 只用它们的**名次**，
        # 分数被丢掉了。而 BM25 分含词频/IDF/长度归一化，比「第几名」有信息量，
        # 所以在这里留一份。
        _inverted_scores: dict[str, float] = {}
        try:
            from memory.core.inverted_rerank import collect_scores

            _inverted_scores = collect_scores(kept_bm25, kept_raw)
        except Exception as exc:  # noqa: BLE001 - 收集失败只是少一个增强
            logger.debug("收集倒排分数失败（忽略）: %s", exc)

        # 5.5) A16 chunk 通道（默认关）
        #
        # 长卡会被切成多块各存一个向量。这里查 chunk、每卡保留 N 个高分块，
        # 再把它们的**父 event_id** 并进 vector 通道。
        #
        # 为什么并进 vector 通道而不是新开一个：chunk 命中本质上就是向量相似，
        # 单开一路会引入新的 RRF 权重需要调参。并进 vector 只让「长卡更容易被
        # 召回」，不改变已有排序语义。
        #
        # **失败降级**：chunk 层挂了不影响正常召回（它是召回率的增强，不是必需）。
        chunk_trace: dict[str, Any] = {"chunk_enabled": False}
        if settings.CHUNK_ENABLED:
            chunk_trace = {"chunk_enabled": True, "chunk_hits": 0, "chunk_parents": 0}
            try:
                qvec = encode(query, settings)
                cstore = ChunkStore(settings)
                try:
                    chunk_hits = cstore.search_near_vector(
                qvec, namespace, limit=CHUNK_SEARCH_LIMIT
            )
                finally:
                    cstore.close()
                chunk_trace["chunk_hits"] = len(chunk_hits)
                kept_chunks = keep_top_n(
                    [(h["event_id"], h["score"]) for h in chunk_hits],
                    n=settings.CHUNK_KEEP_PER_EVENT,
                )
                chunk_trace["chunk_parents"] = len(kept_chunks)
                if kept_chunks:
                    merged = list(channels.get("vector", []))
                    for parent, _score in kept_chunks:
                        if parent and parent not in merged:
                            merged.append(parent)
                    channels["vector"] = merged
            except Exception as exc:  # noqa: BLE001
                logger.warning("chunk 召回失败（已降级）: %s", exc)
                chunk_trace["chunk_error"] = type(exc).__name__

        # 5.7) 实体屏蔽（spec 062）：融合**之前**排除涉及被屏蔽实体的卡
        #
        # **为什么在融合之前**：RRF 按名次打分，先融合再过滤会让被屏蔽的卡
        # 占掉位次 —— 屏蔽一个人会连带削弱其他结果。融合前排除，剩下的
        # 卡重新参与排名，位次连续。
        #
        # **零成本**：没配屏蔽时只读一次 SQLite（通常空表），不发 Weaviate 查询。
        block_trace: dict[str, Any] = {"blocked_names": 0, "blocked_events": 0}
        try:
            from memory.services.entity_block import blocked_names

            _blocked = blocked_names(namespace, settings)
            if _blocked:
                # **不要在这里 `from ... import WeaviateStore`** ——
                # 函数内的 import 会让它变成局部变量，遮蔽模块级同名符号，
                # 于是第 212 行的 `WeaviateStore(settings)` 报
                # UnboundLocalError（所有召回全挂）。模块级已导入（第 41 行）。
                _bstore = WeaviateStore(settings)
                try:
                    _blocked_ids = _bstore.event_ids_with_entities(
                        namespace, sorted(_blocked))
                finally:
                    _bstore.close()
                if _blocked_ids:
                    before = sum(len(v) for v in channels.values())
                    channels = {
                        k: [e for e in v if e not in _blocked_ids]
                        for k, v in channels.items()
                    }
                    channels = {k: v for k, v in channels.items() if v}
                    block_trace = {
                        "blocked_names": len(_blocked),
                        "blocked_events": len(_blocked_ids),
                        "blocked_candidates_removed":
                            before - sum(len(v) for v in channels.values()),
                    }
                else:
                    block_trace["blocked_names"] = len(_blocked)
        except Exception as exc:  # noqa: BLE001 - 屏蔽是增强，不能拖垮召回
            logger.warning("屏蔽过滤失败（忽略，按未屏蔽处理）: %s", exc)
            block_trace = {"blocked_error": type(exc).__name__}

        # 通道被闸门清空 → 是「有候选但都不够像」，不是「完全没有」
        gate_filtered = bool(dropped_vector) and not channels
        # 闸门诊断始终上报：排查「为什么召回不到」时第一个要看的就是它
        gate_trace = {
            "vector_min_sim": sim_floor,
            "vector_candidates": len(vector_hits),
            "vector_dropped": dropped_vector,
            "bm25_candidates": len(bm25_hits),
        }
        if not channels:
            # 三个通道一个都没在预算内返回 = 「没等到」，不是「没候选」。
            #
            # 为什么 degraded=True 而不只是 partial：partial 只说「有通道没回来」，
            # 但这次是**全部**没回来，结果完全不可信。也不能抛 503 ——
            # 超时不等于服务挂（真挂已经在上面的 WeaviateStoreError 里 503 了）。
            # **`any(...values())` 而不是 `not channel_results`** ——
            # 通道即使返回空列表也会在 dict 里占一个 key，
            # 只看 dict 非空会把「全部超时」误判成「有候选但都不像」。
            all_timeout = partial and not any(channel_results.values())
            return _finish(
                RecallResult(
                    materials=[],
                    degraded=True if all_timeout else degraded,
                    partial=partial,
                    trace={
                        "empty_reason": (
                            "budget_exhausted"
                            if all_timeout
                            else "below_threshold"
                            if gate_filtered
                            else "no_candidate"
                        ),
                        "channels": {},
                        "errors": errors,
                        "date_range": _range_dict(date_range),
                        "gate": gate_trace,
                        # 可解释性：排查「为什么召回不到」时要能区分
                        # 「没解析出时间」和「解析出来了但我不信」
                        "time_unresolved": time_unresolved,
                        "time_confidence": date_range.confidence,
                    },
                ),
            )

        # 6) RRF 融合
        #
        # ADR C.B4 定的是**等权**（k=60）。`RAW_TEXT_RRF_WEIGHT != 1.0` 时才
        # 传 weights —— 那是对 ADR 的有意偏离，取值必须有实测支撑，
        # 曲线见 config.py 里该字段的注释与 spec 051 的记录。
        _raw_w = float(getattr(settings, "RAW_TEXT_RRF_WEIGHT", 1.0) or 1.0)
        def _rrf_weights(
            chans: dict[str, list[str]],
            raw_w: float,
            prov: str,
            orig: bool,
        ) -> dict[str, float]:
            """按 query 类型给各通道算 RRF 权重（spec 071）。

            ## 用户方案

            > 常规检索的时候图候选降权，溯源类检索的时候图优先

            ## 实测依据

            句子级 47 条含实体 query：图独有候选 106 条，**0 条正确**
            （基线 9.9%）—— 常规检索里图是噪声，该降权。

            溯源类（谁参与/谁受伤/谁做的）答案在 `INVOLVES` 主宾格边上，
            与内容相似无关 —— 该升权，并让 `provenance` 通道主导。
            """
            w: dict[str, float] = {}
            if "raw_text" in chans and raw_w != 1.0:
                w["raw_text"] = raw_w

            if orig:
                # 找原文：图明确降权 —— 实测这类 query 图上独有候选 0% 准确
                if "graph" in chans:
                    w["graph"] = float(getattr(
                        settings, "ORIGINAL_GRAPH_WEIGHT", 0.5))
            elif prov:
                # 溯源：图与主宾格通道主导，内容通道退居次位
                w["graph"] = float(getattr(
                    settings, "PROVENANCE_GRAPH_WEIGHT", 2.5))
                w["provenance"] = float(getattr(
                    settings, "PROVENANCE_CHANNEL_WEIGHT", 3.0))
                # 溯源问的是结构，内容相似的价值有限 —— 略降但不归零
                for c in ("vector", "bm25", "raw_text"):
                    if c in chans:
                        w.setdefault(c, 1.0)
                        w[c] *= 0.6
            else:
                # 常规：图降权（实测独有候选 0% 准确）
                if "graph" in chans:
                    w["graph"] = float(getattr(
                        settings, "NORMAL_GRAPH_WEIGHT", 0.5))
            return w

        ranked = (
            rrf_fuse(channels, weights=_rrf_weights(
                channels, _raw_w, _prov_intent, _orig_lookup))
        )
        # 元数据索引：vector / bm25 / raw_text 都带回完整属性，图通道只给 id
        # 用 kept_* —— 被闸门丢掉的不该再提供元数据（否则图通道会把它救回来）
        #
        # ⚠️ spec 051 踩过：加了 `raw_text` 通道却忘了把它加进这里，
        # 于是「只有原文通道命中」的卡在第 7 步被 `eid in meta` 静默滤掉 ——
        # 表现为「加了通道但只对本来就召回的卡有帮助」，A/C 两种修法都测不出差别。
        meta: dict[str, dict[str, Any]] = {}
        for hit in [*kept_bm25, *kept_vector, *kept_raw]:
            eid = hit.get("event_id")
            if eid and eid not in meta:
                meta[eid] = hit

        # 6.5) 图通道回填元数据（spec 038 A5）
        #
        # 图通道只返回 event_id，没有摘要/时间/重要性。原来这里直接把
        # 「不在 meta 里」的 id 丢掉（第 7 步的过滤），于是**图通道单独命中的卡
        # 永远召不回来** —— 别名展开（路 7）就是典型受害者：
        # 查「王泳」时「王老师」那张卡只可能从图里来，一丢就没了。
        #
        # 回填上限 `GRAPH_META_LIMIT`：图通道最多 50 个 id，全量拉一次
        # 也只是几十次本地 REST，但没必要 —— 排在前面的才是要用的。
        # spec 074：**所有「只给 id」的通道都要回填**。
        #
        # spec 051 踩过一次（原文通道忘了加进来），spec 071 又踩了一次
        # （provenance / hierarchy 只给 id，于是 50 条候选被第 7 步全滤掉，
        # 表现为「通道有数据但 materials=0」）。
        #
        # 列成常量：以后加新的「只给 id」通道时，一眼能看出该改哪里。
        _ID_ONLY_CHANNELS = ("graph", "provenance", "hierarchy")
        graph_ids = [
            eid
            for _ch in _ID_ONLY_CHANNELS
            for eid in (channels.get(_ch) or [])
        ]
        missing = [eid for eid in graph_ids if eid and eid not in meta]
        backfilled = 0
        if missing:
            try:
                for eid in missing[:GRAPH_META_LIMIT]:
                    props = active_store.get_by_event_id(namespace, eid)
                    if not props:
                        continue
                    meta[eid] = {"event_id": eid, **props}
                    backfilled += 1
            except Exception as exc:  # noqa: BLE001 - 回填失败只降级
                logger.warning("图通道元数据回填失败（已降级）: %s", exc)

        # 7) 打分：RRF 归一 → 时效 × 重要性
        ranked = [(eid, s) for eid, s in ranked if eid in meta]
        if not ranked:
            return _finish(
                RecallResult(
                    materials=[],
                    degraded=degraded,
                    partial=partial,
                    trace={
                        "empty_reason": "no_candidate",
                    "time_unresolved": time_unresolved,
                    "time_confidence": date_range.confidence,
                        "channels": {k: len(v) for k, v in channels.items()},
                        "errors": errors,
                        "note": "图通道命中的 id 没有元数据（P0 限制）",
                    },
                ),
            )

        # exact 别名命中的卡：**强制保留**（spec 038 REQ-2 / A5）
        #
        # 别名是用户亲口说的等价关系（`称呼王泳为王老师`），不是模型猜的。
        # 这类卡常常只从图通道来（摘要里没有查询词），RRF 分天然低，
        # 会被 `MIN_SCORE` 当「不相关」丢掉 —— 但用户查「王泳」时，
        # 「王老师」名下的卡正是他要的。按 D7 的硬信号口径，它们是
        # `forced`，允许突破条数上限（overflow 会如实上报）。
        exact_alias_ids: set[str] = set()
        if graph_hits is not None:
            for hit in getattr(graph_hits, "alias_hits", ()) or ():
                if getattr(hit, "label", "") == "exact":
                    # 别名两侧的名字都可能出现在事件边里，保守起见把两侧都算上
                    exact_alias_ids.add(getattr(hit, "canonical", ""))
                    exact_alias_ids.add(getattr(hit, "alias", ""))
        # 把「名字」换成「事件 id」：图通道已经返回了这些卡
        exact_alias_event_ids: set[str] = set()
        if exact_alias_ids:
            for eid in channels.get("graph", []):
                props = meta.get(eid) or {}
                names = {
                    str(props.get("summary") or ""),
                }
                if any(n and any(a and a in n for a in exact_alias_ids) for n in names):
                    exact_alias_event_ids.add(eid)
            # 退一步：图通道给的 id 本就来自别名展开，无法逐条归因时全部保留
            if not exact_alias_event_ids:
                exact_alias_event_ids = set(channels.get("graph", []))

        norm = normalize_relevance([s for _, s in ranked])
        scored: list[Candidate] = []
        for (eid, _), rel in zip(ranked, norm):
            item = meta[eid]
            delta_days = _days_since(item.get("date_start"), base_day)
            final = weighted_score(
                rel,
                delta_days=delta_days,
                importance=_clamp01(item.get("importance")),
                w_time_base=settings.W_TIME_BASE,
                w_imp_base=settings.W_IMP_BASE,
                half_life_days=settings.RECENCY_HALF_LIFE_DAYS,
            )
            forced = (
                bool(item.get("pinned"))
                or bool(item.get("unresolved"))
                or eid in exact_alias_event_ids
            )
            scored.append(
                Candidate(
                    event_id=eid,
                    score=final,
                    tokens=_estimate_tokens(item.get("summary") or ""),
                    forced=forced,
                )
            )

        scored.sort(key=lambda c: (-c.score, c.event_id))

        # 8) 空结果判定（ADR：最高分低于阈值也算空）
        top = scored[0].score if scored else 0.0
        if not scored or top < settings.RECALL_EMPTY_THRESHOLD:
            return _finish(
                RecallResult(
                    materials=[],
                    degraded=degraded,
                    partial=partial,
                    trace={
                        "empty_reason": "below_threshold",
                    "time_unresolved": time_unresolved,
                    "time_confidence": date_range.confidence,
                        "top_score": round(top, 4),
                        "threshold": settings.RECALL_EMPTY_THRESHOLD,
                        "channels": {k: len(v) for k, v in channels.items()},
                        "errors": errors,
                    },
                ),
            )

        # 8.5) rerank 精排（A27）
        #
        # **位置**：RRF 融合之后、动态 K 截断之前 —— 截断后再 rerank 没有意义，
        # 候选已经丢了。
        #
        # **失败不抛**：rerank 是增强项，挂了就退回 RRF 顺序继续，整体仍是 200。
        # 这是 ADR A27 的核心断言（kill 服务后材料集非空 + trace 标 skipped）。
        # `RERANK_CANDIDATES` 真的在这里生效：rerank 是 CPU 上的昂贵操作，
        # 候选越多越慢（实测每批 ~0.3s）。截断后再送，不是只写个配置放着。
        # spec 074：**只查图的意图跳过 rerank**。
        #
        # rerank 是 cross-encoder，打的是「query 与 summary 的内容相似度」。
        # 而「便携式最近在忙什么东西」要的是**结构**（他参与过哪些事）——
        # 答案卡「便携式说内穿不稳定」不含「忙」「最近」，内容相似度不高，
        # 会被压到阈值以下，最终 materials=0（实测）。
        #
        # 结构命中不需要内容重排：provenance 已经按时间倒序排好了。
        rerank_pool = [] if _graph_only else scored[: settings.RERANK_CANDIDATES]
        rerank_result = rerank(
            query,
            [
                (c.event_id, str(meta.get(c.event_id, {}).get("summary") or ""))
                for c in rerank_pool
            ],
            settings=settings,
            client=rerank_client,
        )
        if not rerank_result.skipped and rerank_result.scores:
            # **必须换分数，改 list 顺序没用。**
            # `decide_k` 的 docstring 明说「顺序不限，本函数自己排」，
            # 而 `Candidate` 是 frozen —— 所以只能 replace 出一个新候选。
            #
            # 代价：阈值（min_score / drop_ratio / gap_ratio）之后是在
            # **rerank 分的尺度**上判断，不再是 RRF 分。两套分数不能混用于
            # 同一个排序，只能整套换掉。
            #
            # **必须归一化到「最高分 = 1.0」**：TEI 的 rerank 分是 sigmoid 后
            # 的概率，实测同一批候选只有 0.057 / 0.048 / 0.00002 这个量级，
            # 而 `RECALL_COUNT_MIN_SCORE` 是 0.5 —— 直接替换会让 `decide_k`
            # 第 2 步「绝对过滤」把材料全砍光，召回变空。
            #
            # 归一化不是凑数：rerank 分是 **per-query 的相对信号**，
            # 不同 query 的 logit 分布没有可比性，绝对值本就不该直接比阈值。
            # 归一化后 min_score=0.5 的语义变成「保留达到最高分 50% 的候选」，
            # 这正是「相对相关度」的本意。
            peak = max(rerank_result.scores.values())
            norm = {
                eid: (score / peak if peak > 0 else 0.0)
                for eid, score in rerank_result.scores.items()
            }
            scored = [
                replace(c, score=norm[c.event_id]) if c.event_id in norm else c
                for c in scored
            ]

        # 8.6) 倒排精排（spec 059）：rerank 没生效时用 BM25 分数重排
        #
        # **与 rerank 互斥**：cross-encoder 能做真正的语义交互，倒排只能做
        # 字面词频。rerank 成功就不该再有倒排插嘴（两套分数尺度不能叠）。
        _inv_trace: dict[str, Any] = {"inverted_rerank": False}
        if (
            getattr(settings, "INVERTED_RERANK_ENABLED", False)
            and not _graph_only
            and not (not rerank_result.skipped and rerank_result.scores)
        ):
            try:
                from memory.core.inverted_rerank import rerank_by_inverted

                scored, _inv_trace = rerank_by_inverted(
                    scored,
                    inverted_scores=_inverted_scores,
                    mix=float(getattr(settings, "INVERTED_RERANK_MIX", 0.5)),
                )
            except Exception as exc:  # noqa: BLE001 - 增强项，挂了退回 RRF 顺序
                logger.warning("倒排精排失败（退回 RRF 顺序）: %s", exc)
                _inv_trace = {"inverted_rerank": False,
                              "inverted_error": type(exc).__name__}

        # 9) 动态 K
        decision = decide_k(
            scored,
            budget_tokens=settings.CONTEXT_TOKEN_BUDGET,
            min_k=settings.RECALL_TOP_K_MIN,
            max_k=settings.RECALL_TOP_K_MAX,
            # spec 074：只查图时不做内容阈值过滤（结构命中无内容分数可言）
            min_score=(0.0 if _graph_only
                       else settings.RECALL_COUNT_MIN_SCORE),
            drop_ratio=settings.RECALL_DROP_RATIO,
            gap_ratio=settings.RECALL_GAP_RATIO,
        )
        by_id = {c.event_id: c for c in scored}
        materials = [_material(meta[eid], by_id[eid]) for eid in decision.selected]

        # 9.5) spec 051：把原文细节带进材料（开关关闭时零动作）
        # spec 071：**默认不附原文** —— 用户判断：
        # 「查图查出来的广度应该足够……只有需要细节补充完善某事时，
        #  才应当查原文，原文数据量相对较大，也会增加回复时参考的数据量」。
        #
        # 所以只有「找原文」或「要细节」时才把原文带进材料。
        # spec 075：附原文也由 `need_detail` 决定（不再靠关键词猜）。
        #
        # 之前用 `needs_detail(query)` 判「详细/原文/展开」这类词 ——
        # 用户这次明确：意图判定应该是**入参**，调用方说了算。
        _want_detail = _eff_need_detail
        _detail_signal = "need_detail" if _want_detail else ""

        if _want_detail:
            raw_material_trace = _attach_raw_quotes(
                materials, namespace=namespace, settings=settings)
            raw_material_trace["detail_carried"] = True
            raw_material_trace["detail_signal"] = _detail_signal or None
        else:
            # **默认路径**：只给摘要。原文会让回复的参考数据量暴涨，
            # 而日常聊天不需要那么多字（用户判断）。
            raw_material_trace = {
                "raw_text_budget_chars": 0,
                "raw_text_used_chars": 0,
                "with_raw": 0,
                "summary_only": len(materials),
                "detail_carried": False,
                "detail_signal": None,
            }

        # 10) 召回计数回写（A13 / A19）
        # 只有进了返回集 **且** 分数达标才算「被用过」——
        # 低分条目即使返回也不能因此获得留存豁免。
        if counter is not None:
            try:
                counter.record_many(
                    namespace,
                    [(m["event_id"], m["score"]) for m in materials],
                    min_score=settings.RECALL_COUNT_MIN_SCORE,
                    now=moment,
                )
            except Exception as exc:  # noqa: BLE001 - 计数是派生数据，不影响召回
                logger.warning("召回计数回写失败（已忽略）: %s", exc)

        return _finish(
            RecallResult(
                materials=materials,
                degraded=degraded,
                partial=partial,
                trace={
                    "empty_reason": None,
                    "time_unresolved": time_unresolved,
                    "time_confidence": date_range.confidence,
                    "top_k_decision": decision.to_trace(),
                    "channels": {k: len(v) for k, v in channels.items()},
                    "errors": errors,
                    "date_range": _range_dict(date_range),
                    "gate": gate_trace,
                    **chunk_trace,
                    # spec 051：原文通道的命中/留存计数（关掉时 enabled=false）
                    **raw_text_trace,
                    **raw_material_trace,
                    # spec 062：屏蔽过滤的可解释性 —— 过滤了多少名字/多少卡
                    **block_trace,
                    # spec 069 C：语义扩展通道的可解释性
                    **semantic_trace,
                    # spec 070：交集通道的可解释性
                    **intersection_trace,
                    # spec 071：层级通道的可解释性
                    **hierarchy_trace,
                    # spec 071：溯源通道的可解释性
                    **provenance_trace,
                    # spec 059：倒排精排有没有真的起作用 —— 看 inverted_covered
                    # （多少候选带 BM25 分）。为 0 说明倒排在这一查里没话语权。
                    **_inv_trace,
                    **rerank_result.to_trace(),
                },
            ),
        )
    finally:
        # 超目标告警放 finally 而不是 return 前：慢到超时抛异常的查询**也是慢查询**，
        # 更需要被看见。这里独立再算一次总耗时（与 _finish 的差一个 trace 写入，可忽略）。
        _total_ms = (time.monotonic() - t0) * 1000
        _limit = settings.COLD_QUERY_P95_MS
        # `<= 0` = 关闭告警（沿用项目「0 = 关信号」约定）。
        # 不这么写的话 0 会变成「0ms 目标、每次查询都告警」，把日志淹掉。
        if _limit > 0 and _total_ms > _limit:
            logger.warning(
                "冷查询耗时超目标 | %.0fms > %dms | 通道 %s",
                _total_ms,
                _limit,
                {k: round(v) for k, v in channel_ms.items()} or "(无)",
            )
        if owns_store:
            active_store.close()


# ---------------- 辅助 ----------------


def _with_trace(
    result: RecallResult,
    *,
    trace_store: Any | None,
    namespace: str,
    query: str,
) -> RecallResult:
    """记一次返回快照并附上 `trace_id`。

    空结果**也要记** —— 否则 LLM 无法上报「这次一条都没用」，
    而「召回了却没用」恰恰是有价值的负反馈。

    落库失败只 warn：trace 是辅助数据，不能因为它挂掉就毁掉整次召回。
    """
    if trace_store is None:
        return result
    ids = [
        m.get("event_id")
        for m in result.materials
        if isinstance(m, dict) and m.get("event_id")
    ]
    try:
        result.trace_id = trace_store.record_trace(
            namespace=namespace, query=query, material_ids=ids
        )
    except Exception as exc:  # noqa: BLE001 - 凭据是派生数据
        logger.warning("召回 trace 落库失败（已忽略）: %s", exc)
    return result


def _default_embedder(text: str, settings: Settings):
    from memory.services.embedding import embed_one

    return embed_one(text, settings)


def _clamp01(value: Any) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    return min(1.0, max(0.0, num))


def _days_since(date_start: Any, today: date) -> float:
    """date_start 距今多少天；解析失败按 0 处理（不额外惩罚）。"""
    if not date_start:
        return 0.0
    text = str(date_start)[:10]
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        return 0.0
    return max(0.0, (today - parsed).days)


def _estimate_tokens(text: str) -> int:
    """粗略 token 估算：中文约 1 字 1 token，英文 4 字符 1 token。

    P0 不引入 tokenizer（会拖进 transformers 依赖），
    估得偏保守即可——预算的作用是防止爆窗，不是精确计费。
    """
    if not text:
        return 0
    chinese = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - chinese
    return chinese + max(1, other // 4)


def _range_dict(r: DateRange) -> dict[str, Any]:
    return {
        "start": r.start.isoformat(),
        "end": r.end.isoformat() if r.end else None,
        "confidence": r.confidence,
        "matched": r.matched,
    }


def _attach_raw_quotes(
    materials: list[dict[str, Any]],
    *,
    namespace: str,
    settings: Any,
) -> dict[str, Any]:
    """把原文细节带进材料（spec 051）。

    ## 分配策略：按分数贪心，不是均分

        1. 先扣掉所有摘要占用的预算（摘要永不被原文挤掉）
        2. 剩余预算从**最高分材料**开始逐条装满，每条上限 RAW_MATERIAL_MAX_CHARS
        3. 轮到某条预算不够 → 该条只给摘要，不再往更低分走

    为什么不均分：材料按相关度排，第 1 条比第 5 条更可能是用户要的东西。
    均分等于「人人都饿着」—— 高分那条也被砍，而它本可以完整给出。
    也**不做「每人切一半」**：半句话比没有更误导，LLM 会拿半句当完整证据。

    Returns:
        trace 用计数；开关关闭时原样返回零值。
    """
    from memory.services import raw_text_index as R

    trace: dict[str, Any] = {
        "raw_text_budget_chars": 0,
        "raw_text_used_chars": 0,
        "with_raw": 0,
        "summary_only": 0,
    }
    if not materials or not R.enabled(settings):
        return trace

    # 摘要优先：先扣掉所有摘要的预算（中文约 1 字 1 token，与 _estimate_tokens 同口径）
    summary_tokens = sum(_estimate_tokens(m.get("summary") or "") for m in materials)
    budget_chars = max(0, int(settings.CONTEXT_TOKEN_BUDGET) - summary_tokens)
    trace["raw_text_budget_chars"] = budget_chars
    if budget_chars <= 0:
        # **字段恒存在**：调用方不该区分「没有这个键」和「没给原文」
        for m in materials:
            m["raw_quotes"] = []
            m["raw_truncated"] = False
        trace["summary_only"] = len(materials)
        return trace

    # 一次批量取（禁 N+1）：所有材料的 quote_id 合成一次 IN 查询
    wanted: list[str] = []
    for m in materials:
        wanted.extend(m.get("raw_quote_ids") or [])
    try:
        from memory.services.raw_quote import RawQuoteStore, db_path_from_settings

        store = RawQuoteStore(db_path_from_settings(settings))
        by_id = store.text_map(namespace, wanted)
    except Exception as exc:  # noqa: BLE001 - 拿不到就只给摘要
        logger.warning("原文细节获取失败（降级为只给摘要）: %s", exc)
        trace["summary_only"] = len(materials)
        return trace

    # 贪心：按分数从高到低
    order = sorted(
        range(len(materials)), key=lambda i: -float(materials[i].get("score") or 0.0)
    )
    cap = R.material_max_chars(settings)
    left = budget_chars
    for i in order:
        m = materials[i]
        qids = m.get("raw_quote_ids") or []
        texts_of_card = [by_id[q] for q in qids if q in by_id]
        quotes, used, truncated = R.material_quotes(
            texts_of_card, max_chars=cap, budget_left=left
        )
        if quotes:
            m["raw_quotes"] = quotes
            m["raw_truncated"] = truncated
            left -= used
            trace["with_raw"] += 1
            trace["raw_text_used_chars"] += used
        else:
            # 留空数组 + false：与「这张卡本来就没有原文」区分靠 raw_quote_ids 是否为空
            m["raw_quotes"] = []
            m["raw_truncated"] = False
            trace["summary_only"] += 1
    return trace


def _material(hit: dict[str, Any], cand: Candidate) -> dict[str, Any]:
    return {
        "event_id": cand.event_id,
        "summary": hit.get("summary"),
        "date_start": hit.get("date_start"),
        "importance": hit.get("importance"),
        "pinned": hit.get("pinned"),
        "unresolved": hit.get("unresolved") or [],
        # spec 051：原文 id 必须进材料 ——
        # 踩过：`_material` 原来是白名单，`raw_quote_ids` 没在里面，
        # 于是 `_attach_raw_quotes` 读到的永远是空列表，**材料里一条原文都带不出来**，
        # 而 trace 显示「预算 2945 字 / 用了 0 字」，看起来像预算逻辑坏了。
        "raw_quote_ids": hit.get("raw_quote_ids") or [],
        "score": round(cand.score, 6),
        "tokens": cand.tokens,
        "forced": cand.forced,
    }
