"""D7 遗忘策略：三桶分流的纯函数层。

ADR 的立场很硬：**LRU 只作用于派生层，事实层永不物理删除**（N4）。
所以这里的"遗忘"只是**分类**，不是删除——分类结果交给人工或后续流程。

三桶优先级（顺序即安全等级）：

1. **PROTECTED** —— 五类硬信号、宽限期、活跃条目
2. **SAFE_TO_DELETE** —— 淘汰条件同时满足
3. **NEED_REVIEW** —— importance 偏高但没被硬信号保护

两个容易写错的点：

- **A11 宽限期优先于淘汰**：新条目即使没被召回也不进删除桶，
  否则刚写入的卡会被立刻扫掉。
- **`importance` 不自动豁免**（D7）：importance 是写入时 LLM 的自评，
  不可靠，只能进 NEED_REVIEW 让人看。不能拿它做一票否决。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

#: 桶名（与 ADR 4.6/4.7 的返回结构一致）
#: 情感卷入阈值（spec 053）：达到这个值就进 NEED_REVIEW，不自动清理。
#:
#: **不分正负** —— 极度厌恶的东西也该留着（你会想知道「我为什么讨厌他」）。
#: 比 `entity_attention.TIER_HIGH`（0.7）低 —— 只要明确表达了强烈情绪，
#: 就该拦一下自动清理，不必等到「最强烈的」。
PROTECT_ATTENTION = 0.5

BUCKET_PROTECTED = "PROTECTED"
BUCKET_NEED_REVIEW = "NEED_REVIEW"
BUCKET_SAFE_TO_DELETE = "SAFE_TO_DELETE"

#: retention 取值里视为"永不淘汰"的两档
PERMANENT_RETENTIONS = frozenset({"protected", "permanent"})


@dataclass(frozen=True)
class ForgetCandidate:
    """参与遗忘分类的一条事件卡。字段够用即可，不引入 ORM 模型。"""

    event_id: str
    importance: float = 0.0
    recall_count: int = 0
    created_at: date | None = None
    last_recalled_at: date | None = None
    retention: str = "normal"
    pinned: bool = False
    unresolved: list[str] = field(default_factory=list)
    #: 图结构位置（A10 第 4 类硬信号）：`:Event` 节点的入边 + 出边数。
    #: 默认 0 = 图查询不可用或该卡没建图节点，**不触发保护**（宁可漏保护，
    #: 也不让一次图抖动把所有卡都锁成永久保留）。
    graph_degree: int = 0
    #: 被有效引用次数（A10 第 5 类硬信号）：`confirmed_by_use` 累计值。
    #: 默认 0 = 从未被引用，不触发保护。
    confirmed_by_use: int = 0
    #: 这张卡涉及的最高实体关注度（spec 053）。默认 0 = 没配过，不触发。
    #:
    #: **与 `importance` 独立**：一条卡可能 importance 很低（当时看着是琐事），
    #: 但涉及你在意的人（「小张说他妈住院了」）—— 这种不该被当垃圾清掉。
    attention: float = 0.0
    #: 事件级邻域（spec 022）：通过共享实体能到达的**其它 Event** 数量。
    #:
    #: `None` 有明确含义：**图不可用**，此时一律不判孤岛。
    #: 不能当成 0 处理 —— 那等于「查不了」=「全部孤立」= 图抖动时全员加速淘汰。
    neighbor_events: int | None = None
    #: 人工裁决（D5 resolve）。`None` = 还没人看过；`keep` / `delete` 都是终局。
    review_verdict: str | None = None
    #: 仅用于管理接口展示，不参与分桶判定
    summary: str | None = None


@dataclass(frozen=True)
class ForgetVerdict:
    """单条卡的分桶结论。`reason` 必须可解释，进周报。"""

    event_id: str
    bucket: str
    reason: str
    idle_days: int
    age_days: int

    @property
    def deletable(self) -> bool:
        return self.bucket == BUCKET_SAFE_TO_DELETE


@dataclass(frozen=True)
class SweepReport:
    """一次扫描的汇总。P0 只出报告，`dry_run=false` 直接拒绝。"""

    buckets: dict[str, int]
    verdicts: list[ForgetVerdict]
    dry_run: bool

    def by_bucket(self, bucket: str) -> list[ForgetVerdict]:
        return [v for v in self.verdicts if v.bucket == bucket]


def _days_between(later: date, earlier: date | None) -> int:
    if earlier is None:
        return 0
    return max(0, (later - earlier).days)


def classify(
    candidate: ForgetCandidate,
    *,
    today: date,
    idle_days: int,
    min_recalls: int,
    grace_days: int,
    protect_importance: float,
    graph_hub_degree: int = 8,
    confirmed_min: int = 2,
    island_max_neighbors: int = 0,
    island_min_events: int = 50,
    namespace_events: int = 0,
) -> ForgetVerdict:
    """把一条卡分进三桶之一。

    Args:
        candidate: 待分类的卡。
        today: 今天。
        idle_days: 空闲阈值（`FORGET_IDLE_DAYS`）。
        min_recalls: 召回次数阈值（`FORGET_MIN_RECALLS`）。
        grace_days: 宽限期（`FORGET_GRACE_DAYS`）。
        protect_importance: importance 灰区阈值（`PROTECT_IMPORTANCE_REVIEW`）。
        graph_hub_degree: 图枢纽阈值（`GRAPH_HUB_DEGREE`），A10 第 4 类硬信号。
        confirmed_min: 有效引用阈值（`CONFIRMED_MIN`），A10 第 5 类硬信号。

    Returns:
        ForgetVerdict。
    """
    if idle_days < 0 or min_recalls < 0 or grace_days < 0:
        raise ValueError("idle_days / min_recalls / grace_days 不能为负")
    if not 0.0 <= protect_importance <= 1.0:
        raise ValueError(f"protect_importance 必须在 [0,1]：{protect_importance}")
    if graph_hub_degree < 0 or confirmed_min < 0:
        raise ValueError("graph_hub_degree / confirmed_min 不能为负")
    if island_max_neighbors < 0 or island_min_events < 0:
        raise ValueError("island_max_neighbors / island_min_events 不能为负")

    created = candidate.created_at or today
    age = _days_between(today, created)
    # 从没被召回过 → 空闲从创建那天算起
    idle = _days_between(today, candidate.last_recalled_at or created)

    def verdict(bucket: str, reason: str) -> ForgetVerdict:
        return ForgetVerdict(
            event_id=candidate.event_id,
            bucket=bucket,
            reason=reason,
            idle_days=idle,
            age_days=age,
        )

    # ---- 1) 人工裁决 `keep`：只加强保护，放最前无风险 ----
    if candidate.review_verdict == "keep":
        return verdict(BUCKET_PROTECTED, "manual_keep")

    # ---- 2) 五类硬信号 → 绝对保护 ----
    if candidate.pinned:
        return verdict(BUCKET_PROTECTED, "pinned")
    if candidate.retention in PERMANENT_RETENTIONS:
        return verdict(BUCKET_PROTECTED, f"retention={candidate.retention}")
    if candidate.unresolved:
        return verdict(BUCKET_PROTECTED, "unresolved")
    # 第 4 类：图结构位置。阈值 > 0 才启用 —— 配 0 等于关掉这条信号，
    # 而不是「所有卡 degree 都 >= 0 于是全被保护」。
    if graph_hub_degree > 0 and candidate.graph_degree >= graph_hub_degree:
        return verdict(BUCKET_PROTECTED, "graph_hub")
    # 第 5 类：有效引用次数。同样 0 表示关闭。
    if confirmed_min > 0 and candidate.confirmed_by_use >= confirmed_min:
        return verdict(BUCKET_PROTECTED, "confirmed_by_use")

    # ---- 3) 人工裁决 `delete`：**不推翻硬信号**，放在它们之后 ----
    # 为什么不在最前：一次误点不该能删掉 pinned / 有未决事项的卡。
    # 人判「可删」只是把卡送进 SAFE_TO_DELETE，真正删除还要过 4.7 的扫描，
    # 两道缓冲都在，不靠单点决定。
    if candidate.review_verdict == "delete":
        return verdict(BUCKET_SAFE_TO_DELETE, "manual_delete")

    # ---- 4) 宽限期（A11）：新卡不进任何删除桶 ----
    # 注意这里**同时**要求 recall_count == 0：已经被召回过的新卡是活跃的，
    # 走后面的分支也一样安全，但这里提前返回能省一次判断。
    if age <= grace_days and candidate.recall_count == 0:
        return verdict(BUCKET_PROTECTED, "grace_period")

    # ---- 5) importance 灰区 → 人工看 ----
    # **必须在淘汰条件之前判**：否则 importance 高的卡会被直接扫进 SAFE_TO_DELETE，
    # 一个不可靠的自评分就沉默地导致删除——正是 D7 要避免的。
    # 注意这不是"豁免"（豁免=自动保留），而是升级为人工裁决。
    if candidate.importance >= protect_importance:
        return verdict(BUCKET_NEED_REVIEW, "high_importance")
    # ---- 5b) 涉及高关注实体 → 人工看（spec 053 第②层）----
    # 与 importance 同级但独立判：关注的是「这个人」，不是「这条有多重要」。
    if candidate.attention >= PROTECT_ATTENTION:
        return verdict(BUCKET_NEED_REVIEW, "high_attention")

    # ---- 5.5) 孤岛判定（spec 022）----
    #
    # 孤岛 = 在**事件图**里几乎走不到别的事件。
    # 效果只是把「多久算久」的门槛减半，**不新增删除路径** ——
    # 下面步骤 6 的四个条件一个都不少，孤岛只是让 idle 更快达标。
    #
    # 三重保护，缺一条都会在冷启动阶段误伤：
    #   ① `island_max_neighbors=0` 默认关闭（与 graph_hub_degree 的 0=关 一致）
    #   ② `namespace_events < island_min_events` 时不判 —— 数据少时的孤立
    #      不是孤岛，是还没积累
    #   ③ `neighbor_events is None` 时不判 —— 图不可用不能当成「没有邻居」
    island = False
    if (
        island_max_neighbors > 0
        and namespace_events >= island_min_events
        and candidate.neighbor_events is not None
        and candidate.neighbor_events <= island_max_neighbors
    ):
        island = True

    # `max(1, ...)` 不是防御性编程，是修一个真实的边界 bug：
    # `idle_days=1` 时 `1 // 2 == 0`，门槛归零后 `idle >= 0` 永远成立，
    # 连**刚刚被召回过的**孤岛卡都会被判淘汰（实测复现过）。
    #
    # `idle_days == 0` 保持原样：那是既有的「立即」语义（虽然 ADR 没明说），
    # 孤岛不该改变它 —— 要改得单独议，不能顺手改。
    if island and idle_days > 0:
        effective_idle_days = max(1, idle_days // 2)
    else:
        effective_idle_days = idle_days

    # ---- 6) 淘汰条件：四个必须**同时**满足 ----
    if (
        idle >= effective_idle_days
        and candidate.recall_count < min_recalls
        and age > grace_days
        and candidate.retention == "normal"
    ):
        return verdict(BUCKET_SAFE_TO_DELETE, "island_and_unrecalled" if island else "idle_and_unrecalled")

    # ---- 7) 其余：活跃但不够老 → 保护 ----
    return verdict(BUCKET_PROTECTED, "active")


def sweep(
    candidates: list[ForgetCandidate],
    *,
    today: date,
    idle_days: int,
    min_recalls: int,
    grace_days: int,
    protect_importance: float,
    graph_hub_degree: int = 8,
    confirmed_min: int = 2,
    island_max_neighbors: int = 0,
    island_min_events: int = 50,
    namespace_events: int = 0,
    dry_run: bool = True,
) -> SweepReport:
    """批量分类，产出分桶报告。

    P0 阶段 `dry_run=False` 会被**拒绝**（A12：误删率闸门未过之前不允许自动删）。
    这里用 ValueError 表达，调用方映射成 HTTP 400。
    """
    if not dry_run:
        raise ValueError(
            "P0 不允许 dry_run=false：误删率闸门（A12）未通过前只出报告"
        )

    verdicts = [
        classify(
            c,
            today=today,
            idle_days=idle_days,
            min_recalls=min_recalls,
            grace_days=grace_days,
            protect_importance=protect_importance,
            graph_hub_degree=graph_hub_degree,
            confirmed_min=confirmed_min,
            island_max_neighbors=island_max_neighbors,
            island_min_events=island_min_events,
            namespace_events=namespace_events,
        )
        for c in candidates
    ]
    buckets = {BUCKET_PROTECTED: 0, BUCKET_NEED_REVIEW: 0, BUCKET_SAFE_TO_DELETE: 0}
    for v in verdicts:
        buckets[v.bucket] = buckets.get(v.bucket, 0) + 1
    return SweepReport(buckets=buckets, verdicts=verdicts, dry_run=True)
