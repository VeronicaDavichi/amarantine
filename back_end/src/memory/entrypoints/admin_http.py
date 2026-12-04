"""Admin HTTP 入口（人工通道）。

ADR 4.0 的双入口约定：**MCP stdio 给 LLM，Admin HTTP 给人**。
这里只放人要做的事 —— 看复核队列、手工遗忘、跑扫描报告。
LLM 的写入/召回一律走 MCP，不从这里进。

安全基线：
- 只监听 `127.0.0.1`（`ADMIN_HOST`），不暴露到局域网
- 除 `/health` 外全部要求 `Authorization: Bearer <ADMIN_TOKEN>`
- `ADMIN_TOKEN` 没配就**拒绝启动**，不给"忘了配就等于无认证"的机会

P0 边界：`POST /admin/forget/sweep` 只接受 `dry_run=true`（A12）。
"""

from __future__ import annotations

import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import asynccontextmanager, suppress
from datetime import date, datetime, timedelta, timezone
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

import uvicorn
from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from memory.config import Settings, load_settings
from memory.core.guards import GuardError
from memory.services.commit import CommitError, run_commit
from memory.services.embedding import EmbeddingError
from memory.services.forget_scan import scan
from memory.services.vocab_version import VocabRegistry, effective_vocab
from memory.core.forget_policy import (
    BUCKET_NEED_REVIEW,
    BUCKET_PROTECTED,
    BUCKET_SAFE_TO_DELETE,
    ForgetCandidate,
    classify,
    sweep,
)
from memory.services.alias_apply import (
    resolve_event_aliases,
    resolve_namespace_aliases,
)
from memory.services.entity_edit import (
    EditResult,
    merge_entities,
    rebind_event_entity,
    rename_entity,
    split_entity,
)
from memory.services.forget import (
    ADMIN_REASONS,
    ALLOWED_REASONS,
    ForgetError,
    forget_event,
)
from memory.services.feedback import FeedbackError, TraceNotFoundError, submit_feedback
from memory.services.label_review import LabelReviewQueue, queue_from_settings
from memory.services.recall import RecallUnavailableError, recall
from memory.services.recall_count import RecallCounter, db_path_from_settings
from memory.services.recall_trace import trace_store_from_settings
from memory.services.raw_quote import (
    JOB_QUEUED,
    JOB_REJECTED,
    IngestJobStore,
    RawQuoteStore,
    normalize_turn,
    quote_id_for,
    run_ingest,
)
from memory.services.weaviate_store import WeaviateStore, WeaviateStoreError

logger = logging.getLogger("memory.admin")

#: `GET /raw` 反查事件卡时一次最多扫多少条。
#:
#: 超过这个数 `event_ids` 就可能不全，响应里的 `truncated` 会为 true。
#: 与 `POST /admin/archive` 的扫描上限是同一类取舍，所以两边都用 `scanned`
#: 告诉调用方「这个结论建立在多少条之上」。
_RAW_SCAN_LIMIT = 5000

#: `GET /admin/events` 一次最多拉多少条。分页在应用层做 ——
#: Weaviate 的 `Get` 不支持 offset，与其假装支持，不如一次拉回来再切。
_EVENTS_SCAN_LIMIT = 5000

#: 前端静态页目录（`/ui`）。跟代码放一起，pip 安装时也会带上。
_WEB_DIR = Path(__file__).parent / "web"

#: 允许的 bucket 取值（A24：NEED_REVIEW 与 LABEL_REVIEW 是两条队列，禁止混用）
ALLOWED_BUCKETS = (BUCKET_NEED_REVIEW, BUCKET_PROTECTED, BUCKET_SAFE_TO_DELETE)



# ---------------------------------------------------------------- 报文模型


class ForgetRequest(BaseModel):
    event_id: str = Field(min_length=1)
    reason: str = "user_forget"
    #: 不填则用 `MEMORY_NAMESPACE`
    namespace: str | None = None


class ForgetResponse(BaseModel):
    event_id: str
    forgotten: bool
    reason: str


class SweepRequest(BaseModel):
    dry_run: bool = True
    limit: int = Field(default=200, ge=1, le=1000)
    #: 不填则用 `MEMORY_NAMESPACE`
    namespace: str | None = None


class ReviewItem(BaseModel):
    event_id: str
    bucket: str
    reason: str
    idle_days: int
    age_days: int
    summary: str | None = None


class ReviewResponse(BaseModel):
    bucket: str
    items: list[ReviewItem]
    total: int


class SweepResponse(BaseModel):
    buckets: dict[str, int]
    dry_run: bool
    sample: list[ReviewItem]
    #: A10：图查询失败时为 true。此时 `graph_degree` 一律按 0 处理，
    #: 「图枢纽」这条硬信号**本次未生效** —— 必须显式告诉调用方，
    #: 否则报告看起来一切正常，实则少了一类保护。
    graph_degraded: bool = False


class VocabResponse(BaseModel):
    """A23：词表 + 版本号。"""

    version: str
    vocab: list[str]
    count: int


# ---- 别名推断（P2：把描述性声明解析成具体名字）----


class AliasResolveRequest(BaseModel):
    #: 不填则扫整个命名空间
    event_id: str | None = None
    namespace: str | None = None
    #: 命名空间模式下最多扫多少张卡（LLM 慢，不能无限等）
    limit: int = Field(default=20, ge=1, le=200)
    timeout_s: float | None = Field(default=30.0, gt=0, le=300)


class AliasResolveResponse(BaseModel):
    mode: Literal["event", "namespace"]
    items: list[dict[str, Any]]
    total: int


# ---- 实体纠错（改 / 拆 / 合 / 解挂重挂，**没有删除**）----


class EntityRenameRequest(BaseModel):
    from_name: str = Field(min_length=1)
    to_name: str = Field(min_length=1)
    namespace: str | None = None
    reason: str = ""


class EntityMergeRequest(BaseModel):
    from_name: str = Field(min_length=1)
    to_name: str = Field(min_length=1)
    namespace: str | None = None
    reason: str = ""
    #: 合并的可信度。用户手工合并默认 `exact`
    label: Literal["exact", "probable", "uncertain"] = "exact"


class EntitySplitRequest(BaseModel):
    from_name: str = Field(min_length=1)
    into: list[str] = Field(min_length=2)
    namespace: str | None = None
    reason: str = ""


class EntityRebindRequest(BaseModel):
    event_id: str = Field(min_length=1)
    from_name: str = Field(min_length=1)
    to_name: str = Field(min_length=1)
    #: 目标到底是什么。系统不猜 —— `三哥` 是人还是国家，只有说的人知道
    to_kind: str = "topic"
    namespace: str | None = None
    reason: str = ""


class EntityEditResponse(BaseModel):
    ok: bool
    op: str
    detail: dict[str, Any] = {}
    error: str | None = None


class EntityEditEntry(BaseModel):
    """一条纠错痕迹（`:EntityEdit` 节点）。

    「纠错是修正，不是抹除痕迹」—— 写接口一直有，读接口原来没有。
    `args` 在图上是 JSON 字符串，这里已经解析成对象。
    """

    op: str
    target: str | None = None
    args: dict[str, Any] | str = {}
    reason: str | None = None
    operator: str | None = None
    created_at: str
    #: `args` 解析失败时为 True，此时 `args` 原样是字符串 —— 不静默吞
    args_parse_error: bool = False


class EntityEditListResponse(BaseModel):
    items: list[EntityEditEntry]
    total: int


# ---- 打标复核（A24：与上面的 NEED_REVIEW 是**两条独立队列**，字段刻意不同）----


class LabelReviewEntry(BaseModel):
    """一条打标分歧。

    与 `ReviewItem` 的区别（A24 要求两者永不混用）：

    | 字段 | `LabelReviewEntry` | `ReviewItem` |
    |---|---|---|
    | 问题 | 这张卡**打得对不对** | 这张卡**该不该留** |
    | 依据 | `rules_types` vs `llm_types` | 闲置天数 / 硬信号 |
    | 动作 | 采纳哪一方的标签 | 删 / 留 |
    """

    event_id: str
    summary: str | None = None
    rules_types: list[str]
    llm_types: list[str]
    agreement: float
    created_at: str


class LabelReviewListResponse(BaseModel):
    items: list[LabelReviewEntry]
    total: int


class LabelReviewResolveRequest(BaseModel):
    #: 人工判定结果，自由文本；建议 `kept_rules` / `kept_llm` / `merged`
    resolution: str = "accepted"
    #: 不填则用 `MEMORY_NAMESPACE`
    namespace: str | None = None


class LabelReviewResolveResponse(BaseModel):
    event_id: str
    resolved: bool
    resolution: str


# ---- 别名拒绝留痕（为什么那条边没建）----


class AliasRejectEntry(BaseModel):
    """一条被拒的别名声明。

    `side` 说明是哪一头被拒：

    - ``alias``（左值）：`三哥主打的` —— 连 claim 都不生成，最隐形
    - ``canonical``（右值）：`那个ai中最弱智的` —— claim 在卡上，建边时跳过

    `reason` 取自 `labeler.NAME_REJECT_REASONS`，`detail` 是具体证据
    （命中的标记 / 开头的字）。
    """

    event_id: str
    alias: str
    canonical: str
    side: str
    reason: str
    detail: str = ""
    source_text: str | None = None
    created_at: str
    #: `None` = 真没处理过；`accept_pending` = 人已裁决但补边失败，
    #: 仍在待办里可重试。列表必须能区分这两者。
    resolution: str | None = None


class AliasRejectListResponse(BaseModel):
    items: list[AliasRejectEntry]
    total: int
    #: 按 reason 分组的未处理数 —— 判断「判据是不是该改」看这个
    by_reason: dict[str, int]


class WhoAmIResponse(BaseModel):
    """「我是谁」：登录语料用的账号解析结果。"""

    configured: bool
    qq: str
    uid: str
    uids: list[str] = []
    names: list[str] = []
    nicknames: list[str] = []
    #: 账号昵称（全局名）—— 比群名片稳定，适合当「我」的显示名
    canonical: str = ""
    namespaces_seen: list[str] = []
    namespace: str = ""
    #: 没配 / 查不到时说明原因（别让人猜）
    reason: str = ""


class NamespaceInfo(BaseModel):
    namespace: str
    cards: int


class NamespaceListResponse(BaseModel):
    items: list[NamespaceInfo]
    total: int


class PurgeRequest(BaseModel):
    """清理请求。

    `confirm` 必须是 `purge <namespace>` —— 防止 `--namespace` 打错时误删别的域。
    """

    namespace: str
    confirm: str
    #: 默认 dry-run：只数不改
    apply: bool = False


class PurgeResponse(BaseModel):
    namespace: str
    applied: bool
    before: dict[str, int]
    deleted: dict[str, int]
    after: dict[str, int]
    ok: bool
    residual: dict[str, int] = {}


class EntitySuppressEntry(BaseModel):
    """一条被抑制的实体名（spec 044）。"""

    name: str
    reason: str
    decided_by: str
    status: str
    detail: str = ""
    updated_at: str


class EntitySuppressListResponse(BaseModel):
    items: list[EntitySuppressEntry]
    total: int
    #: 按 reason 分组 —— 某类突然涨起来说明规则误伤了整类名字
    by_reason: dict[str, int]


class AliasRejectResolveRequest(BaseModel):
    event_id: str
    alias: str
    canonical: str
    side: str
    #: `accepted`（判据错了 → 补建边）/ `dismissed`（判据对，就该拒）
    #: / `deferred`（先放着）
    resolution: str = "accepted"
    namespace: str | None = None


class AliasRejectResolveResponse(BaseModel):
    resolved: bool
    resolution: str
    #: `accepted` 时才有意义：别名边是否已经真的写到图上。
    #: `False` 表示图写入失败，此行的 `resolution` 被记成 `accept_pending`
    #: 并继续留在待办里 —— 不会假装成功。
    repaired: bool | None = None


class SurnameDeclareRequest(BaseModel):
    """声明姓氏（`这人姓种` 的程序化版本）。"""

    chars: list[str]
    evidence: str | None = None
    namespace: str | None = None


class SurnameEntry(BaseModel):
    char: str
    evidence: str | None = None
    event_id: str | None = None
    created_at: str


class SurnameListResponse(BaseModel):
    items: list[SurnameEntry]
    #: 进程内当前生效的（含启动时从表里灌的）
    active: list[str]


# ---- 事件管理（ADR 4.6 PATCH / 4.7 DELETE / 4.4 archive）----


class EventPatchRequest(BaseModel):
    """改事件的 `pinned` / `retention`。**白名单之外一律 400。**

    没有 `summary` / `types`：它们参与 `event_id` 的内容哈希，直接改会让
    卡与图/向量的派生关系对不上，必须走标签复核或重建。

    `extra="allow"` 是故意的：未知字段要能被端点**看见并拒绝**（400）。
    默认的 `ignore` 会让 `{"summary": "..."}` 静默通过 —— 请求 200 了、
    什么都没改，调用方以为改成功了。
    """

    model_config = ConfigDict(extra="allow")

    pinned: bool | None = None
    retention: str | None = None
    namespace: str | None = None


class EventPatchResponse(BaseModel):
    event_id: str
    pinned: bool | None = None
    pinned_source: str | None = None
    retention: str | None = None
    #: 只在**真的改了值**时更新；幂等重复置同一值不会变（ADR 4.6）
    updated_at: str | None = None


class EventDeleteRequest(BaseModel):
    """软删一条事件卡。**`hard=true` 会被 400 拒绝**，这是设计上关死的。

    不是「暂未实现物理删除」：D7 + A9 规定事实层永不物理删。
    """

    #: `user_forget`（用户开口）或 `retention_expired`（保留期到了）
    reason: str = "user_forget"
    hard: bool = False
    namespace: str | None = None


class EventDeleteResponse(BaseModel):
    event_id: str
    soft_deleted: bool = True
    #: 事实层零改动，所以恒 true。**但原文层尚未实现（005）**，
    #: 这个字段目前只表示「没删任何原文」，不代表「能查到原文」。
    raw_quote_preserved: bool = True
    deleted_at: str | None = None


class ArchiveRequest(BaseModel):
    #: 不传则用 `ARCHIVE_WINDOW_DAYS`（A4：环境变量必须能改变冷热划分）。
    #: 原来这里硬编码 180，导致配置项改了也不生效 —— 配置在、逻辑不在。
    window_days: int | None = None
    dry_run: bool = True
    namespace: str | None = None


class ArchiveResponse(BaseModel):
    window_days: int
    #: `observed_at < now - window_days` 的卡数
    candidates: int
    #: 这次计数建立在多少条之上 —— 不是精确全量，别把数字当全库
    scanned: int
    #: P0 恒 0（ADR 4.4：只出候选，不搬迁）
    moved: int = 0
    mode: str = "logical"


class SenseVerdictRequest(BaseModel):
    """人确认/否认一个义项（spec 041 M2）。"""

    term: str
    scope: str
    gloss: str = ""
    action: str          # confirm / deny
    operator: str | None = None


class AccountFamilyVerdictRequest(BaseModel):
    """人工确认/否认一条账号族边（spec 042 T5）。"""

    namespace: str | None = None
    kind: str            # SAME_AS / INSTANCE_OF
    a_uid: str
    target: str          # SAME_AS 时是对方 uid；INSTANCE_OF 时是主体名
    action: str          # confirm / deny
    operator: str | None = None


class DisplayNameRecord(BaseModel):
    """一条名字标记（spec 047）。"""

    uid: str
    name: str
    source: str = "group_card"


class DisplayNamesRequest(BaseModel):
    """批量写名字标记。"""

    namespace: str | None = None
    scope: str
    records: list[DisplayNameRecord] = []


class AdminRecallRequest(BaseModel):
    query: str
    namespace: str | None = None
    budget_ms: int | None = None
    #: 要不要细节（spec 075）。
    #:
    #: **默认 False = 只查图**（用户：「recall 默认状态就是只查图」）。
    #: 需要原文细节时由调用方显式传 true —— 这是**入参**，
    #: 不靠 query 关键词猜。
    need_detail: bool = False


class AdminRecallResponse(BaseModel):
    materials: list[dict[str, Any]] = []
    degraded: bool = False
    partial: bool = False
    trace: dict[str, Any] = {}
    #: 非空才能调 feedback —— 4.9 两个接口的唯一耦合点
    trace_id: str | None = None


class RecallFeedbackRequest(BaseModel):
    used_material_ids: list[str]
    namespace: str | None = None


class RecallFeedbackResponse(BaseModel):
    trace_id: str
    accepted: int = 0
    deduped: int = 0
    #: `confirmed_by_use` 实际 +1 的材料
    incremented: list[str] = []
    rejected: list[str] = []


# ---- 原文层（ADR 4.2 批量导入 / 4.8 原文溯源）----


def _speaker_of_turn(turn: dict) -> str:
    """从 turn 文本里取说话人（`甲：内容` → `甲`）。

    ingest 的 turn 结构没有 `sender` 字段（历史原因），发言人写在文本前缀里。
    别名推断需要它来判断「是不是自己在引用自己」。
    """
    try:
        from memory.core.speaker import parse_speaker

        return parse_speaker(str(turn.get("text") or "")) or ""
    except Exception:  # noqa: BLE001 - 纯辅助，失败就当没有
        return ""


class IngestTurn(BaseModel):
    text: str
    role: str = "user"
    ts: str | None = None
    #: 标注了就不产卡（ADR 4.2 的指令拦截）
    do_not_store: bool = False
    #: 来源消息 id（QQ 的 msgId）。**别名证据的去重键**（spec 080）。
    msg_id: str | None = None
    #: 被引用的消息 id —— 「B 回了 A 那条」的锚点（spec 080）。
    reply_to: str | None = None
    #: 被引用消息的正文（QQ 自带，省得回查）。推断称呼时用。
    reply_summary: str | None = None
    model_config = ConfigDict(extra="ignore")


class IngestRequest(BaseModel):
    source: str = "chat"
    session_id: str | None = None
    #: 客户端用它防重复提交；同值的第二次提交返回**已有 job**，不重跑
    dedupe_key: str
    turns: list[IngestTurn]
    namespace: str | None = None
    #: 权威名册（spec 035 / 043）。两种形态都收：
    #:
    #: - `["王泳", "韩晓迪"]` —— 纯名字（老格式）
    #: - `[{"uid": "...", "nick": "...", "remark": "..."}]` —— 带账号信息（新格式）
    #:
    #: **为什么必须随请求传**：`extract_entities` 跑在**服务进程**里，
    #: 客户端脚本注册名册没用（那是另一个进程的模块级状态）。
    #:
    #: 有了名册，`陈柏林` 不会被 jieba 切成 `陈` + `柏林`（后者的
    #: 「柏林」是德国首都，在词典里）。没有名册时行为与改动前一致。
    roster: list[str | dict[str, Any]] | None = None
    #: 这一批的关注度 0–1（spec 053 补充）。
    #:
    #: **能真正影响摘要长度** —— ingest 在切分之前拿到它，直接决定详略档位，
    #: 不用查关注度表。
    #:
    #: 优先级：请求传的 > 表里查到的 > 默认低档（brief）。
    #: 不传就退回「查表」的老行为。
    attention: float | None = None


class BlockedItem(BaseModel):
    """一条屏蔽记录（spec 062）。"""

    name: str
    reason: str = ""
    created_at: str = ""


class BlockListResponse(BaseModel):
    namespace: str
    items: list[BlockedItem] = []


class BlockSetRequest(BaseModel):
    reason: str = ""


class AttentionItem(BaseModel):
    """一条实体关注度（spec 053）。"""

    name: str
    attention: float
    since: str
    note: str = ""
    decided_by: str = "manual"
    #: 派生：这一档会让摘要写多细（brief / normal / rich）
    detail_level: str = "brief"


class AttentionListResponse(BaseModel):
    namespace: str
    items: list[AttentionItem] = []
    #: 当前生效的三档边界（前端/文档对得上）
    tier_low: float = 0.3
    tier_high: float = 0.7


class AttentionSetRequest(BaseModel):
    attention: float
    note: str = ""
    #: `manual`（人设的）/ `llm`（LLM 转达用户原话）。便于人一眼分辨并推翻。
    decided_by: str = "manual"


class RealtimeImage(BaseModel):
    """实时消息里的图片（spec 056）。

    三种来源任选其一：`url`（网关给的临时地址）/ `path`（已经落盘的本地文件）。
    都没有就只写占位符。
    """

    url: str | None = None
    path: str | None = None
    #: 网关给的原始哈希（用于降级时的占位符，如 `[图片] <hash>.jpg`）
    hash: str | None = None
    ext: str = "jpg"


class RealtimeRequest(BaseModel):
    """单条消息即时入库。

    **为什么单条**：实时场景要「发完就记得」，异步 job 的排队延迟不可接受。
    单条切分成本低（几条消息），同步跑得动。
    """

    namespace: str | None = None
    session_id: str | None = None
    role: str = "user"
    ts: str | None = None
    text: str = ""
    source: str = "realtime"
    #: 图片列表（可空）
    images: list[RealtimeImage] = []
    #: 是否**跳过**视觉概括（默认 false = 按配置走）
    skip_caption: bool = False
    #: 这条消息涉及实体的关注度 0–1（spec 053 补充）。
    #:
    #: 文本在这里已经定型，所以它**不改这条的摘要**（实时入口不切分），
    #: 只写进关注度表，影响之后 ingest 的档位。
    attention: float | None = None


class RealtimeResponse(BaseModel):
    quote_id: str
    #: True = 新写入；False = 已存在（幂等命中）
    created: bool
    #: 实际落库的文本（图片概括成功时与请求里的 text 不同）
    text: str
    #: 每张图的处理结果：`caption` / `placeholder` / `no_source`
    images: list[dict[str, str]] = []
    #: 这张消息是否触发了一次召回前的建卡（当前不建，留给 ingest）
    note: str = ""


class IngestResponse(BaseModel):
    job_id: str | None = None
    status: str
    #: 只有整批被 `do_not_store` 拦下时才给 `"do_not_store"`
    reason: str | None = None
    events_created: int = 0
    turns_total: int = 0
    turns_skipped: int = 0


class IngestJobResponse(BaseModel):
    job_id: str
    status: str
    events_created: int = 0
    turns_total: int = 0
    turns_skipped: int = 0
    #: spec 036：切分到上限仍超限时**真的丢了几条**（0 = 一条没丢）。
    #: 有这个字段，「丢数据」才是可观测的；没有它就是日志里的一句 WARNING。
    dropped_events: int = 0
    #: spec 036：切分用掉的二分轮次（1 = 没二分）。>1 说明这批大到需要分片。
    split_rounds: int = 1
    source: str = "chat"
    session_id: str | None = None
    error: str | None = None
    created_at: str
    updated_at: str


# ---- commit 通道（spec 068：让外接 LLM 一次说清「这段该记什么」）----


class CommitTurn(BaseModel):
    """一条上下文消息。

    `speaker` 空着也行 —— 服务会从前缀解析（`鱼鱼子：今天好累` → `鱼鱼子`）。
    有这个字段是因为**显式给比猜靠谱**：客户端已经知道谁说的，就别让系统猜。
    """

    #: 说话人。空则从前缀解析（正则 `^([^：:\n]{1,30})[：:]`）。
    speaker: str = ""
    text: str
    ts: str | None = None
    model_config = ConfigDict(extra="ignore")


class CommitEvent(BaseModel):
    """一张卡：LLM 已经切好的边界 + 它自己的记忆决策。

    系统**不再切分、不再抽实体**（jieba 只用来复核/兜底），因为这些判断
    LLM 在读上下文时已经做完了。
    """

    summary: str
    #: 1-based，指向请求里的 `context` 序号（**不是** 0-based）
    source_indices: list[int]
    #: `[{"name": "鱼鱼子", "kind": "person"}]`；kind=person 的进 `nr`
    entities: list[dict] = []
    #: `{"鱼鱼子": 0.9}` —— 逐名字写进关注度表（decided_by="llm"）
    attention: dict[str, float] = {}
    emotion_intensity: float = 0.0
    #: 目前**只接收、不落库**：`remember_event` 没有这两个参数，
    #: 硬塞会把它变成「又一个自己判断的入口」。见 spec 068 Notes。
    conclusion: str | None = None
    unresolved: list[str] = []


class CommitRequest(BaseModel):
    namespace: str | None = None
    source: str = "chat"
    session_id: str | None = None
    #: 让 LLM 决定「该记了」的那条消息。**只用于留痕**：它会写进日志，
    #: 但不落原文 —— `quote_ids` 必须与 `context` 等长，把 trigger 塞进去
    #: 会让调用方对不上号。要记它就把 `context` 里也带上。
    trigger: CommitTurn | None = None
    context: list[CommitTurn]
    events: list[CommitEvent]


class CommitResponse(BaseModel):
    #: 写入/命中的原文 id，与 `context` 等长、同序
    quote_ids: list[str]
    event_ids: list[str]
    #: 每张卡这次是不是**新建**的（False = 幂等命中）
    created: list[bool]
    #: 统计：实体名来自哪 —— `speaker`（说话人）/ `explicit`（entities 给的）
    #: / `added`（这次真正新灌进 jieba 的个数）
    entities_used: dict[str, int] = {}


class EventListItem(BaseModel):
    """管理台列表用的一张卡（比召回材料窄，只留列表要显示的）。"""

    event_id: str
    summary: str
    date_start: str
    date_end: str | None = None
    types: list[str] = []
    importance: str = ""
    pinned: bool = False
    #: `list_all()` 只返回未删的卡，所以这里恒为 false ——
    #: 保留字段是为了让前端知道「这个字段存在且已用上」，而不是以为漏了。
    is_deleted: bool = False
    raw_quote_ids: list[str] = []
    recall_count: int = 0


class EventListResponse(BaseModel):
    total: int
    items: list[EventListItem]


class RawQuoteResponse(BaseModel):
    quote_id: str
    text: str
    role: str
    ts: str | None = None
    source: str
    session_id: str | None = None
    #: 这条原文生成了哪些事件卡（扫 Weaviate 反查，不建反向索引）
    event_ids: list[str] = []
    #: 反查时实际扫了多少张卡。`event_ids` 只在这个范围内成立 ——
    #: 与 `POST /admin/archive` 的 `scanned` 同口径。
    scanned: int = 0
    #: 扫描触到 `_RAW_SCAN_LIMIT` 上限，`event_ids` **可能不全**。
    #: 单给 `scanned` 不够：调用方还得自己比 5000，容易漏。
    truncated: bool = False
    #: false = 反查失败，`event_ids` **不可信**。
    #: 与「确定没有关联」（`lookup_ok=true` + `event_ids=[]`）必须分开，
    #: 否则一次 Weaviate 抖动就会被读成「这张记忆没有出处」。
    lookup_ok: bool = True


# ---- NEED_REVIEW 裁决（D5：与上面的 LABEL_REVIEW 是另一条队列）----


class ReviewVerdictRequest(BaseModel):
    action: Literal["keep", "delete"]
    #: 谁做的决定，进审计
    reviewer: str = "owner"
    note: str | None = None
    #: 不填则用 `MEMORY_NAMESPACE`
    namespace: str | None = None


class ReviewVerdictResponse(BaseModel):
    event_id: str
    bucket_before: str | None
    bucket_after: str
    deleted: bool = False
    #: 幂等命中：本次没有真正改变状态
    unchanged: bool = False


# ---------------------------------------------------------------- 应用工厂


#: 依赖探活结果缓存：`(monotonic_ts, payload)`。
#: 为什么缓存：`/health` 会被探针高频调用，每次都打四个外部服务会把它们打疼。
_DEP_CACHE: tuple[float, dict[str, Any]] | None = None
_DEP_TTL_S = 5.0


def _probe(name: str, fn) -> dict[str, Any]:
    started = time.monotonic()
    try:
        ok, detail = fn()
    except Exception as exc:  # noqa: BLE001 - 探活不能抛
        ok, detail = False, f"{type(exc).__name__}: {exc}"
    return {"ok": bool(ok), "detail": detail,
            "ms": round((time.monotonic() - started) * 1000, 1), "name": name}


#: 原文索引覆盖率的缓存（扫描是分页全量查，不能每次探活都跑）
_RAW_IDX_CACHE: tuple[float, dict[str, Any]] | None = None
_RAW_IDX_TTL_S = 60.0


def _raw_text_index_coverage(cfg: Any) -> dict[str, Any]:
    """原文索引覆盖率（spec 051）。

    为什么要在 `/health` 里报：`reindex` 是手动脚本，导库后忘了跑、
    或者中途失败，**从功能上完全看不出来** —— 只是召回悄悄变差。
    这里给出「已索引 / 总数」，漏灌一眼可见。

    60 秒缓存：分页全量查在 4000+ 卡上是几百毫秒，探活不能这么跑。
    """
    global _RAW_IDX_CACHE
    if not getattr(cfg, "RAW_TEXT_INDEX_ENABLED", False):
        return {"raw_text_index_enabled": False}
    ns = str(getattr(cfg, "MEMORY_NAMESPACE", "") or "")
    if not ns:
        return {"raw_text_index_enabled": True, "raw_text_index_note": "未配置 namespace"}

    now = time.monotonic()
    if _RAW_IDX_CACHE and now - _RAW_IDX_CACHE[0] < _RAW_IDX_TTL_S:
        return {**_RAW_IDX_CACHE[1], "raw_text_index_cached": True}
    try:
        from memory.services.weaviate_store import WeaviateStore

        indexed, total = WeaviateStore(cfg).count_raw_text_indexed(ns)
    except Exception as exc:  # noqa: BLE001 - 探活不该因为统计失败而变红
        return {"raw_text_index_enabled": True,
                "raw_text_index_error": type(exc).__name__}
    payload = {
        "raw_text_index_enabled": True,
        "raw_text_indexed": indexed,
        "raw_text_total": total,
        "raw_text_missing": max(0, total - indexed),
    }
    _RAW_IDX_CACHE = (now, payload)
    return payload


def _rerank_outcome(cfg: Any) -> dict[str, Any]:
    """rerank 最近一次的真实结果。

    为什么不只看依赖探活：服务 200 ≠ 精排生效。实测服务一直 healthy，
    但每次请求都被服务端 batch 上限拒绝（413），`rerank_skipped` 永远为 true，
    召回照常返回 200 —— 只有翻 trace 才发现精排从未工作过。
    """
    if not getattr(cfg, "RERANK_ENABLED", False):
        return {"rerank_enabled": False}
    try:
        from memory.services.rerank import last_outcome

        got = last_outcome()
    except Exception as exc:  # noqa: BLE001 - 探活不该因为统计失败而变红
        return {"rerank_enabled": True, "rerank_outcome_error": type(exc).__name__}
    return {
        "rerank_enabled": True,
        "rerank_last_ok": got.get("ok"),
        "rerank_last_reason": got.get("reason") or "",
        "rerank_last_ms": got.get("elapsed_ms") or 0,
        "rerank_consecutive_failures": got.get("consecutive_failures") or 0,
    }


def _dependency_health(cfg: Any) -> dict[str, Any]:
    """四依赖探活（并行，总超时 3 秒，结果缓存 5 秒）。

    端点：
    - weaviate：`/v1/.well-known/ready`
    - embedding / rerank：`/health`
    - neo4j：`bolt://` 的 TCP 端口连得上即算 ok（HTTP 7474 不一定开）
    """
    global _DEP_CACHE
    now = time.monotonic()
    if _DEP_CACHE and now - _DEP_CACHE[0] < _DEP_TTL_S:
        return {**_DEP_CACHE[1], "cached": True}

    import socket

    import httpx

    def _http(url: str):
        def probe():
            r = httpx.get(url, timeout=1.5)
            return r.status_code == 200, f"HTTP {r.status_code}"
        return probe

    def _tcp(host: str, port: int):
        def probe():
            with socket.create_connection((host, port), timeout=1.5):
                return True, "tcp ok"
        return probe

    targets: dict[str, Any] = {
        "weaviate": _http(f"{cfg.WEAVIATE_URL}/v1/.well-known/ready"),
        "embedding": _http(f"{cfg.EMBEDDING_BASE_URL}/health"),
        "rerank": _http(f"{cfg.RERANK_BASE_URL}/health"),
    }

    uri = str(cfg.NEO4J_URI)
    hostport = uri.split("://", 1)[1].split("/")[0] if "://" in uri else uri
    host, _, port = hostport.partition(":")
    targets["neo4j"] = _tcp(host or "127.0.0.1", int(port or 7687))

    out: dict[str, Any] = {}
    ex = ThreadPoolExecutor(max_workers=len(targets))
    try:
        futures = {ex.submit(_probe, name, fn): name for name, fn in targets.items()}
        done, _pending = wait(list(futures), timeout=3.0)
        for fut in done:
            out[futures[fut]] = fut.result()
        for fut, name in futures.items():
            if name not in out:
                out[name] = {"ok": False, "detail": "timeout(3s)",
                             "ms": 3000.0, "name": name}
    finally:
        ex.shutdown(wait=False)

    ok_all = all(v["ok"] for v in out.values())
    payload = {"degraded": not ok_all, "deps": out,
               "down": sorted(k for k, v in out.items() if not v["ok"])}
    _DEP_CACHE = (now, payload)
    return payload


def create_app(
    settings: Settings | None = None, *, maintenance: bool = False
) -> FastAPI:
    """构造 FastAPI 应用。settings 可注入（测试用）。

    `maintenance=True` 才会起定期补跑循环 —— **测试默认关掉**，
    否则每次 TestClient 都会去连 Weaviate/Neo4j 对账，慢且无意义。
    """
    cfg = settings or load_settings()

    # spec 049 A4：启动时把 SQLite schema 升到代码期望版本。
    # 放在这里而不是某个服务里：所有表都要先齐，后面才可能读得到。
    try:
        from memory.services.schema import ensure_schema
        from memory.services.sqlite_conn import open_db as _open_db

        _url = str(cfg.DATABASE_URL)
        if _url.startswith("sqlite"):
            _path = _url.split("///", 1)[-1]
            _conn = _open_db(_path, cfg)
            try:
                _ver, _applied = ensure_schema(_conn)
                if _applied:
                    logger.info("schema 升到 v%s：%s", _ver, _applied)
            finally:
                _conn.close()
    except Exception as exc:  # noqa: BLE001 - 迁移失败要显眼但不阻断启动
        logger.error("schema 迁移失败（继续启动，可能缺列）: %s", exc)

    lifespan = None
    if maintenance and cfg.MEMORY_NAMESPACE:

        @asynccontextmanager
        async def lifespan(_app: FastAPI):  # type: ignore[misc]
            """常驻补跑循环：30s 一次补欠账，每天一次对账。

            这里是安全的：状态全在 `pending_task` 表里，
            进程被杀只是少跑一个 tick，下次启动接着做。
            """
            import asyncio

            from memory.services.maintenance import MaintenanceWorker

            worker = MaintenanceWorker(cfg.MEMORY_NAMESPACE, cfg)
            task = asyncio.create_task(worker.run_forever())
            try:
                yield
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(
        title="amarantine memory admin",
        version="0.1.0",
        docs_url=None,      # 不给未认证的 Swagger
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    def _namespace(requested: str | None = None) -> str:
        """确定要操作的 namespace。

        优先级：显式请求参数 > `MEMORY_NAMESPACE` 配置。
        多 namespace 场景下人可以带 `?namespace=personal` 跨域操作，
        单 namespace 部署则什么都不用填。
        """
        ns = (requested or "").strip() or cfg.MEMORY_NAMESPACE
        if not ns:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="未指定 namespace：请在 query 里带 namespace，或配置 MEMORY_NAMESPACE",
            )
        return ns

    def require_token(request: Request) -> None:
        """按 `AGENT_KEY_HEADER` 取 token。

        不用 FastAPI 的 `HTTPBearer`，因为它把 header 名写死成 `Authorization` ——
        那样 `AGENT_KEY_HEADER` 就永远是装饰品。这里自己读，配置才真的生效。

        两种取值语义：
        - header 名是 `Authorization`（默认）→ 必须是 `Bearer <token>`
        - 其它名字 → 整个 header 值就是 token（`X-Agent-Key: <token>`）
        """
        expected = cfg.ADMIN_TOKEN
        if not expected:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="ADMIN_TOKEN 未配置，管理接口已禁用",
            )

        header_name = cfg.AGENT_KEY_HEADER
        raw = request.headers.get(header_name)
        if not raw:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"缺少认证 header: {header_name}",
                headers={"WWW-Authenticate": "Bearer"},
            )

        if header_name.lower() == "authorization":
            if not raw.lower().startswith("bearer "):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="需要 Bearer token",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            token = raw.split(" ", 1)[1].strip()
        else:
            token = raw.strip()

        # 定长比较，避免时序侧信道
        if not _constant_time_eq(token, expected):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="token 不正确"
            )

    # ------------------------------------------------------------ health

    @app.get("/admin/account-families", dependencies=[Depends(require_token)])
    def admin_account_families(namespace: str | None = None,
                               tier: str = "default") -> dict[str, Any]:
        """账号族三档查询（spec 042 T6）。

        `strict` 只认人工确认过的边；`default` 含 probable；`explore` 全含。
        `same_nick` 这类「同名不同 uid」的候选，确认前只算 probable。
        """
        from memory.services.account_family import (
            QUERY_FAMILIES_CYPHER,
            labels_for_tier,
        )

        ns = _namespace(namespace)
        try:
            labels = labels_for_tier(tier)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        from neo4j import GraphDatabase

        drv = GraphDatabase.driver(
            cfg.NEO4J_URI, auth=(cfg.NEO4J_USER, cfg.NEO4J_PASSWORD)
        )
        try:
            with drv.session() as session:
                rows = [dict(r) for r in session.run(
                    QUERY_FAMILIES_CYPHER, namespace=ns, labels=labels)]
        finally:
            drv.close()
        return {"namespace": ns, "tier": tier, "total": len(rows), "edges": rows}

    @app.post("/admin/account-family/verdict", dependencies=[Depends(require_token)])
    def admin_account_family_verdict(body: AccountFamilyVerdictRequest) -> dict[str, Any]:
        """人工确认/否认一条账号族边（spec 042 T5）。

        - `confirm` → `label=exact`（三档查询里 strict 才可见）
        - `deny`    → `label=denied`（保留边，explore 可见）
        """
        action = (body.action or "").strip()
        if action not in ("confirm", "deny"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="action 只能是 confirm / deny",
            )
        kind = (body.kind or "").strip()
        if kind not in ("SAME_AS", "INSTANCE_OF"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="kind 只能是 SAME_AS / INSTANCE_OF",
            )
        from memory.services.account_family import SET_FAMILY_LABEL_CYPHER
        from neo4j import GraphDatabase

        label = "exact" if action == "confirm" else "denied"
        drv = GraphDatabase.driver(
            cfg.NEO4J_URI, auth=(cfg.NEO4J_USER, cfg.NEO4J_PASSWORD)
        )
        try:
            now = datetime.now(timezone.utc).isoformat()
            with drv.session() as session:
                row = session.run(
                    SET_FAMILY_LABEL_CYPHER,
                    namespace=_namespace(body.namespace),
                    a_uid=body.a_uid,
                    kind=kind,
                    target=body.target,
                    label=label,
                    operator=body.operator or "manual",
                    now=now,
                ).single()
        finally:
            drv.close()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"没找到边 {kind} {body.a_uid} -> {body.target}",
            )
        return {"kind": row["kind"], "a_uid": row["a_uid"],
                "target": row["target"], "label": row["label"]}

    @app.post("/admin/sense/verdict", dependencies=[Depends(require_token)])
    def admin_sense_verdict(body: SenseVerdictRequest) -> dict[str, Any]:
        """人确认或否认一个义项（spec 041）。

        - `confirm` → `status=exact`（破坏性操作只认它）
        - `deny`    → `status=denied`（保留证据链，不删）

        **只改状态，不删节点**：否认本身是证据，`explore` 档仍要能看见。
        """
        action = (body.action or "").strip()
        if action not in ("confirm", "deny"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="action 只能是 confirm / deny",
            )
        status_value = "exact" if action == "confirm" else "denied"
        from memory.services.reference import SET_SENSE_STATUS_CYPHER
        from neo4j import GraphDatabase

        drv = GraphDatabase.driver(
            cfg.NEO4J_URI, auth=(cfg.NEO4J_USER, cfg.NEO4J_PASSWORD)
        )
        try:
            now = datetime.now(timezone.utc).isoformat()
            with drv.session() as session:
                row = session.run(
                    SET_SENSE_STATUS_CYPHER,
                    term=body.term,
                    scope=body.scope,
                    gloss=body.gloss or "",
                    status=status_value,
                    operator=body.operator or "manual",
                    now=now,
                ).single()
        finally:
            drv.close()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"没找到义项 term={body.term} scope={body.scope} gloss={body.gloss!r}",
            )
        return {"term": row["term"], "scope": row["scope"],
                "gloss": row["gloss"], "status": row["status"]}

    @app.post("/admin/display-names", dependencies=[Depends(require_token)])
    def admin_display_names(body: DisplayNamesRequest) -> dict[str, Any]:
        """写「名字标记」（spec 047）：`(:Account)-[:DISPLAYED_AS {scope}]->(:Alias)`。

        昵称/群名片/备注都是同一人的标记，差别只在 scope；同一 uid 多名片共存。
        """
        from memory.services.identity import ensure_display_names

        stats = ensure_display_names(
            namespace=_namespace(body.namespace),
            scope=body.scope,
            records=[r.model_dump() for r in body.records],
            settings=cfg,
        )
        return {"scope": body.scope, **stats}

    @app.get("/admin/whois", dependencies=[Depends(require_token)])
    def admin_whois(name: str, scope: str = "global",
                    namespace: str | None = None,
                    base: bool = False) -> dict[str, Any]:
        """按名字 + scope 反查账号（spec 047）。

        `ambiguous=true` 表示同 scope 下这个名字对应多个 uid，**必须全部返回**。

        `base=true` 时按**基础名**匹配：`往汐` 能同时命中
        `往汐（北瑀家的鱼）` 与 `往汐（北瑀家的鱼）复活版`（去掉括号与小号后缀）。
        """
        from memory.services.identity import WHOIS_CYPHER, WHOIS_SCOPE_CYPHER
        from memory.services.name_marker import classify_card
        from neo4j import GraphDatabase

        ns = _namespace(namespace)
        drv = GraphDatabase.driver(
            cfg.NEO4J_URI, auth=(cfg.NEO4J_USER, cfg.NEO4J_PASSWORD)
        )
        try:
            with drv.session() as session:
                if base:
                    rows = [
                        dict(r) for r in session.run(
                            WHOIS_SCOPE_CYPHER, namespace=ns, scope=scope)
                        if classify_card(str(r["name"])).base == name
                    ]
                else:
                    rows = [dict(r) for r in session.run(
                        WHOIS_CYPHER, namespace=ns, scope=scope, name=name)]
        finally:
            drv.close()
        return {
            "name": name, "scope": scope, "namespace": ns, "base": base,
            "accounts": rows,
            "ambiguous": len(rows) > 1,
            "name_missing": len(rows) == 0,
        }

    @app.get("/admin/senses", dependencies=[Depends(require_token)])
    def admin_senses(term: str, scope: str, tier: str = "default") -> dict[str, Any]:
        """按 `tier` 查某字面在某 scope 内的义项（spec 041）。

        `tier` 三档：`strict` 只 exact；`default` 含 probable；`explore` 全含。
        **默认 `default`** —— 日常问答要能看到「疑似」，但破坏性操作必须传 `strict`。
        """
        from memory.services.reference import QUERY_SENSES_CYPHER, TIER_STATUSES

        statuses = TIER_STATUSES.get(tier)
        if statuses is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"未知 tier: {tier}（可选 {sorted(TIER_STATUSES)}）",
            )
        from neo4j import GraphDatabase

        drv = GraphDatabase.driver(
            cfg.NEO4J_URI, auth=(cfg.NEO4J_USER, cfg.NEO4J_PASSWORD)
        )
        try:
            with drv.session() as session:
                rows = [
                    dict(r) for r in session.run(
                        QUERY_SENSES_CYPHER,
                        term=term,
                        scope=scope,
                        statuses=list(statuses),
                    )
                ]
        finally:
            drv.close()
        for row in rows:
            row["evidence_count"] = len(row.get("evidence") or [])
        return {"term": term, "scope": scope, "tier": tier, "senses": rows}

    @app.get("/health")
    def health(deps: int = 1) -> dict[str, Any]:
        """不需要认证：给探活用。

        Returns:
            `status` 恒定 `ok`（进程活着），另附 `deps` 四项依赖状态。

        Note:
            `status` **不随依赖挂掉而变** —— 它是「进程活着」的意思，
            给 k8s 的 liveness probe 用；依赖状态看 `degraded` 与 `deps`。
            否则向量库一挂，容器会被反复重启，而重启救不了向量库。
        """
        base = {"status": "ok", "service": "amarantine-memory-admin"}
        if not deps:
            return base
        base.update(_dependency_health(cfg))
        # spec 051：原文索引覆盖率（reindex 忘了跑时这里能看出来）
        base.update(_raw_text_index_coverage(cfg))
        # rerank 的**实际**效果：探活只能证明「服务活着」，
        # 证明不了「精排在生效」—— 实测 http_413 持续了几周都看不出来。
        base.update(_rerank_outcome(cfg))
        return base

    # ------------------------------------------------------------ review

    @app.get(
        "/admin/review",
        response_model=ReviewResponse,
        dependencies=[Depends(require_token)],
    )
    def list_review(
        bucket: str = Query(default=BUCKET_NEED_REVIEW),
        limit: int = Query(default=50, ge=1, le=500),
        namespace: str | None = Query(default=None),
    ) -> ReviewResponse:
        """列出某个桶的卡（ADR 4.6）。

        P0 从 Weaviate 实时拉全量再分类 —— 数据量小，先不做游标分页；
        `limit` 只是截断展示。
        """
        if bucket not in ALLOWED_BUCKETS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"bucket 必须是 {ALLOWED_BUCKETS} 之一",
            )

        ns = _namespace(namespace)
        # 查图 + 分类统一走 `forget_scan.scan()`：原来 review 和 sweep 各有一份
        # 「拉卡片 + 查图」，而 review 那份漏了查图 —— `GRAPH_HUB_DEGREE` 的
        # 枢纽保护在这个端点从来没生效过，两个端点分桶结果不一致（spec 022 修的）。
        # 只要还有两份实现，这类不一致就会再出现。
        result = scan(cfg, ns, rows=_load_all(cfg, ns))
        rows = result.candidates
        report = result.report
        picked = report.by_bucket(bucket)
        summaries = {r.event_id: r.summary for r in rows}
        items = [
            ReviewItem(
                event_id=v.event_id,
                bucket=v.bucket,
                reason=v.reason,
                idle_days=v.idle_days,
                age_days=v.age_days,
                summary=summaries.get(v.event_id),
            )
            for v in picked[:limit]
        ]
        return ReviewResponse(bucket=bucket, items=items, total=len(picked))

    @app.post(
        "/admin/review/{event_id}/resolve",
        response_model=ReviewVerdictResponse,
        dependencies=[Depends(require_token)],
    )
    def resolve_review(
        event_id: str, body: ReviewVerdictRequest
    ) -> ReviewVerdictResponse:
        """裁决一条 NEED_REVIEW（D5）：留还是删。

        语义（照 ADR 4.6）：

        - `keep`   → 归入 PROTECTED，等价人工钉住（`pinned=true`,
          `pinned_source=manual`）
        - `delete` → 归入 SAFE_TO_DELETE，**不立即删**；真正删除走 4.7 的扫描

        **幂等**：重复提交同一 action 不报错，`unchanged=true` 说明这次没改动状态。
        重复提交**相反** action 是允许的 —— 人会改主意，改主意不该被拒绝。

        为什么 `delete` 不能推翻 `pinned` / `unresolved`：
        那是 `forget_policy` 的事（判定顺序），这里只负责落库。
        一次误点不该能删掉受硬保护的卡。
        """
        ns = _namespace(body.namespace)
        rows = _load_all(cfg, ns)
        target = next((r for r in rows if r.event_id == event_id), None)
        if target is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"找不到这张卡：{event_id}",
            )

        # 裁决前先算当前桶，供响应里做前后对照
        before = classify(
            target,
            today=date.today(),
            idle_days=cfg.FORGET_IDLE_DAYS,
            min_recalls=cfg.FORGET_MIN_RECALLS,
            grace_days=cfg.FORGET_GRACE_DAYS,
            protect_importance=cfg.PROTECT_IMPORTANCE_REVIEW,
        )

        unchanged = target.review_verdict == body.action
        store = WeaviateStore(cfg)
        try:
            store.set_review_verdict(
                event_id,
                ns,
                verdict=body.action,
                reviewer=body.reviewer,
                # keep 才动 pinned；delete 不动，免得审计对不上
                pinned=True if body.action == "keep" else None,
            )
        except WeaviateStoreError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"写入裁决失败: {exc}",
            ) from exc
        finally:
            store.close()

        # 用裁决后的状态重算一遍，保证返回的 bucket_after 是真值
        after_target = replace(
            target,
            review_verdict=body.action,
            pinned=True if body.action == "keep" else target.pinned,
        )
        after = classify(
            after_target,
            today=date.today(),
            idle_days=cfg.FORGET_IDLE_DAYS,
            min_recalls=cfg.FORGET_MIN_RECALLS,
            grace_days=cfg.FORGET_GRACE_DAYS,
            protect_importance=cfg.PROTECT_IMPORTANCE_REVIEW,
        )
        logger.info(
            "人工裁决 | event_id=%s action=%s before=%s after=%s reviewer=%s unchanged=%s",
            event_id,
            body.action,
            before.bucket,
            after.bucket,
            body.reviewer,
            unchanged,
        )
        return ReviewVerdictResponse(
            event_id=event_id,
            bucket_before=before.bucket,
            bucket_after=after.bucket,
            deleted=False,  # ADR：delete 只归档，不立即删
            unchanged=unchanged,
        )

    # ------------------------------------------------------ label review（B5）

    @app.get(
        "/label/vocab",
        response_model=VocabResponse,
        dependencies=[Depends(require_token)],
    )
    def get_label_vocab(
        version: str | None = Query(
            default=None,
            description="按版本回溯（如 v1-a1b2c3d4）；不填返回当前生效词表",
        ),
    ) -> VocabResponse:
        """查词表，以及某版词表长什么样（A23）。

        **为什么需要它**：词表是代码常量。改过之后，历史卡的 `types`
        就没人知道是按哪版打的 —— 而标签体系的价值全在可回溯。

        不带 `version` → 当前生效词表 + 它的版本号（顺带登记新版本）；
        带 `version` → 那一版的词表原文，不存在则 404。
        """
        registry = VocabRegistry(db_path_from_settings(cfg))
        if version is None:
            current = registry.current(cfg)
            vocab = effective_vocab(cfg)
            return VocabResponse(version=current, vocab=vocab, count=len(vocab))

        vocab = registry.get(version)
        if vocab is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"词表版本不存在: {version}",
            )
        return VocabResponse(version=version, vocab=vocab, count=len(vocab))

    @app.get(
        "/admin/label-review",
        response_model=LabelReviewListResponse,
        dependencies=[Depends(require_token)],
    )
    def list_label_review(
        limit: int | None = Query(default=None, ge=1, le=500),
        namespace: str | None = Query(default=None),
    ) -> LabelReviewListResponse:
        """列出待复核的**打标分歧**（B5）。

        注意这和 `GET /admin/review?bucket=need_review` 不是一回事（A24）：
        那边问「该不该留」，这边问「打得对不对」。两个队列不合并。

        数据来自 `LABEL_REVIEW` 表（规则层与 LLM 层不一致时才入队），
        不需要实时扫 Weaviate，所以比 `/admin/review` 便宜。

        `limit` 不给时用 `LABEL_REVIEW_BATCH`（周度复核批量）。
        原来这里是硬编码 50，配置项形同虚设（spec 025）。
        """
        ns = _namespace(namespace)
        queue = queue_from_settings(cfg)
        effective = limit if limit is not None else cfg.LABEL_REVIEW_BATCH
        items = [
            LabelReviewEntry(
                event_id=it.event_id,
                summary=it.summary,
                rules_types=it.rules_types,
                llm_types=it.llm_types,
                agreement=it.agreement,
                created_at=it.created_at,
            )
            for it in queue.list_pending(ns, limit=effective)
        ]
        return LabelReviewListResponse(items=items, total=queue.count_pending(ns))

    @app.post(
        "/admin/label-review/{event_id}/resolve",
        response_model=LabelReviewResolveResponse,
        dependencies=[Depends(require_token)],
    )
    def resolve_label_review(
        event_id: str, body: LabelReviewResolveRequest
    ) -> LabelReviewResolveResponse:
        """把一条打标分歧标记为已处理。

        **只标记，不改卡**。理由：`types` 参与 `event_id` 哈希（D1），
        改标签等于换一张卡 —— 那需要重新走写入链路，不是这里该做的事。
        这里记录「人看过并做了决定」，真正的修正由调用方重新 remember。
        """
        ns = _namespace(body.namespace)
        queue = queue_from_settings(cfg)
        ok = queue.resolve(ns, event_id, resolution=body.resolution)
        if not ok:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"没有待复核的打标分歧：{event_id}（可能已处理或从未入队）",
            )
        return LabelReviewResolveResponse(
            event_id=event_id, resolved=True, resolution=body.resolution
        )

    # ------------------------------------------------------ 别名拒绝留痕
    #
    # 别名声明从原话到图上一条边有两道判据，两侧都可能被拒。原来两边
    # 都不留痕迹 —— `印度人`、`科学家`、`种师道` 三次都是这么藏起来的。
    # 这两个接口把「为什么那条边没建」变成可以查、可以裁决的事。

    @app.get(
        "/admin/whoami",
        response_model=WhoAmIResponse,
        dependencies=[Depends(require_token)],
    )
    def whoami(namespace: str | None = Query(default=None)) -> WhoAmIResponse:
        """回答「我是谁」：`SELF_QQ` → uid → 各群显示名。

        为什么要这个接口：群名片天天变，只有 uid 稳。关系层抽出的主语可能是
        本人的某个群名片，没有这个锚点就分不清「我」和「别人」。
        """
        from memory.services.self_identity import resolve_self

        got = resolve_self(cfg, namespace=_namespace(namespace))
        return WhoAmIResponse(**got)

    @app.get(
        "/admin/namespaces",
        response_model=NamespaceListResponse,
        dependencies=[Depends(require_token)],
    )
    def list_namespaces_endpoint() -> NamespaceListResponse:
        """列出所有 namespace 与卡片数（先看清有什么，再决定删哪个）。"""
        from memory.services.purge import list_namespaces

        items = [NamespaceInfo(**it) for it in list_namespaces(cfg)]
        return NamespaceListResponse(items=items, total=len(items))

    @app.post(
        "/admin/namespaces/purge",
        response_model=PurgeResponse,
        dependencies=[Depends(require_token)],
    )
    def purge_namespace_endpoint(body: PurgeRequest) -> PurgeResponse:
        """删掉某 namespace 的三处数据（原文 / 卡片 / 图）。

        **默认 dry-run**：`apply=false` 只返回「将删多少」。
        真正删除要 `confirm` 精确等于 `purge <namespace>`。
        """
        from memory.services.purge import PurgeError, purge_namespace

        try:
            report = purge_namespace(
                cfg, body.namespace, confirm=body.confirm, apply=body.apply)
        except PurgeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return PurgeResponse(**report)

    @app.get(
        "/admin/entities/suppress",
        response_model=EntitySuppressListResponse,
        dependencies=[Depends(require_token)],
    )
    def list_entity_suppress(
        namespace: str | None = Query(default=None),
        status: str | None = Query(default=None),
    ) -> EntitySuppressListResponse:
        """列出被抑制的实体名（spec 044）。

        这些名字**不会**再被建成 `Entity` 节点 —— 主要是分词把带空格/emoji 的
        显示名切碎留下的产物（`Veronica ⊂ Veronica Davichi`）。

        `by_reason` 用来看「是不是整类被误杀」。
        """
        from memory.services.entity_suppress import store_for

        ns = _namespace(namespace)
        rows = store_for(cfg).list_all(ns, status=status)
        items = [
            EntitySuppressEntry(
                name=r["name"], reason=r["reason"], decided_by=r["decided_by"],
                status=r["status"], detail=r.get("detail") or "",
                updated_at=r.get("updated_at") or "",
            )
            for r in rows
        ]
        by_reason: dict[str, int] = {}
        for it in items:
            by_reason[it.reason] = by_reason.get(it.reason, 0) + 1
        return EntitySuppressListResponse(
            items=items, total=len(items), by_reason=by_reason
        )

    @app.get(
        "/admin/alias-rejects",
        response_model=AliasRejectListResponse,
        dependencies=[Depends(require_token)],
    )
    def list_alias_rejects(
        limit: int = Query(default=50, ge=1, le=500),
        reason: str | None = Query(default=None),
        namespace: str | None = Query(default=None),
    ) -> AliasRejectListResponse:
        """列出被拒的别名声明。

        `by_reason` 是最有用的一栏：某个 reason 数量突然涨起来，
        通常意味着判据把一整类名字误伤了（`科学家` 就是这么被发现的）。
        """
        from memory.services.alias_reject import queue_from_settings as reject_q

        ns = _namespace(namespace)
        queue = reject_q(cfg)
        items = [
            AliasRejectEntry(
                event_id=it.event_id,
                alias=it.alias,
                canonical=it.canonical,
                side=it.side,
                reason=it.reason,
                detail=it.detail,
                source_text=it.source_text,
                created_at=it.created_at,
                resolution=it.resolution,
            )
            for it in queue.list_pending(ns, limit=limit, reason=reason)
        ]
        return AliasRejectListResponse(
            items=items,
            total=queue.count_pending(ns, reason=reason),
            by_reason=queue.stats(ns),
        )

    @app.post(
        "/admin/alias-rejects/resolve",
        response_model=AliasRejectResolveResponse,
        dependencies=[Depends(require_token)],
    )
    def resolve_alias_reject(
        body: AliasRejectResolveRequest,
    ) -> AliasRejectResolveResponse:
        """裁决一条被拒的别名声明。

        `accepted` = **判据错了**，这条是真名字 → 顺手把边补建出来。
        补建走 `repair_accepted_edge()`，它 `force=True` 绕过判据：
        否则同一道判据会把边再拦一次，人否决了判据、图上却仍然没边。

        **先补图、后落库**，所以「补建失败」本身是个可查的状态：
        失败记 `accept_pending`，该行继续留在待办里可以重试（`MERGE` 幂等），
        绝不假装成功。

        `dismissed` / `deferred` 一律不碰图。
        """
        from memory.services.alias_apply import repair_accepted_edge
        from memory.services.alias_reject import queue_from_settings as reject_q

        ns = _namespace(body.namespace)
        repaired: bool | None = None
        effective = body.resolution

        if body.resolution == "accepted":
            repaired = repair_accepted_edge(
                namespace=ns,
                event_id=body.event_id,
                alias=body.alias,
                canonical=body.canonical,
                settings=cfg,
            )
            if not repaired:
                # 图写失败：不要记 accepted，否则这行会沉底，人以为修好了
                effective = "accept_pending"

        ok = reject_q(cfg).resolve(
            ns,
            event_id=body.event_id,
            alias=body.alias,
            canonical=body.canonical,
            side=body.side,
            resolution=effective,
        )
        if not ok:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="没有待处理的别名拒绝记录（可能已处理或从未入队）",
            )
        return AliasRejectResolveResponse(
            resolved=True, resolution=effective, repaired=repaired
        )

    @app.get(
        "/admin/alias-surnames",
        response_model=SurnameListResponse,
        dependencies=[Depends(require_token)],
    )
    def list_alias_surnames(
        namespace: str | None = Query(default=None),
    ) -> SurnameListResponse:
        """列出已声明的姓氏（`这人姓种`）。

        `active` 是**进程内当前生效的**（含启动时从表里灌的）——
        判据只认这个集合，所以它是「现在到底放过了什么」的真答案。
        """
        from memory.services.labeler import declared_surnames
        from memory.services.surname_decl import registry_from_settings

        ns = _namespace(namespace)
        items = [
            SurnameEntry(
                char=d.char,
                evidence=d.evidence,
                event_id=d.event_id,
                created_at=d.created_at,
            )
            for d in registry_from_settings(cfg).list_active(ns)
        ]
        return SurnameListResponse(
            items=items, active=sorted(declared_surnames())
        )

    @app.post(
        "/admin/alias-surnames",
        response_model=SurnameListResponse,
        dependencies=[Depends(require_token)],
    )
    def declare_alias_surname(
        body: SurnameDeclareRequest,
    ) -> SurnameListResponse:
        """声明姓氏。立即在**本进程**生效，并落库供下次启动灌回。"""
        from memory.services.labeler import declared_surnames, register_surnames
        from memory.services.surname_decl import registry_from_settings

        ns = _namespace(body.namespace)
        registry = registry_from_settings(cfg)
        fresh = registry.declare(
            ns, list(body.chars), evidence=body.evidence, event_id=None
        )
        register_surnames(body.chars)
        logger.info("通过管理接口声明姓氏 %s（新增 %d）", "".join(body.chars), fresh)
        items = [
            SurnameEntry(
                char=d.char,
                evidence=d.evidence,
                event_id=d.event_id,
                created_at=d.created_at,
            )
            for d in registry.list_active(ns)
        ]
        return SurnameListResponse(
            items=items, active=sorted(declared_surnames())
        )

    # ------------------------------------------------------------ forget

    @app.post(
        "/admin/forget",
        response_model=ForgetResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_forget(body: ForgetRequest) -> ForgetResponse:
        """手工遗忘一张卡（软删）。"""
        if body.reason not in ALLOWED_REASONS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"reason 必须是 {ALLOWED_REASONS} 之一",
            )
        try:
            result = forget_event(
                namespace=_namespace(body.namespace),
                event_id=body.event_id,
                reason=body.reason,
                settings=cfg,
            )
        except ForgetError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
            ) from exc
        return ForgetResponse(
            event_id=result.event_id,
            forgotten=result.forgotten,
            reason=result.reason,
        )

    # ------------------------------------------------- entity edit

    def _edit_response(result: EditResult) -> EntityEditResponse:
        if not result.ok:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=result.error
            )
        return EntityEditResponse(
            ok=result.ok,
            op=result.op,
            detail=result.detail,
            error=result.error,
        )

    @app.post(
        "/admin/entities/rename",
        response_model=EntityEditResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_rename_entity(body: EntityRenameRequest) -> EntityEditResponse:
        """改名。**无条件成功** —— `key` 是身份，`name` 只是显示名。

        改完如果有另一个实体也叫 `to_name`，那是合法的重名状态，
        各有各的 key，查询时都显示原文。
        """
        return _edit_response(
            rename_entity(
                _namespace(body.namespace),
                body.from_name,
                body.to_name,
                settings=cfg,
                reason=body.reason,
            )
        )

    @app.post(
        "/admin/entities/merge",
        response_model=EntityEditResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_merge_entities(body: EntityMergeRequest) -> EntityEditResponse:
        """合并。边搬过去，被并的降级成 `(:Alias)`，**节点不删**。"""
        return _edit_response(
            merge_entities(
                _namespace(body.namespace),
                body.from_name,
                body.to_name,
                settings=cfg,
                reason=body.reason,
                label=body.label,
            )
        )

    @app.post(
        "/admin/entities/split",
        response_model=EntityEditResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_split_entity(body: EntitySplitRequest) -> EntityEditResponse:
        """拆分。原节点标 `split_into` 留痕，边两边都连并标 `from_split`。"""
        return _edit_response(
            split_entity(
                _namespace(body.namespace),
                body.from_name,
                body.into,
                settings=cfg,
                reason=body.reason,
            )
        )

    @app.post(
        "/admin/entities/rebind",
        response_model=EntityEditResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_rebind_entity(body: EntityRebindRequest) -> EntityEditResponse:
        """解挂重挂：**只改这一条事件**的指向。

        `三哥主打的就是一个有声有色有味` → 这个「三哥」其实是印度人。
        别名层不动（`三哥` 确实可以指哥哥），旧节点也不删。
        """
        return _edit_response(
            rebind_event_entity(
                _namespace(body.namespace),
                body.event_id,
                body.from_name,
                body.to_name,
                settings=cfg,
                to_kind=body.to_kind,
                reason=body.reason,
            )
        )

    @app.get(
        "/admin/entities/edits",
        response_model=EntityEditListResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_list_entity_edits(
        namespace: str | None = Query(default=None),
        op: str | None = Query(default=None),
        target: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=500),
    ) -> EntityEditListResponse:
        """查纠错痕迹（改 / 拆 / 合 / 解挂），按时间倒序。只读。

        「纠错是修正，不是抹除痕迹」—— 光有写接口不算数，痕迹得能查。
        `op` ∈ {rename, merge, split, rebind}，`target` 是当时操作的实体名。
        """
        from memory.services.entity_edit import list_edits

        result = list_edits(
            _namespace(namespace),
            settings=cfg,
            op=op,
            target=target,
            limit=limit,
        )
        return EntityEditListResponse(
            items=[EntityEditEntry(**i) for i in result["items"]],
            total=result["total"],
        )

    # ------------------------------------------------------- aliases

    @app.post(
        "/admin/aliases/resolve",
        response_model=AliasResolveResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_resolve_aliases(body: AliasResolveRequest) -> AliasResolveResponse:
        """对存疑的别名声明跑 LLM 推断。

        `糖包就是那个AI里最弱智的` 这类右边是描述的，规则层标 `uncertain`
        且不建边。这里让 LLM 从**图上已有的对象**里找「最弱智的AI」是谁。

        单卡模式（给了 `event_id`）返单条报告；否则扫命名空间。
        """
        ns = _namespace(body.namespace)
        if body.event_id:
            report = resolve_event_aliases(
                ns,
                body.event_id,
                settings=cfg,
                timeout_s=body.timeout_s,
            )
            return AliasResolveResponse(
                mode="event", items=[report.to_dict()], total=1
            )

        reports = resolve_namespace_aliases(
            ns,
            settings=cfg,
            timeout_s=body.timeout_s,
            limit=body.limit,
        )
        return AliasResolveResponse(
            mode="namespace",
            items=[r.to_dict() for r in reports],
            total=len(reports),
        )

    # ------------------------------------------------------------ sweep

    @app.post(
        "/admin/forget/sweep",
        response_model=SweepResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_sweep(body: SweepRequest) -> SweepResponse:
        """遗忘扫描报告。

        **A12：P0 传 dry_run=false 必须返回 400** —— 误删率闸门未过之前
        不允许任何自动删除。
        """
        if not body.dry_run:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="P0 只支持 dry_run=true：误删率闸门（A12）未通过前不允许自动删除",
            )

        ns = _namespace(body.namespace)
        result = scan(cfg, ns, rows=_load_all(cfg, ns), limit=body.limit)
        rows = result.candidates
        report = result.report
        graph_degraded = result.graph_degraded
        summaries = {r.event_id: r.summary for r in rows}
        # 报告只抽样 SAFE_TO_DELETE，供人工判断误删率
        sample = [
            ReviewItem(
                event_id=v.event_id,
                bucket=v.bucket,
                reason=v.reason,
                idle_days=v.idle_days,
                age_days=v.age_days,
                summary=summaries.get(v.event_id),
            )
            for v in report.by_bucket(BUCKET_SAFE_TO_DELETE)
        ]
        return SweepResponse(
            buckets=report.buckets,
            dry_run=True,
            sample=sample,
            graph_degraded=graph_degraded,
        )

    # ------------------------------------------------- events（4.6 / 4.7 / 4.4）

    def _event_store() -> WeaviateStore:
        # 每次新开一个：管理接口是低频人工操作，不值得维护长连接池，
        # 而且用完就 close 能让「忘了关」这类问题当场暴露。
        return WeaviateStore(cfg)

    @app.patch(
        "/admin/event/{event_id}",
        response_model=EventPatchResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_patch_event(
        event_id: str, body: EventPatchRequest
    ) -> EventPatchResponse:
        """改 `pinned` / `retention`（ADR 4.6）。

        **幂等**：值没变就不写，`updated_at` 保持不变。这不是省事 ——
        如果每次都写，审计里「这条被改过几次」就永久失真了。

        `pinned=true` 同时写 `pinned_source="manual"`：缺了它就没法区分
        人工钉住和规则钉住，而 D7 的保护逻辑要靠这个区分。
        解钉时**不动** `pinned_source`，保留「曾被谁钉过」的痕迹。
        """
        ns = _namespace(body.namespace)
        extra_keys = set(body.model_extra or {}) - {"namespace"}
        if extra_keys:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"这些字段不允许直接改: {sorted(extra_keys)}；"
                    "只能改 pinned / retention（改 summary/types 请走标签复核或重建）"
                ),
            )
        if body.pinned is None and body.retention is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="至少要改一个字段：pinned / retention",
            )

        store = _event_store()
        try:
            current = store.get_by_event_id(ns, event_id)
            if current is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"事件卡不存在: {event_id}",
                )

            props: dict[str, Any] = {}
            if body.pinned is not None and bool(current.get("pinned")) != body.pinned:
                props["pinned"] = body.pinned
                if body.pinned:
                    props["pinned_source"] = "manual"
            if (
                body.retention is not None
                and current.get("retention") != body.retention
            ):
                props["retention"] = body.retention

            if props:
                props["updated_at"] = datetime.now(timezone.utc).isoformat()
                try:
                    found = store.update_fields(event_id, ns, properties=props)
                except ValueError as exc:
                    # 白名单外字段：校验在发请求前，索引里不会留半截状态
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
                    ) from exc
                if not found:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"事件卡不存在: {event_id}",
                    )
                current = store.get_by_event_id(ns, event_id) or {
                    **current,
                    **props,
                }

            return EventPatchResponse(
                event_id=event_id,
                pinned=current.get("pinned"),
                pinned_source=current.get("pinned_source"),
                retention=current.get("retention"),
                updated_at=current.get("updated_at"),
            )
        except WeaviateStoreError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"索引层不可用: {exc}",
            ) from exc
        finally:
            store.close()

    @app.delete(
        "/admin/event/{event_id}",
        response_model=EventDeleteResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_delete_event(
        event_id: str, body: EventDeleteRequest | None = None
    ) -> EventDeleteResponse:
        """软删一条事件卡（ADR 4.7）。

        **`hard=true` 一律 400**。这不是「还没实现」—— D7 + A9 规定事实层
        永不物理删，所以它在入口就被关死，连降级路径都没有。

        **幂等**：已软删的直接返回原来的 `deleted_at`，不再写一次。
        否则每次重试刷新时间戳，审计里「什么时候删的」就永远是最后一次调用。
        """
        req = body or EventDeleteRequest()
        ns = _namespace(req.namespace)

        if req.hard:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="只允许软删：hard=true 被拒绝（D7/A9 事实层永不物理删）",
            )
        if req.reason not in ADMIN_REASONS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"reason 必须是 {ADMIN_REASONS} 之一",
            )

        store = _event_store()
        try:
            current = store.get_by_event_id(ns, event_id)
            if current is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"事件卡不存在: {event_id}",
                )
            if current.get("is_deleted"):
                return EventDeleteResponse(
                    event_id=event_id, deleted_at=current.get("deleted_at")
                )

            forget_event(
                namespace=ns,
                event_id=event_id,
                reason=req.reason,
                settings=cfg,
                store=store,
            )
            after = store.get_by_event_id(ns, event_id) or {}
            return EventDeleteResponse(
                event_id=event_id, deleted_at=after.get("deleted_at")
            )
        except ForgetError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
            ) from exc
        except WeaviateStoreError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"索引层不可用: {exc}",
            ) from exc
        finally:
            store.close()

    @app.post(
        "/admin/archive",
        response_model=ArchiveResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_archive(body: ArchiveRequest) -> ArchiveResponse:
        """热冷逻辑分层报告（ADR 4.4）。

        **P0 一条都不搬**：不管传什么 `dry_run`，`moved` 恒 0、`mode` 恒
        `logical`。先让「有多少卡进入冷区」这个数字可见，再决定何时开搬 ——
        自动搬迁和 `forget` 的 `dry_run=true` 强制是同一套谨慎逻辑。

        与 `forget` 的职责分离（4.7 硬约束）：`archive` 按**时间**分层，
        `forget` 按**空闲 + 召回收**淘汰三桶。两者不共用一个 service。
        """
        ns = _namespace(body.namespace)
        # A4：不传就用配置。**不能硬编码默认值** —— 那样 ARCHIVE_WINDOW_DAYS
        # 改了对行为零影响，配置项形同虚设。
        window_days = (
            body.window_days if body.window_days is not None else cfg.ARCHIVE_WINDOW_DAYS
        )
        if window_days < 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="window_days 必须 >= 1",
            )

        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=window_days)
        ).isoformat()
        store = _event_store()
        try:
            candidates, scanned = store.count_older_than(ns, cutoff=cutoff)
        except WeaviateStoreError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"索引层不可用: {exc}",
            ) from exc
        finally:
            store.close()

        return ArchiveResponse(
            window_days=window_days,
            candidates=candidates,
            scanned=scanned,
        )

    # ------------------------------------------------- recall 调试（4.9）

    @app.post(
        "/admin/recall",
        response_model=AdminRecallResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_recall(body: AdminRecallRequest) -> AdminRecallResponse:
        """管理侧召回（调试用）。与 MCP `memory_recall` 走同一套 service。

        **必须带 `trace_store`**：不传就不产 `trace_id`，
        下游 `/admin/recall/{trace_id}/feedback` 永远关联不上 ——
        这是 4.9 两个接口唯一的耦合点。

        存储初始化容错（与 MCP 侧同策略）：trace 是辅助数据，
        账本写不了不该连累「查记忆」这件正事。
        """
        ns = _namespace(body.namespace)
        if not body.query or not body.query.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="query 必须是非空字符串",
            )

        try:
            trace_store = trace_store_from_settings(cfg)
        except Exception as exc:  # noqa: BLE001 - 放弃 feedback 能力，召回照常
            logger.warning("引用凭据存储不可用，本次召回不带 trace_id: %s", exc)
            trace_store = None

        # spec 065 附录：接上召回计数器（A13/A19 的「被用过」判定靠它）。
        # 用**单例** —— 每次新建会让缓冲区永远填不满，计数一条也写不下去。
        try:
            from memory.services.recall_count import get_counter as _get_counter

            _counter = _get_counter(cfg)
        except Exception as exc:  # noqa: BLE001 - 计数是派生数据，不影响召回
            logger.warning("召回计数器不可用（本次不计数）: %s", exc)
            _counter = None

        try:
            result = recall(
                body.query,
                namespace=ns,
                settings=cfg,
                trace_store=trace_store,
                budget_ms=body.budget_ms,
                need_detail=body.need_detail,
                counter=_counter,
            )
        except RecallUnavailableError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"事实源不可用: {exc}",
            ) from exc
        return AdminRecallResponse(**result.to_payload())

    @app.post(
        "/admin/recall/{trace_id}/feedback",
        response_model=RecallFeedbackResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_recall_feedback(
        trace_id: str, body: RecallFeedbackRequest
    ) -> RecallFeedbackResponse:
        """回报本次引用了哪些材料（ADR 4.9 / C.B6）。

        `confirmed_by_use` 的**唯一写入通道** —— 系统不猜「提到」还是「用了」。
        幂等键 `(trace_id, event_id)`，重复上报只计一次。

        trace 不存在 → **404**（调用方传错了 id）；
        域不匹配 / id 不在返回集里 → **400**（请求本身有问题）。
        两者必须分开，否则调用方分不清「重试」还是「改参数」。
        """
        ns = _namespace(body.namespace)
        try:
            outcome = submit_feedback(
                namespace=ns,
                trace_id=trace_id,
                used_material_ids=body.used_material_ids,
                settings=cfg,
            )
        except TraceNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
            ) from exc
        except FeedbackError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc

        return RecallFeedbackResponse(
            trace_id=trace_id,
            accepted=outcome.accepted,
            deduped=outcome.deduped,
            incremented=list(outcome.incremented or []),
            rejected=list(outcome.rejected or []),
        )

    # ------------------------------------------------- 原文层（4.2 / 4.8）

    # ------------------------------------------- 实体屏蔽（spec 062）

    def _block_store():
        from memory.services.entity_block import store_for

        return store_for(cfg)

    @app.get(
        "/admin/entities/block",
        response_model=BlockListResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_block_list(namespace: str | None = None) -> BlockListResponse:
        """列出被屏蔽的实体（这些人的事不会再出现在召回结果里）。"""
        ns = _namespace(namespace)
        rows = _block_store().list_all(ns)
        return BlockListResponse(
            namespace=ns,
            items=[BlockedItem(name=b.name, reason=b.reason,
                               created_at=b.created_at) for b in rows],
        )

    @app.put(
        "/admin/entities/block",
        response_model=BlockedItem,
        dependencies=[Depends(require_token)],
    )
    def admin_block_set(
        body: BlockSetRequest, namespace: str | None = None, name: str = ""
    ) -> BlockedItem:
        """屏蔽一个实体：它的事**不再出现在召回结果里**。

        **不删历史** —— 事实层完整保留。解除后立刻回来。

        与 `forget` 的区别：那个是软删单条（事实层也不再用）；
        这是检索时过滤（随时可逆）。

        与 `attention=0` 的区别：那个只是默认档（低档摘要），**照样被召回**。
        """
        ns = _namespace(namespace)
        clean = (name or "").strip()
        if not clean:
            raise HTTPException(status_code=400, detail="name 不能为空")
        try:
            got = _block_store().add(ns, clean, reason=body.reason)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return BlockedItem(name=got.name, reason=got.reason,
                           created_at=got.created_at)

    @app.delete(
        "/admin/entities/block",
        dependencies=[Depends(require_token)],
    )
    def admin_block_delete(namespace: str | None = None, name: str = "") -> dict:
        """解除屏蔽 —— 历史记忆立刻重新可见（因为只是过滤，没删）。"""
        ns = _namespace(namespace)
        clean = (name or "").strip()
        if not clean:
            raise HTTPException(status_code=400, detail="name 不能为空")
        return {"namespace": ns, "name": clean,
                "removed": _block_store().remove(ns, clean)}

    # ------------------------------------------- 实体关注度（spec 053 第①层）

    def _attention_store():
        from memory.services.entity_attention import AttentionStore
        from memory.services.raw_quote import db_path_from_settings

        return AttentionStore(db_path_from_settings(cfg))

    @app.get(
        "/admin/entities/attention",
        response_model=AttentionListResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_attention_list(namespace: str | None = None) -> AttentionListResponse:
        """列出已设置关注度的实体（按关注度降序）。"""
        from memory.services.entity_attention import TIER_HIGH, TIER_LOW, detail_level

        ns = _namespace(namespace)
        rows = _attention_store().list_all(ns)
        return AttentionListResponse(
            namespace=ns,
            items=[
                AttentionItem(
                    name=a.name,
                    attention=a.attention,
                    since=a.since,
                    note=a.note,
                    decided_by=a.decided_by,
                    detail_level=detail_level(a.attention),
                )
                for a in rows
            ],
            tier_low=TIER_LOW,
            tier_high=TIER_HIGH,
        )

    @app.put(
        "/admin/entities/attention",
        response_model=AttentionItem,
        dependencies=[Depends(require_token)],
    )
    def admin_attention_set(
        body: AttentionSetRequest, namespace: str | None = None, name: str = ""
    ) -> AttentionItem:
        """设置某实体的关注度（0–1）。

        **只影响之后新写入的记忆**：早期卡一字不改（spec 053 的设计意图 ——
        模拟「刚认识时记得少、后来越来越细」，改写老卡等于伪造记忆）。
        """
        from memory.services.entity_attention import detail_level

        ns = _namespace(namespace)
        clean = (name or "").strip()
        if not clean:
            raise HTTPException(status_code=400, detail="name 不能为空")
        try:
            got = _attention_store().set(
                ns, clean, body.attention,
                note=body.note, decided_by=body.decided_by or "manual",
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return AttentionItem(
            name=got.name, attention=got.attention, since=got.since,
            note=got.note, decided_by=got.decided_by,
            detail_level=detail_level(got.attention),
        )

    @app.delete(
        "/admin/entities/attention",
        dependencies=[Depends(require_token)],
    )
    def admin_attention_delete(namespace: str | None = None, name: str = "") -> dict:
        """取消关注度（回到默认低档）。"""
        ns = _namespace(namespace)
        clean = (name or "").strip()
        if not clean:
            raise HTTPException(status_code=400, detail="name 不能为空")
        removed = _attention_store().delete(ns, clean)
        return {"namespace": ns, "name": clean, "removed": removed}

    @app.post(
        "/admin/realtime",
        response_model=RealtimeResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_realtime(body: RealtimeRequest) -> RealtimeResponse:
        """单条消息即时入库（spec 056）。

        **图片走保存动作**：取图 → 视觉概括 → 文本化写进 `raw_quote.text`。

        ## 顺序：先概括，再算 id，一次写入

        `quote_id` 由 text 哈希决定。如果先写占位符版本、概括后再改文本，
        `quote_id` 会变 —— **同一条消息重发会因为「概括是否成功」落到不同 id**，
        幂等就破了。所以先概括完再算 id。

        代价是这条路径会慢 2-5 秒（一次视觉调用），换 id 稳定。

        ## 降级

        概括失败/关闭/超时 → 保留 `[图片] <hash>.<ext>` 占位符，
        **绝不丢消息**。
        """
        from memory.services import image_caption as cap
        from memory.services.raw_quote import (
            RawQuoteStore,
            db_path_from_settings,
            quote_id_for,
        )

        ns = _namespace(body.namespace)
        raw_store = RawQuoteStore(db_path_from_settings(cfg))

        # 1) 逐张图概括（成功→描述，失败→占位符）
        img_results: list[dict[str, str]] = []
        markers: list[str] = []
        should_caption = (
            bool(body.images)
            and not body.skip_caption
            and getattr(cfg, "IMAGE_CAPTION_ENABLED", False)
        )

        # 上下文：同 session 最近几条（帮模型判断「这个」指什么）
        ctx: list[str] = []
        if should_caption:
            try:
                ctx = [r.text for r in raw_store.recent_for_session(
                    ns, body.session_id or "", limit=3) if (r.text or "").strip()]
            except Exception:  # noqa: BLE001 - 没上下文也能概括
                ctx = []

        for img in body.images or []:
            ext = (img.ext or "jpg").lstrip(".")
            fallback = f"[图片] {img.hash}.{ext}" if img.hash else "[图片]"
            src = img.path or img.url or ""
            if not src:
                markers.append(fallback)
                img_results.append({"status": "no_source", "text": fallback})
                continue
            cap_text = cap.caption(src, settings=cfg, context=ctx) if should_caption else None
            if cap_text:
                marker = cap.render_marker(cap_text)
                markers.append(marker)
                img_results.append({"status": "caption", "text": marker,
                                    "source": src})
            else:
                markers.append(fallback)
                img_results.append({"status": "placeholder", "text": fallback,
                                    "source": src})

        # 2) 组装最终文本
        parts: list[str] = []
        if (body.text or "").strip():
            parts.append(body.text.strip())
        parts.extend(markers)
        final_text = "\n".join(p for p in parts if p)
        if not final_text:
            raise HTTPException(status_code=400, detail="text 与 images 不能同时为空")

        # 3) 一次写入
        #
        # **`quote_id` 的哈希输入必须含图片指纹，不能只靠 `final_text`。**
        #
        # 踩过的坑：`final_text` 是视觉模型概括出来的，而它**每次措辞都不同**
        # （实测同一张图两次得到「铁栏杆后，一名长发女子穿白上衣…」和
        # 「一名长发女子站在铁栏杆后…」）。于是 text 变 → id 变 →
        # 同一条消息重复入库，两次都 `created=True`。
        #
        # 身份应该由「输入是什么」（用户原话 + 图片指纹）决定，
        # 而不是「我把它概括成了什么」。照片的 id 由照片本身算，
        # 不由识别结果算。
        _img_identity = "|".join(
            f"{(i.hash or '').strip()}:{(i.ext or '').strip()}"
            for i in (body.images or [])
            if (i.hash or "").strip()
        )
        # **身份用「用户原话」，不是 `final_text`。**
        #
        # `final_text` 含视觉概括结果，而概括每次措辞不同 —— 拿它算哈希
        # 等于把幂等建立在「模型输出稳定」上，那个假设不成立。
        #
        # 身份 = 输入（原话 + 图片指纹）；`final_text` 只决定「写进库的文本
        # 长什么样」。纯图片消息时 `body.text` 为空，身份由图片指纹 +
        # 时间 + 会话决定 —— 正确（同一张图同一时刻就是同一条）。
        qid = quote_id_for(
            namespace=ns, source=body.source, session_id=body.session_id,
            ts=body.ts, text=(body.text or "").strip(),
            identity_suffix=_img_identity or None,
        )
        created = raw_store.put(
            namespace=ns, quote_id=qid, text=final_text, role=body.role,
            source=body.source, ts=body.ts, session_id=body.session_id,
        )

        # spec 053 补充：实时入口不切分，所以 attention 只能写表（影响之后）。
        if body.attention is not None:
            from memory.services.remember import _remember_attention

            try:
                _remember_attention(
                    namespace=ns, summary=final_text,
                    attention=float(body.attention), settings=cfg,
                )
            except Exception as exc:  # noqa: BLE001 - 增强项
                logger.warning("realtime 写关注度失败（已忽略）: %s", exc)
        return RealtimeResponse(
            quote_id=qid,
            created=bool(created),
            text=final_text,
            images=img_results,
            note="原文已落；要建卡请把这条喂给 /admin/ingest",
        )

    @app.post(
        "/admin/memory/commit",
        response_model=CommitResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_memory_commit(body: CommitRequest) -> CommitResponse:
        """提交「一轮对话 + 我对这一轮的记忆决策」（spec 068）。

        ## 为什么不是再来一次 `/admin/ingest`

        `ingest` 收到的是一批**原始消息**，切分交给系统（`llm_split` 二分）。
        而外接的聊天 LLM 每一轮都在读完整上下文 —— 它已经知道这段讲了
        几件事、各是谁、该挂哪句话。再让系统切一次，既重复劳动又切不准。

        这个入口的语义是：**「我刚理解了一轮对话，这是我的记忆决策」**。

        ## 系统只做三件事

        1. 写原文（`RawQuoteStore.put`，同一条消息永远同 `quote_id`）
        2. 建卡（`source_indices` 精确挂原文，不整批挂）
        3. 写图（`remember_event` 内部完成）

        **不切分、不额外调 LLM。** jieba 只用来复核 LLM 给的名字
        （先把它们灌进词典，免得 `鱼鱼子` 被切成 `鱼` + `鱼子`）。

        ## 幂等

        同一份请求重发两次 → `quote_ids` / `event_ids` 完全一致，
        `created` 第二次全为 False。依据是 spec 067 的锚定：卡的 id 由
        原文决定，不由摘要措辞决定。

        ## 返回

        `quote_ids` 与 `context` **等长同序**，`event_ids[i]` 对应
        `events[i]`。`created[i]=False` 表示那张卡已存在（本次只做了补写）。
        """
        if not body.context:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="context 不能为空（commit 通道要把原文一起带上）",
            )

        ns = _namespace(body.namespace)
        if body.trigger is not None:
            # 只留痕：这条消息「为什么现在记」是决策依据，值得在日志里能查。
            logger.info(
                "commit 触发 | ns=%s | speaker=%r | %s",
                ns,
                body.trigger.speaker,
                (body.trigger.text or "")[:40],
            )

        try:
            outcome = run_commit(
                namespace=ns,
                settings=cfg,
                source=body.source,
                session_id=body.session_id,
                context=[t.model_dump() for t in body.context],
                events=[e.model_dump() for e in body.events],
                # trigger 不在 context 里时由 service 一并落库 ——
                # 否则那条真实消息就永久丢了（spec 068 复核后修）。
                trigger=(body.trigger.model_dump() if body.trigger else None),
            )
        except CommitError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        except GuardError as exc:
            # 单条摘要不合法：是调用方的参数问题，不是服务挂了
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        except EmbeddingError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"embedding 服务不可用: {exc}",
            ) from exc
        except WeaviateStoreError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"索引层不可用: {exc}",
            ) from exc

        return CommitResponse(
            quote_ids=outcome.quote_ids,
            event_ids=outcome.event_ids,
            created=outcome.created,
            entities_used=outcome.entities_used,
        )

    @app.post(
        "/admin/ingest",
        response_model=IngestResponse,
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(require_token)],
    )
    def admin_ingest(
        body: IngestRequest, background: BackgroundTasks, response: Response
    ) -> IngestResponse:
        """批量导入历史对话（ADR 4.2）。

        三件事按顺序发生，缺一件都会让 202 变成黑洞：

        1. **原文先同步落库**：202 返回时 `GET /raw/{quote_id}` 就该能查到。
           如果等后台再写，调用方拿到 job_id 的那一秒是查不到原文的。
        2. **dedupe_key 幂等**：同值再提交返回**已有 job**，不重跑 ——
           重跑会把 LLM 切分结果变一遍，同一批对话产出不同的卡。
        3. **整批 do_not_store 走 200 rejected**：`job_id` 为 null，
           因为它压根不会执行（ADR 4.2 的响应语义）。
        """
        ns = _namespace(body.namespace)
        dedupe_key = (body.dedupe_key or "").strip()
        if not dedupe_key:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="dedupe_key 不能为空（客户端靠它防重复提交）",
            )
        if not body.turns:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="turns 不能为空"
            )

        # 名册要在**切分之前**注册 —— `remember_event` 内部会调
        # `extract_entities`，那时候名册必须已经在模块状态里。
        #
        # spec 043：roster 可能是「纯名字」或「带账号信息」两种形态。
        # 带账号信息时顺手写 `(:Account)-[:OPERATED_BY]->(:Person)`，
        # 让「同一个 uid 改名」「同名不同 uid」在图上可区分。
        non_han: list[str] = []
        skipped_names: list[dict[str, str]] = []
        if body.roster:
            from memory.services import identity as _identity
            from memory.services import labeler as _labeler

            names, idents, skipped_names = _identity.split_roster(body.roster)
            added = _labeler.register_roster(names)
            logger.info(
                "ingest 注册名册 %d 个（新增 %d，总计 %d）| job=%s",
                len(names),
                added,
                len(_labeler.roster_names()),
                dedupe_key,
            )
            if skipped_names:
                # spec 043：被挡的带原因（service / ethnic_name / placeholder）
                by_kind: dict[str, list[str]] = {}
                for item in skipped_names:
                    by_kind.setdefault(item["kind"], []).append(item["name"])
                logger.warning(
                    "名册过滤 %d 个 | %s | job=%s",
                    len(skipped_names),
                    {k: v[:5] for k, v in by_kind.items()},
                    dedupe_key,
                )
            if idents:
                # spec 045：先登记「名字 → uid」，本批卡片写入才会用 uid 键。
                # 必须在 ensure_identities 之前 —— 它内部也会登记一次，
                # 但卡片是后台任务，越早登记越不容易漏。
                from memory.services.person_key import register_name_uid

                mapping: dict[str, str] = {}
                for ident in idents:
                    for candidate in ident.candidate_names():
                        mapping.setdefault(candidate, ident.uid)
                    mapping.setdefault(ident.display_name, ident.uid)
                logger.info(
                    "登记名字→uid %d 个 | job=%s", register_name_uid(mapping), dedupe_key
                )
                stats = _identity.ensure_identities(
                    namespace=ns, identities=idents, settings=cfg
                )
                logger.info("账号层写入 | job=%s | %s", dedupe_key, stats)

        normalized = [normalize_turn(t.model_dump()) for t in body.turns]
        valid = [t for t in normalized if t is not None]
        invalid = len(body.turns) - len(valid)
        if not valid:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="没有一条合法的 turn（需要非空 text + 合法 role）",
            )

        job_store = IngestJobStore(db_path_from_settings(cfg))
        existing = job_store.find_by_dedupe(ns, dedupe_key)
        if existing is not None:
            # 幂等：连状态一起回，调用方不用猜上一次跑完没有
            return IngestResponse(
                job_id=existing.job_id,
                status=existing.status,
                events_created=existing.events_created,
                turns_total=existing.turns_total,
                turns_skipped=existing.turns_skipped,
            )

        usable = [t for t in valid if not t["do_not_store"]]
        skipped = (len(valid) - len(usable)) + invalid

        if not usable:
            job_store.create(
                namespace=ns,
                dedupe_key=dedupe_key,
                source=body.source,
                session_id=body.session_id,
                turns_total=len(valid),
                turns_skipped=skipped,
                status=JOB_REJECTED,
                error="do_not_store",
            )
            # ADR 4.2：整批被拦是 **200**，不是 202 —— 它根本不会执行
            response.status_code = status.HTTP_200_OK
            return IngestResponse(
                job_id=None,
                status=JOB_REJECTED,
                reason="do_not_store",
                turns_total=len(valid),
                turns_skipped=skipped,
            )

        raw_store = RawQuoteStore(db_path_from_settings(cfg))
        quote_ids: list[str] = []
        for turn in usable:
            qid = quote_id_for(
                namespace=ns,
                source=body.source,
                session_id=body.session_id,
                ts=turn["ts"],
                text=turn["text"],
            )
            raw_store.put(
                namespace=ns,
                quote_id=qid,
                text=turn["text"],
                role=turn["role"],
                source=body.source,
                ts=turn["ts"],
                session_id=body.session_id,
                # 引用信息（spec 080 T6-f）：别名推断的锚点
                msg_id=turn.get("msg_id"),
                reply_to=turn.get("reply_to"),
            )
            quote_ids.append(qid)

        # 别名证据累积（增强项：失败只记日志，绝不拖垮摄取）
        try:
            from memory.core.alias_from_reply import (
                collect_evidence,
                collect_mention_evidence,
            )
            from memory.services.alias_reply_store import AliasReplyStore

            _msgs = [
                {
                    "msg_id": t.get("msg_id"),
                    "ts": t.get("ts"),
                    "sender": _speaker_of_turn(t),
                    "text": t["text"],
                    "reply_to": t.get("reply_to"),
                    "reply_summary": t.get("reply_summary"),
                }
                for t in usable
                if t.get("msg_id")
            ]
            if _msgs:
                _ev = collect_evidence(_msgs) + collect_mention_evidence(_msgs)
                if _ev:
                    _added = AliasReplyStore.from_settings().record(ns, _ev)
                    if _added:
                        logger.info("ingest 别名证据 +%d 条", _added)
        except Exception as exc:  # noqa: BLE001 - 增强项
            logger.warning("ingest 别名证据累积失败（忽略）: %s: %s",
                           type(exc).__name__, exc)

        job = job_store.create(
            namespace=ns,
            dedupe_key=dedupe_key,
            source=body.source,
            session_id=body.session_id,
            turns_total=len(valid),
            turns_skipped=skipped,
            status=JOB_QUEUED,
        )
        background.add_task(
            run_ingest,
            job_id=job.job_id,
            namespace=ns,
            session_id=body.session_id,
            turns=usable,
            quote_ids=quote_ids,
            settings=cfg,
            # spec 053 补充：调用方可以给这一批指定关注度，
            # 它会直接决定摘要详略（优先于查表）。
            attention=body.attention,
        )
        return IngestResponse(
            job_id=job.job_id,
            status=job.status,
            turns_total=job.turns_total,
            turns_skipped=job.turns_skipped,
        )

    @app.get(
        "/admin/ingest/{job_id}",
        response_model=IngestJobResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_ingest_job(job_id: str) -> IngestJobResponse:
        """查导入进度（ADR 未定义，但 `202 {job_id}` 之后必须有它）。

        没有这个接口，`202` 就只是「我收到了」四个字 ——
        调用方永远不知道那批对话到底进去没有。
        """
        job = IngestJobStore(db_path_from_settings(cfg)).get(job_id)
        if job is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=f"任务不存在: {job_id}"
            )
        return IngestJobResponse(**job.to_dict())

    @app.get(
        "/admin/raw/{quote_id}",
        response_model=RawQuoteResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_raw(quote_id: str, namespace: str | None = None) -> RawQuoteResponse:
        """按 quote_id 取回原文（ADR 4.8）。

        **软删事件卡后仍返回 200**（A32）—— `raw_quote` 没有删除路径，
        所以这里不需要任何 `is_deleted` 判断。不是漏了，是设计如此。

        `event_ids` 靠扫 Weaviate 反查（不建反向索引，理由见 005 Notes）。
        """
        ns = _namespace(namespace)
        raw = RawQuoteStore(db_path_from_settings(cfg)).get(ns, quote_id)
        if raw is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=f"原文不存在: {quote_id}"
            )

        store = _event_store()
        lookup_ok = True
        rows: list = []
        try:
            rows = store.list_all(ns, limit=_RAW_SCAN_LIMIT)
        except WeaviateStoreError as exc:
            # 原文是事实层，反查挂了不该把原文也藏起来（A32 的精神）；
            # 但**更不能返回空 event_ids 假装「这张卡没生成过事件」** ——
            # 所以降级成 `lookup_ok=false`，让「不知道」和「确定没有」分得开。
            logger.warning("原文反查事件卡失败（lookup_ok=false）: %s", exc)
            lookup_ok = False
        finally:
            store.close()

        event_ids = [
            str(r.get("event_id"))
            for r in rows
            if quote_id in (r.get("raw_quote_ids") or [])
        ]
        payload = raw.to_dict()
        payload.pop("created_at", None)
        return RawQuoteResponse(
            **payload,
            event_ids=event_ids,
            scanned=len(rows),
            truncated=len(rows) >= _RAW_SCAN_LIMIT,
            lookup_ok=lookup_ok,
        )

    @app.get(
        "/admin/events",
        response_model=EventListResponse,
        dependencies=[Depends(require_token)],
    )
    def admin_events(
        namespace: str | None = None,
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ) -> EventListResponse:
        """列出当前域的事件卡（分页，按 `date_start` 倒序）。

        「软删可写」的前提是**先能看见卡**。现有接口里只有 `/admin/review`
        （仅复核队列）和 `/admin/entities/edits`（仅纠错痕迹），
        没有一个「列出这个域的卡」的入口 —— 所以补这一个，只读。

        `list_all()` 本身已排除已软删的卡，这里不再过滤；
        否则「已删的看不见」这个行为会被实现两遍，将来改一处漏一处。
        """
        ns = _namespace(namespace)
        store = _event_store()
        try:
            rows = store.list_all(ns, limit=_EVENTS_SCAN_LIMIT)
        except WeaviateStoreError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"事件库不可用: {exc}",
            ) from exc
        finally:
            store.close()

        # `Get` 不保证顺序，显式按日期倒序 —— 列表页最上面应该是最近的事
        rows.sort(key=lambda r: str(r.get("date_start") or ""), reverse=True)
        page = rows[offset : offset + limit]
        items = [
            EventListItem(
                event_id=str(r.get("event_id")),
                summary=str(r.get("summary") or ""),
                date_start=str(r.get("date_start") or ""),
                date_end=r.get("date_end"),
                types=[str(t) for t in (r.get("types") or [])],
                importance=str(r.get("importance") or ""),
                pinned=bool(r.get("pinned", False)),
                is_deleted=bool(r.get("is_deleted", False)),
                raw_quote_ids=[str(q) for q in (r.get("raw_quote_ids") or [])],
                recall_count=int(r.get("recall_count") or 0),
            )
            for r in page
        ]
        return EventListResponse(total=len(rows), items=items)

    # ------------------------------------------------- 管理台静态页（M5 / 006）

    if _WEB_DIR.is_dir():
        # `/ui` 下的 HTML 本身不鉴权 —— 它只是一个空壳，所有数据都要 token。
        # 把 token 挡在 HTML 外面没有意义（静态文件不含任何秘密），
        # 真正的边界在 `/admin/*` 的 `require_token` 上。
        app.mount("/ui", StaticFiles(directory=str(_WEB_DIR), html=True), name="ui")

    return app


# ---------------------------------------------------------------- 辅助


def _constant_time_eq(a: str, b: str) -> bool:
    if len(a) != len(b):
        return False
    diff = 0
    for x, y in zip(a.encode(), b.encode()):
        diff |= x ^ y
    return diff == 0


def _load_all(cfg: Settings, namespace: str) -> list[ForgetCandidate]:
    """从 Weaviate 拉当前 namespace 下未删除的卡，转成分类输入。

    `last_recalled_at` 不在 Weaviate schema 里（召回计数是派生数据，
    M4.2 特意放在独立 SQLite 表避免写放大），所以这里从 `RecallCounter` 补。
    """
    store = WeaviateStore(cfg)
    try:
        rows = store.list_all(namespace)
    except WeaviateStoreError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"索引层不可用: {exc}",
        ) from exc
    finally:
        store.close()

    try:
        counter = RecallCounter(db_path_from_settings(cfg))
    except Exception:  # noqa: BLE001 - 计数表不可用不该让报告整体失败
        logger.warning("召回计数表不可用，last_recalled_at 将缺失", exc_info=True)
        counter = None

    out: list[ForgetCandidate] = []
    for r in rows:
        event_id = r["event_id"]
        count = int(r.get("recall_count") or 0)
        last_at = None
        if counter is not None:
            try:
                count, raw = counter.stats(namespace, event_id)
                last_at = _parse_date(raw)
            except Exception:  # noqa: BLE001
                pass
        out.append(
            ForgetCandidate(
                event_id=event_id,
                importance=float(r.get("importance") or 0.0),
                recall_count=count,
                created_at=_parse_date(r.get("date_start")),
                last_recalled_at=last_at,
                retention=str(r.get("retention") or "normal"),
                pinned=bool(r.get("pinned")),
                unresolved=list(r.get("unresolved") or []),
                # A10 第 5 类硬信号：卡上已存 `confirmed_by_use`，直接搬过来。
                # graph_degree 不在这里填 —— 它要查 Neo4j，属于 IO，
                # 由 sweep 端点按需批量查（见 admin_sweep）。
                confirmed_by_use=int(r.get("confirmed_by_use") or 0),
                review_verdict=r.get("review_verdict"),
                summary=r.get("summary"),
            )
        )
    return out


def _parse_date(raw: Any) -> date | None:
    if not raw:
        return None
    if isinstance(raw, date) and not isinstance(raw, datetime):
        return raw
    if isinstance(raw, datetime):
        return raw.date()
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).date()
    except ValueError:
        return None


# ---------------------------------------------------------------- main


def main() -> int:
    """启动 Admin HTTP。失败只写 LOG_FILE 并退 1（与 MCP 入口同一契约）。"""
    # 格式可切（G3）：默认 text；LOG_FORMAT=json 时一行一对象
    _fmt: logging.Formatter
    if os.environ.get("LOG_FORMAT", "text").lower() == "json":
        from memory.core.log_format import JsonLogFormatter

        _fmt = JsonLogFormatter()
    else:
        _fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        filename=os.environ.get("LOG_FILE", "admin.log"),
    )
    logging.getLogger().handlers[0].setFormatter(_fmt)
    try:
        settings = load_settings()
    except Exception as exc:  # noqa: BLE001
        print(f"FATAL: 配置加载失败: {exc}")
        return 1

    if not settings.ADMIN_TOKEN:
        print("FATAL: ADMIN_TOKEN 未配置，拒绝启动管理接口")
        return 1

    app = create_app(settings, maintenance=True)

    # 用图上的已有名字预热 jieba 词典（与 MCP 入口同一逻辑）。
    # 不能每次写入后反哺 —— 那会改变 `entity_names`，进而改变 `event_id`，
    # 同一句话写两次会变成两条记忆。
    if settings.MEMORY_NAMESPACE:
        from memory.services.remember import warm_up_dictionary

        warmed = warm_up_dictionary(settings.MEMORY_NAMESPACE, settings=settings)
        logger.info("分词词典预热完成，新增 %d 个词", warmed)

        # 灌回已声明的姓氏（`这人姓种`）。jieba 未必认识生僻姓，
        # 但用户说过 —— 判据要靠这个才放过 `种小明` 这类名字。
        from memory.services.surname_decl import load_into_labeler

        surnames = load_into_labeler(settings)
        logger.info("姓氏声明加载完成，新增 %d 个", surnames)

        # 启动补跑：谁先起来谁补课（MCP 和 admin 各做一次，重复补是幂等的）
        # 结果由 `startup_recover` 自己记日志，这里不重复打。
        from memory.services.maintenance import startup_recover

        startup_recover(settings.MEMORY_NAMESPACE, settings=settings)

    logger.info("admin 启动 %s:%s", settings.ADMIN_HOST, settings.ADMIN_PORT)

    # 配置自检：这组配置写错时是**完全静默**的（降级照常 200），
    # 所以在启动时就大声说出来，而不是等有人去翻 trace。
    try:
        from memory.services.rerank import startup_check as _rerank_check

        for warn in _rerank_check(settings):
            logger.warning("配置自检: %s", warn)
    except Exception as exc:  # noqa: BLE001 - 自检失败不该阻断启动
        logger.warning("配置自检失败（已忽略）: %s", exc)
    uvicorn.run(
        app,
        host=settings.ADMIN_HOST,
        port=settings.ADMIN_PORT,
        log_level="warning",
        access_log=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
