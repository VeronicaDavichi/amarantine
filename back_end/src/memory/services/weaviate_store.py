"""B8 Weaviate 写入：embed → 落库（REST 直连）。

**为什么不用 weaviate-client v4**：它的数据读写全部走 gRPC，
而本机（Windows 宿主 → WSL2 内 docker）的 gRPC 转发不通
（`50061` DEADLINE_EXCEEDED），REST 却正常。P0 只用 REST 就够：

    建 schema   POST /v1/schema
    写入       PUT  /v1/objects/{class}/{uuid}   （upsert，天然幂等）
    读回       GET  /v1/objects/{class}/{uuid}
    条件查询   POST /v1/graphql（M3 召回再补）

三条硬约束（ADR D1 / A25 / A26 / A34）：

1. **namespace 强制注入**：写入与查询都带，业务代码不手写。
2. **混模型拒绝**：向量维度与 `EMBEDDING_DIM` 不符直接拒绝。
3. **服务挂了抛 WeaviateStoreError**：由工具层转 503 / isError。

幂等：`event_id` 是内容哈希，映射成确定性 UUID，PUT 覆盖同一条记录。
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import date, datetime
from typing import Any

import httpx

from memory.config import Settings
from memory.core.tokenize import tokenize_for_index, tokenize_for_query
from memory.models.event_card import EventCard

logger = logging.getLogger("memory.weaviate")

#: 单 collection（ADR D1：namespace 用属性隔离，不拆 collection）
COLLECTION = "MemoryEvent"


class WeaviateStoreError(RuntimeError):
    """Weaviate 不可用或写入被拒。工具层应转 503 / isError。"""


#: A23：版本化之前写入的卡没有 `vocab_version` 字段。读出时补这个占位值，
#: 语义是「早于版本化」，不是「版本未知」。与 `vocab_version.LEGACY_VERSION` 一致。
LEGACY_VOCAB_VERSION = "v0-legacy"


class MixedModelError(WeaviateStoreError):
    """向量维度与配置不一致（A26）。"""


def deterministic_uuid(namespace: str, event_id: str) -> str:
    """把内容哈希映射成确定性 UUID，让重复写入等价于 upsert。

    Weaviate 主键必须是 UUID 格式，而 `event_id` 是 `evt_` 前缀的 16 位 hex。
    **namespace 参与**，与 event_id 的防撞设计一致。
    """
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{namespace}:{event_id}"))


def _rfc3339(value: date | datetime) -> str:
    """Weaviate 的 date 属性要求 RFC3339；纯日期补成当天零点 UTC。"""
    if isinstance(value, datetime):
        return value.isoformat()
    return f"{value.isoformat()}T00:00:00Z"


#: REST schema 的属性定义（dataType 用 REST 的字符串形式）
SCHEMA_PROPERTIES: list[dict[str, Any]] = [
    {"name": "namespace", "dataType": ["text"]},
    {"name": "event_id", "dataType": ["text"]},
    {"name": "summary", "dataType": ["text"]},
    {"name": "date_start", "dataType": ["date"]},
    {"name": "date_end", "dataType": ["date"]},
    {"name": "types", "dataType": ["text[]"]},
    {"name": "entity_names", "dataType": ["text[]"]},
    {"name": "conclusion", "dataType": ["text"]},
    {"name": "unresolved", "dataType": ["text[]"]},
    {"name": "resolves", "dataType": ["text[]"]},
    {"name": "emotion", "dataType": ["text"]},
    {"name": "emotion_intensity", "dataType": ["number"]},
    {"name": "importance", "dataType": ["number"]},
    #: 「当日提及占比」加成（spec 065 选项 5）。
    #: **存它是为了幂等**：重算时先减掉上次加成再加新的，
    #: 否则每次重跑都在旧值上再叠一次。
    {"name": "mention_boost", "dataType": ["number"]},
    {"name": "importance_reason", "dataType": ["text"]},
    {"name": "retention", "dataType": ["text"]},
    {"name": "pinned", "dataType": ["boolean"]},
    {"name": "pinned_source", "dataType": ["text"]},
    {"name": "user_directive", "dataType": ["text"]},
    # spec 071 复盘：动作层原先从不落卡，导致「从卡重建图」会永久丢
    # ACTION 边（实测 1160 条 + 24 个节点）。每个元素是一个 JSON 字符串
    # （`{verb, patient, primary}`），不拆成三个数组 —— 拆开要靠下标对齐，
    # 少写一个就静默错位。
    {"name": "actions", "dataType": ["text[]"]},
    {"name": "recall_count", "dataType": ["int"]},
    {"name": "confirmed_by_use", "dataType": ["int"]},
    # A23：这条卡的标签是按哪版词表打的。历史卡没有这个字段 → 读出时补 v0-legacy
    {"name": "vocab_version", "dataType": ["text"]},
    {"name": "ingested_at", "dataType": ["date"]},
    {"name": "observed_at", "dataType": ["date"]},
    # spec 040：消息时间与事件时间分开存，来源可追溯
    {"name": "msg_time", "dataType": ["date"]},
    # spec 046：会话 id，供日常模式回溯上文
    {"name": "session_id", "dataType": ["text"]},
    {"name": "time_source", "dataType": ["text"]},
    # 护栏降级留痕（A33）
    {"name": "anomaly", "dataType": ["text"]},
    # 派生片段层软删标记（事件卡本身永不软删）
    # 检索分词字段（BM25 中文召回靠它，见 core/tokenize.py 的说明）
    # `tokenization: word` + 空格分隔的 bigram → 2 字查询也能命中
    {
        "name": "summary_tokens",
        "dataType": ["text"],
        "tokenization": "word",
    },
    {
        "name": "conclusion_tokens",
        "dataType": ["text"],
        "tokenization": "word",
    },
    # spec 051：窗口内原文的分词。**它不是向量来源**（向量仍只由 summary 生成），
    # 只供那一路独立的 BM25 使用 —— 摘要与原文两个分数分开算，不混。
    {
        "name": "raw_text_tokens",
        "dataType": ["text"],
        "tokenization": "word",
    },
    # 派生片段层软删标记（事件卡本身永不软删）
    # 用 `is_deleted` 布尔而不是靠 `deleted_at IsNull`：Weaviate 的 property 级
    # `invertedIndexConfig`（indexNullState）在 1.28 的建表请求里会被静默忽略，
    # 而 `IsNull` 过滤又强制要求它。布尔字段走普通倒排索引，没有这个坑。
    {"name": "is_deleted", "dataType": ["boolean"]},
    # 原文层溯源（ADR 4.8）：这条卡出自哪些原始消息。
    # 一直是空列表，直到 ingest 开始填 —— 召回材料要带出来，
    # 否则 `GET /raw/{quote_id}` 的验收（A5/A32）没有入口。
    {"name": "raw_quote_ids", "dataType": ["text[]"]},
    # 保留时间戳供审计展示（不参与过滤）
    {"name": "deleted_at", "dataType": ["date"]},
    # 管理面改过这张卡的时刻（ADR 4.6 的 `updated_at`）。
    # 只在 `PATCH /admin/event` 真的改了值时才写 —— 幂等要求重复置同一值
    # 时 `updated_at` 不变，所以它不能由写入链路无条件覆盖。
    {"name": "updated_at", "dataType": ["date"]},
    # 人工裁决留痕（D5 resolve）。旧对象没有这两个属性，读出来是 None，
    # 语义正好是「还没人看过」——所以加字段不需要回填。
    {"name": "review_verdict", "dataType": ["text"]},
    {"name": "reviewer", "dataType": ["text"]},
    # 别名声明的留痕。存成 JSON 字符串而不是嵌套对象：
    # Weaviate 的嵌套属性要单独定义 nested 类型，为一个留痕字段不值得。
    # 图上的 `(:Alias)` 才是别名的主存储，这里只是「哪句话说的」的证据。
    {"name": "alias_claims", "dataType": ["text"]},
]


#: 重复上报时**允许回填**的属性：内容字段。
#:
#: 判据是「这个值是不是纯粹由输入决定的」。标注规则升级了（比如这次加了
#: `alias_claims`），老对象该补上新字段；输入没变，补上不会改变事实。
#:
#: **运行时字段一个都不在里面**：
#:
#: - `recall_count` / `confirmed_by_use`：记忆被用过多少次，重放输入不能清零
#: - `is_deleted`：删了的卡重报同一条内容**不能自己复活**（复活走 `revive()`）
#: - `retention` / `pinned` / `review_verdict` / `reviewer`：
#:   遗忘策略和人工裁决的当前状态，不是输入的一部分
#: - `ingested_at`：首次入库时间，重写会抹掉真实时间
#:
#: 这条界线是 upsert 语义的核心：**重放输入可以修正事实，不能改写历史。**
_BACKFILL_FIELDS = frozenset(
    {
        "summary",
        "summary_tokens",
        "types",
        "entity_names",
        "unresolved",
        "resolves",
        "alias_claims",
        "date_start",
        "time_source",
        "date_end",
        "conclusion",
        "conclusion_tokens",
        "emotion",
        "emotion_intensity",
        "importance",
        "mention_boost",
        "importance_reason",
        "user_directive",
    }
)



def _encode_actions(actions: Any) -> list[str]:
    """`EventCard.actions` → Weaviate 的 `text[]`（每个元素一个 JSON）。

    空/None 返回空列表。
    """
    out: list[str] = []
    for a in (actions or []):
        try:
            item = {
                "verb": str(getattr(a, "verb", "") or ""),
                "subject": getattr(a, "subject", None),
                "patient": getattr(a, "patient", None),
                "primary": bool(getattr(a, "primary", False)),
            }
        except Exception:  # noqa: BLE001 - 不认识的形状直接跳过
            continue
        if item["verb"]:
            out.append(json.dumps(item, ensure_ascii=False))
    return out


def decode_actions(raw: Any) -> list[dict[str, Any]]:
    """Weaviate 的 `text[]` → `[{"verb", "patient", "primary"}]`。

    容错：单条坏 JSON 只丢那一条。
    重建图时用它还原 ACTION 层。
    """
    out: list[dict[str, Any]] = []
    for s in (raw or []):
        try:
            got = json.loads(str(s))
        except (ValueError, TypeError):
            continue
        if isinstance(got, dict) and got.get("verb"):
            out.append({
                "verb": str(got["verb"]),
                "subject": got.get("subject"),
                "patient": got.get("patient"),
                "primary": bool(got.get("primary", False)),
            })
    return out


def to_properties(
    card: EventCard,
    *,
    anomaly: str | None = None,
    vocab_version: str | None = None,
) -> dict[str, Any]:
    """EventCard → Weaviate 属性字典。

    `anomaly` 是护栏降级的留痕（A33 要求可查），不属于 EventCard 模型。
    `vocab_version` 是打标时用的词表版本（A23）—— 同理不进 EventCard：
    它是**写入环境**的属性，不是内容的一部分（不进 event_id 哈希）。
    """
    props: dict[str, Any] = {
        "namespace": card.namespace,
        "event_id": card.event_id,
        "summary": card.summary,
        "date_start": _rfc3339(card.date_start),
        "types": list(card.types),
        "entity_names": [e.name for e in card.entities],
        "unresolved": list(card.unresolved),
        # 原文溯源：这张卡由哪些原始消息生成（ingest 填，LLM 实时写入时为空）
        "raw_quote_ids": list(card.raw_quote_ids),
        "resolves": list(card.resolves),
        "importance": card.importance,
        "retention": card.retention,
        "pinned": card.pinned,
        "recall_count": card.recall_count,
        "confirmed_by_use": card.confirmed_by_use,
        "ingested_at": _rfc3339(card.ingested_at),
        # 检索分词：BM25 中文召回靠它（见 core/tokenize.py）
        "summary_tokens": tokenize_for_index(card.summary),
        # 新对象一律未删 —— 检索侧的 `is_deleted = false` 过滤依赖它存在且为 false
        "is_deleted": False,
    }
    if vocab_version is not None:
        props["vocab_version"] = vocab_version
    if card.date_end is not None:
        props["date_end"] = _rfc3339(card.date_end)
    if card.conclusion is not None:
        props["conclusion"] = card.conclusion
        props["conclusion_tokens"] = tokenize_for_index(card.conclusion)
    if card.emotion is not None:
        props["emotion"] = card.emotion
    if card.emotion_intensity is not None:
        props["emotion_intensity"] = card.emotion_intensity
    if card.importance_reason is not None:
        props["importance_reason"] = card.importance_reason
    if card.pinned_source is not None:
        props["pinned_source"] = card.pinned_source
    if card.user_directive is not None:
        props["user_directive"] = card.user_directive
    if card.observed_at is not None:
        props["observed_at"] = _rfc3339(card.observed_at)
    if card.msg_time is not None:
        props["msg_time"] = _rfc3339(card.msg_time)
    if card.session_id:
        props["session_id"] = card.session_id
    # spec 071 复盘：动作层原先从不落卡，导致「从卡重建图」会永久丢
    # ACTION 边（实测 1160 条 + 24 个节点）。
    _acts = _encode_actions(card.actions)
    if _acts:
        props["actions"] = _acts
    props["time_source"] = card.time_source
    if card.review_verdict is not None:
        props["review_verdict"] = card.review_verdict
    if card.reviewer is not None:
        props["reviewer"] = card.reviewer
    # 别名声明留痕。JSON 字符串，读回时解析。
    # **描述性声明也存**：`糖包就是那个AI里最弱智的` 不建图边，
    # 但这句话本身要留着 —— LLM 层（P2）靠它去解析出真正的等价对象。
    if card.alias_claims:
        import json

        props["alias_claims"] = json.dumps(
            [
                {
                    "alias": c.alias,
                    "canonical": c.canonical,
                    "label": c.label,
                    "source": c.source,
                }
                for c in card.alias_claims
            ],
            ensure_ascii=False,
        )
    if anomaly is not None:
        props["anomaly"] = anomaly
    return props


class WeaviateStore:
    """Weaviate REST 的最小封装：建 schema + upsert + 读回。"""

    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self._settings = settings
        self._base = settings.WEAVIATE_URL.rstrip("/")
        self._owns_client = client is None
        self._http = client or httpx.Client(timeout=20.0)
        self._ready = False

    # ---------- 连接与 schema ----------

    def ping(self) -> None:
        """探活；失败抛 WeaviateStoreError。"""
        try:
            resp = self._http.get(f"{self._base}/v1/.well-known/ready")
        except httpx.HTTPError as exc:
            raise WeaviateStoreError(f"连接 Weaviate 失败: {exc}") from exc
        if resp.status_code != 200:
            raise WeaviateStoreError(f"Weaviate 未就绪: HTTP {resp.status_code}")

    def ensure_collection(self) -> None:
        """collection 不存在则创建；已存在则补齐缺失属性。

        **为什么不是「已存在就返回」**：往 `SCHEMA_PROPERTIES` 加字段后，
        老 collection 不会自动获得新属性，查询会因为「字段不存在」而报错。
        重建 collection 能解决但会丢数据。

        Weaviate 支持往已有 class 追加属性，所以这里做增量补齐：
        对比远端 schema 与本地的差集，逐个 `POST /v1/schema/{class}/properties`。
        旧对象读新字段得到 `None`，语义正好是「还没裁决过」。
        """
        if self._ready:
            return
        self.ping()
        try:
            resp = self._http.get(f"{self._base}/v1/schema")
            resp.raise_for_status()
            classes = {c.get("class") for c in resp.json().get("classes", [])}
        except httpx.HTTPError as exc:
            raise WeaviateStoreError(f"读取 schema 失败: {exc}") from exc

        if COLLECTION not in classes:
            body = {
                "class": COLLECTION,
                "vectorizer": "none",
                "properties": SCHEMA_PROPERTIES,
            }
            try:
                created = self._http.post(f"{self._base}/v1/schema", json=body)
            except httpx.HTTPError as exc:
                raise WeaviateStoreError(f"创建 collection 失败: {exc}") from exc
            if created.status_code not in (200, 201):
                raise WeaviateStoreError(
                    f"创建 collection 失败: HTTP {created.status_code} {created.text[:200]}"
                )
        else:
            self._add_missing_properties(classes=classes)
        self._ready = True

    def _add_missing_properties(self, *, classes: set[str]) -> None:
        """给已存在的 collection 补上 `SCHEMA_PROPERTIES` 里新增的属性。"""
        try:
            detail = self._http.get(f"{self._base}/v1/schema/{COLLECTION}")
            detail.raise_for_status()
            existing = {
                p.get("name") for p in detail.json().get("properties", []) or []
            }
        except httpx.HTTPError as exc:
            raise WeaviateStoreError(f"读取 {COLLECTION} 属性失败: {exc}") from exc

        for prop in SCHEMA_PROPERTIES:
            name = prop["name"]
            if name in existing:
                continue
            try:
                added = self._http.post(
                    f"{self._base}/v1/schema/{COLLECTION}/properties", json=prop
                )
            except httpx.HTTPError as exc:
                raise WeaviateStoreError(f"追加属性 {name} 失败: {exc}") from exc
            if added.status_code not in (200, 201):
                raise WeaviateStoreError(
                    f"追加属性 {name} 失败: HTTP {added.status_code} {added.text[:200]}"
                )
            logger.info("Weaviate 属性已补齐: %s.%s", COLLECTION, name)

    # ---------- 写入 ----------

    def insert_event(
        self,
        card: EventCard,
        vector: list[float],
        *,
        anomaly: str | None = None,
        vocab_version: str | None = None,
    ) -> str:
        """upsert 一条事件卡，返回 Weaviate 对象 UUID。

        已存在时**只回填内容字段**，绝不覆盖运行时状态 —— 详见
        `_backfill_content_fields` 的说明。

        Raises:
            MixedModelError: 向量维度不符（A26）。
            WeaviateStoreError: 其他写入失败。
        """
        expected = self._settings.EMBEDDING_DIM
        if len(vector) != expected:
            raise MixedModelError(
                f"向量维度 {len(vector)} 与 EMBEDDING_DIM={expected} 不一致，"
                "拒绝写入（混模型会让检索结果失去可比性）"
            )

        self.ensure_collection()
        uid = deterministic_uuid(card.namespace, card.event_id)
        props = to_properties(card, anomaly=anomaly, vocab_version=vocab_version)
        body = {
            "class": COLLECTION,
            "id": uid,
            "properties": props,
            "vector": vector,
        }
        # POST /v1/objects 是「创建」；PUT /v1/objects/{class}/{id} 是「更新」，
        # 对象不存在时会 500，所以这里必须用 POST。
        try:
            resp = self._http.post(f"{self._base}/v1/objects", json=body)
        except httpx.HTTPError as exc:
            raise WeaviateStoreError(f"写入事件卡失败: {exc}") from exc

        if resp.status_code in (200, 201):
            return uid
        # 已存在：幂等成功，但要把**新增的内容字段**回填回去。
        #
        # 早先这里的注释是「并发写入时同 id 已存在，视为成功」就完事了，
        # 那是个真 bug：`event_id` 是内容哈希，同一条事件重写永远拿同一个 id，
        # 于是这条分支成了常态。给 schema 加新字段（alias_claims 等）之后，
        # 老对象永远补不上 —— 实测重跑验证脚本，新字段读出来是空的。
        if resp.status_code == 422 and "already exists" in resp.text:
            self._backfill_content_fields(uid, props)
            return uid
        raise WeaviateStoreError(
            f"写入事件卡失败: HTTP {resp.status_code} {resp.text[:300]}"
        )

    # ---------- 读回 ----------

    def update_summary(
        self, namespace: str, event_id: str, summary: str
    ) -> bool:
        """**显式**改写一张卡的摘要（spec 067）。

        ## 与 `backfill_event` 的分工

        - `backfill_event`：补**缺失**字段，**不覆盖**已有值。
          理由：重复上报不该悄悄改写历史（那是事实层）。
        - `update_summary`（本方法）：**显式**改内容。
          用于「后文补充了信息、或发现了更准的描述」。

        两者不能合并 —— 一个防意外，一个表意图。

        ## 同步 `summary_tokens`

        摘要是 BM25 的索引字段。只改 `summary` 不改 tokens 的话，
        新措辞搜不到、旧措辞还能搜到 —— 那比不改更糟。

        ## 不碰向量

        spec 052 之后向量由**原文窗口**生成，与摘要无关。所以改摘要
        不需要重算向量，也不必重新 embedding（省钱、避免漂移）。

        Args:
            namespace: 域（参与 uid 计算）。
            event_id: 卡 id。
            summary: 新摘要。

        Returns:
            True = 真的改了；False = 对象不存在或 PATCH 失败。

        Raises:
            ValueError: 摘要为空。
        """
        from memory.core.tokenize import tokenize_for_index

        text = (summary or "").strip()
        if not text:
            raise ValueError("摘要不能为空")
        uid = deterministic_uuid(namespace, event_id)
        patch = {
            "summary": text,
            "summary_tokens": tokenize_for_index(text),
        }
        try:
            resp = self._http.patch(
                f"{self._base}/v1/objects/{COLLECTION}/{uid}",
                json={"properties": patch},
            )
        except httpx.HTTPError as exc:
            logger.warning("改摘要失败 uid=%s: %s", uid, exc)
            return False
        if resp.status_code not in (200, 204):
            logger.warning(
                "改摘要返回 %s uid=%s: %s",
                resp.status_code, uid, resp.text[:200],
            )
            return False
        logger.info("摘要已更新 | %s | %s", event_id, text[:40])
        return True

    def backfill_event(self, card: EventCard, *, anomaly: str | None = None) -> int:
        """把**缺失的内容字段**补到已存在的对象上，返回补了几个。

        为什么需要这个公开入口：`remember` 的幂等检查在 `insert_event`
        **之前**就短路了（同 event_id 直接返回），所以 `insert_event` 里的
        422 分支在正常流程中根本走不到。schema 升级后要给老对象补字段，
        只能由调用方在短路处显式调一次。

        只补内容字段，运行时状态（`recall_count` / `is_deleted` …）不碰 ——
        详见 `_BACKFILL_FIELDS` 的说明。
        """
        self.ensure_collection()
        uid = deterministic_uuid(card.namespace, card.event_id)
        return self._backfill_content_fields(
            uid, to_properties(card, anomaly=anomaly)
        )

    def append_alias_claims(
        self,
        namespace: str,
        event_id: str,
        new_claims: list[dict[str, Any]],
    ) -> int:
        """把新推断出的别名 claim **追加**到已有卡的 `alias_claims` 上。

        和 `backfill_event` 的区别：那个只补「空字段」，这个是往已有数组里
        追加元素 —— LLM 推断出第二条别名时，不能把第一条顶掉。

        去重键是 `(alias, canonical, label)`：同一条推断重复跑不会写两遍。

        返回实际**新增**了几条（已存在的不算）。
        """
        uid = deterministic_uuid(namespace, event_id)
        try:
            resp = self._http.get(f"{self._base}/v1/objects/{COLLECTION}/{uid}")
        except httpx.HTTPError as exc:
            raise WeaviateStoreError(f"读取事件卡失败: {exc}") from exc
        if resp.status_code == 404:
            raise WeaviateStoreError(f"事件卡不存在: {event_id}")
        if resp.status_code != 200:
            raise WeaviateStoreError(
                f"读取事件卡失败: HTTP {resp.status_code} {resp.text[:200]}"
            )

        props = resp.json().get("properties") or {}
        raw = props.get("alias_claims")
        existing: list[dict[str, Any]] = []
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    existing = [c for c in parsed if isinstance(c, dict)]
            except ValueError:
                logger.warning("旧 alias_claims 不是合法 JSON，将覆盖 | %s", event_id)

        seen = {
            (c.get("alias"), c.get("canonical"), c.get("label")) for c in existing
        }
        added: list[dict[str, Any]] = []
        for claim in new_claims:
            key = (claim.get("alias"), claim.get("canonical"), claim.get("label"))
            if key in seen:
                continue
            seen.add(key)
            added.append(claim)

        if not added:
            return 0

        merged = existing + added
        try:
            patched = self._http.patch(
                f"{self._base}/v1/objects/{COLLECTION}/{uid}",
                json={
                    "properties": {
                        "alias_claims": json.dumps(merged, ensure_ascii=False)
                    }
                },
            )
        except httpx.HTTPError as exc:
            raise WeaviateStoreError(f"追加别名 claim 失败: {exc}") from exc
        if patched.status_code not in (200, 204):
            raise WeaviateStoreError(
                f"追加别名 claim 失败: HTTP {patched.status_code} {patched.text[:200]}"
            )
        logger.info("追加别名 claim %d 条 | event_id=%s", len(added), event_id)
        return len(added)

    def update_vector(
        self, namespace: str, event_id: str, vector: list[float]
    ) -> bool:
        """**只**替换向量，不碰任何属性（A14 派生层重建用）。

        为什么用 PATCH 而不是 PUT：PUT 是整对象替换，漏传 properties 会把
        卡的内容清空。PATCH 只改指定字段。

        返回是否成功。失败抛 `WeaviateStoreError` —— 重建脚本需要知道
        哪条没成功，不能静默跳过。
        """
        expected = self._settings.EMBEDDING_DIM
        if len(vector) != expected:
            raise MixedModelError(
                f"向量维度 {len(vector)} 与 EMBEDDING_DIM={expected} 不一致，"
                "拒绝写入（混模型会让检索结果失去可比性）"
            )
        self.ensure_collection()
        uid = deterministic_uuid(namespace, event_id)
        try:
            resp = self._http.patch(
                f"{self._base}/v1/objects/{COLLECTION}/{uid}",
                json={"class": COLLECTION, "id": uid, "vector": vector},
            )
        except httpx.HTTPError as exc:
            raise WeaviateStoreError(f"更新向量失败（{event_id}）: {exc}") from exc
        if resp.status_code not in (200, 204):
            raise WeaviateStoreError(
                f"更新向量失败（{event_id}）: {resp.status_code} {resp.text[:200]}"
            )
        return True

    def _backfill_content_fields(self, uid: str, props: dict[str, Any]) -> int:
        """把已有对象**缺失的**内容字段补上，返回补了几个。

        只补两类：
        1. 老对象根本没有这个属性（schema 后来才加的字段）
        2. 老对象的值是 `None`（旧版本写的时候还是空）

        **已有值不覆盖**：同一条事件的 `summary` 理论上不会变，
        但万一变了，覆盖会让「用户说过的原话」被悄悄改写 —— 那是事实层，
        不能由一次重复上报推翻。

        失败只告警不抛：回填是增强，主流程（幂等成功）已经达成了。
        """
        try:
            resp = self._http.get(f"{self._base}/v1/objects/{COLLECTION}/{uid}")
        except httpx.HTTPError:
            logger.warning("回填前读取对象失败，跳过 uid=%s", uid, exc_info=True)
            return 0
        if resp.status_code != 200:
            return 0

        existing = resp.json().get("properties") or {}
        patch = {
            name: value
            for name, value in props.items()
            if name in _BACKFILL_FIELDS
            and value is not None
            and existing.get(name) is None
        }
        if not patch:
            return 0

        try:
            patched = self._http.patch(
                f"{self._base}/v1/objects/{COLLECTION}/{uid}",
                json={"properties": patch},
            )
        except httpx.HTTPError:
            logger.warning("回填属性失败 uid=%s", uid, exc_info=True)
            return 0

        if patched.status_code not in (200, 204):
            logger.warning(
                "回填属性失败 uid=%s HTTP %s %s",
                uid,
                patched.status_code,
                patched.text[:200],
            )
            return 0

        logger.info("回填属性 uid=%s 字段=%s", uid, sorted(patch))
        return len(patch)

    def get_by_event_id(self, namespace: str, event_id: str) -> dict[str, Any] | None:
        """按 event_id 取回属性（幂等断言与图对账用）。"""
        self.ensure_collection()
        uid = deterministic_uuid(namespace, event_id)
        url = f"{self._base}/v1/objects/{COLLECTION}/{uid}"
        try:
            resp = self._http.get(url)
        except httpx.HTTPError as exc:
            raise WeaviateStoreError(f"查询事件卡失败: {exc}") from exc

        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise WeaviateStoreError(
                f"查询事件卡失败: HTTP {resp.status_code} {resp.text[:200]}"
            )
        payload = resp.json()
        props = dict(payload.get("properties") or {})
        props["id"] = payload.get("id")
        # namespace 必须一致，否则说明 uuid5 映射被污染
        if props.get("namespace") != namespace:
            raise WeaviateStoreError(
                f"namespace 不一致：期望 {namespace}，实际 {props.get('namespace')}"
            )
        return props

    # ---------- 全量列举（M5 管理接口用） ----------

    def entity_names_of(
        self, namespace: str, event_ids: list[str]
    ) -> list[str]:
        """批量取一批卡涉及的实体名（去重，spec 070 并集扩展的锚点）。

        ## 为什么要批量

        并集扩展要从「已命中的 top-K 卡」里拿实体做锚点。
        逐卡查是 K 次 IO；一次 `ContainsAny` 拿全。

        Args:
            event_ids: 卡 id 列表（空则返回空）。

        Returns:
            去重后的实体名列表。**失败返回空列表** —— 扩展是增强项。
        """
        ids = [str(e) for e in (event_ids or []) if str(e or "").strip()]
        if not ids:
            return []
        quoted = ", ".join(json.dumps(i, ensure_ascii=False) for i in ids)
        where = (
            "{operator: And, operands: ["
            '{path: ["namespace"], operator: Equal, valueText: '
            + json.dumps(namespace, ensure_ascii=False) + "},"
            '{path: ["event_id"], operator: ContainsAny, valueText: ['
            + quoted + "]}"
            "]}"
        )
        query = ("query { Get { " + COLLECTION
                 + f"(limit: {min(len(ids) * 4, 1000)}, where: {where}) "
                 "{ event_id entity_names } } }")
        try:
            data = self._graphql(query)
        except WeaviateStoreError as exc:
            logger.warning("批量取实体名失败（并集跳过）: %s", exc)
            return []
        rows = (data.get("Get") or {}).get(COLLECTION) or []
        out: list[str] = []
        seen: set[str] = set()
        for r in rows:
            for n in r.get("entity_names") or []:
                name = str(n or "").strip()
                if name and name not in seen:
                    seen.add(name)
                    out.append(name)
        return out

    def event_ids_with_entities(
        self, namespace: str, names: Any, *, limit: int = 5000
    ) -> set[str]:
        """哪些卡涉及这些实体名（spec 062 屏蔽过滤用）。

        ## 为什么在数据库层过滤

        Weaviate 的 `entity_names` 是 `text[]`，支持 `ContainsAny`：
        一次查询就能拿到全部涉及的卡，而不是把候选回传后再逐个查
        （那是 N 次 IO）。**实测含单个名字的卡可达 125 张**。

        ## 两个踩过的坑（都在这段代码里修掉了）

        1. **`_graphql()` 返回的已经是 `data` 部分** —— 再写
           `body.get("data")` 会永远拿到 None，返回 0 条且**不报错**。
           静默失效比报错更难发现（实测时它让「屏蔽验证」看起来像通过了，
           因为「含目标名字的卡」本身就是空集）。
        2. **必须带 `is_deleted: false`** —— 与 `_where_graphql()` 的
           既有过滤一致，否则会把软删的卡也算进来。

        Args:
            namespace: 域。
            names: 实体名列表（空则返回空集，不发请求）。
            limit: 上限（兜底）。

        Returns:
            卡 id 集合。**失败返回空集** —— 屏蔽是增强，不能拖垮召回。
        """
        picked = [str(n).strip() for n in (names or ()) if str(n or "").strip()]
        if not picked:
            return set()
        # 名字要过 json.dumps：里面有引号/反斜杠时手拼会破语法
        quoted = ", ".join(json.dumps(n, ensure_ascii=False) for n in picked)
        where = (
            "{operator: And, operands: ["
            '{path: ["namespace"], operator: Equal, valueText: '
            + json.dumps(namespace, ensure_ascii=False) + "},"
            '{path: ["is_deleted"], operator: Equal, valueBoolean: false},'
            '{path: ["entity_names"], operator: ContainsAny, valueText: ['
            + quoted + "]}"
            "]}"
        )
        query = (
            "query { Get { "
            f"{COLLECTION}(limit: {int(limit)}, where: {where}) "
            "{ event_id } } }"
        )
        try:
            data = self._graphql(query)
        except WeaviateStoreError as exc:
            logger.warning("按实体名查卡失败（屏蔽不生效）: %s", exc)
            return set()
        # **`_graphql` 返回的已经是 data**，不要再 .get("data")
        rows = (data.get("Get") or {}).get(COLLECTION) or []
        return {str(r["event_id"]) for r in rows if r.get("event_id")}

    def list_all(
        self, namespace: str, *, limit: int = 1000, offset: int = 0
    ) -> list[dict[str, Any]]:
        """列出某 namespace 下未删除的卡（支持分页）。

        ## 为什么要 offset

        spec 074 实测：默认 `limit=1000` 而 v2 有 **3964 张卡** ——
        `bootstrap_dictionary` 只读到前 1000 张，拿到 **209** 个名字
        （实际 2479 个 Person）。于是 `便携式🦆🍗`（47 件事）不在词典里，
        `extract_entities('便携式在忙什么')` 返回空 → 查不到东西。

        调用方要全量时按 `limit` 循环 `offset` 翻页。
        """
        self.ensure_collection()
        query = (
            "query {"
            " Get { MemoryEvent("
            f"limit: {int(limit)}, offset: {int(offset)}, where: "
            + self._where_graphql(namespace)
            + f") {{{self._ADMIN_FIELDS} _additional {{ id }} }} }} }}"
        )
        data = self._graphql(query)
        return [self._to_hit(obj, score=0.0) for obj in self._extract_hits(data)]

    # ---------- 软删与复活（D7 / A32） ----------

    def revive(self, event_id: str, namespace: str) -> None:
        """把一条软删过的卡恢复成可见（`is_deleted=False`）。

        **为什么需要它**：用户说「忘掉 X」之后又把 X 原样说了一遍，
        说明 X 又有用了。如果幂等检查只看到「卡已存在」就静默返回，
        这条记忆会永远停留在已忘状态 —— 用户说什么都没用，除非换措辞
        让 `event_id` 变掉。那是明显的 bug，不是保守。

        **不删 `deleted_at`**：留作审计（这条卡曾被忘过、又被重新提起）。
        检索侧只看 `is_deleted`，所以留着不影响正确性。
        """
        self.ensure_collection()
        uid = deterministic_uuid(namespace, event_id)
        url = f"{self._base}/v1/objects/{COLLECTION}/{uid}"
        try:
            resp = self._http.patch(
                url,
                json={"class": COLLECTION, "properties": {"is_deleted": False}},
            )
        except httpx.HTTPError as exc:
            raise WeaviateStoreError(f"复活事件卡失败: {exc}") from exc
        if resp.status_code not in (200, 204):
            raise WeaviateStoreError(
                f"复活事件卡失败: HTTP {resp.status_code} {resp.text[:200]}"
            )

    def mark_forgotten(
        self, event_id: str, namespace: str, *, deleted_at: str
    ) -> None:
        """给对象打 `deleted_at`，**不删除对象**（N4：事件卡永不物理删）。

        写完之后检索侧靠 `deleted_at IsNull` 把它过滤掉，
        但审计通道（按 id 直取）仍能读到。
        """
        self.ensure_collection()
        uid = deterministic_uuid(namespace, event_id)
        url = f"{self._base}/v1/objects/{COLLECTION}/{uid}"
        try:
            resp = self._http.patch(
                url,
                json={
                    "class": COLLECTION,
                    "properties": {"is_deleted": True, "deleted_at": deleted_at},
                },
            )
        except httpx.HTTPError as exc:
            raise WeaviateStoreError(f"标记软删失败: {exc}") from exc
        if resp.status_code not in (200, 204):
            raise WeaviateStoreError(
                f"标记软删失败: HTTP {resp.status_code} {resp.text[:200]}"
            )

    def set_confirmed_by_use(
        self, event_id: str, namespace: str, *, count: int
    ) -> None:
        """把 `confirmed_by_use` 设成**绝对值**（不是自增）。

        为什么用绝对值：Weaviate 没有原子自增，读-改-写在并发下会丢更新。
        真值在 SQLite 的 `recall_feedback` 表里（幂等键保证不重复计数），
        这里只是把真值镜像过去。下次 feedback 会用新的绝对值覆盖，
        所以偶发的丢失能自愈 —— 换成 `+1` 就永远丢掉了。
        """
        self.ensure_collection()
        uid = deterministic_uuid(namespace, event_id)
        url = f"{self._base}/v1/objects/{COLLECTION}/{uid}"
        try:
            resp = self._http.patch(
                url,
                json={
                    "class": COLLECTION,
                    "properties": {"confirmed_by_use": max(0, int(count))},
                },
            )
        except httpx.HTTPError as exc:
            raise WeaviateStoreError(f"写 confirmed_by_use 失败: {exc}") from exc
        if resp.status_code not in (200, 204):
            raise WeaviateStoreError(
                f"写 confirmed_by_use 失败: HTTP {resp.status_code} {resp.text[:200]}"
            )

    # ---------- 人工裁决（D5 resolve） ----------

    def set_raw_text_tokens(
        self, event_id: str, namespace: str, *, tokens: str
    ) -> None:
        """写原文分词（spec 051）。空串表示「这张卡没有可用原文」。

        **只改这一个字段**：向量、摘要、其余属性全部不动，
        因为原文不进向量也不进摘要 BM25 —— 它是独立一路的信号。
        """
        self.ensure_collection()
        uid = deterministic_uuid(namespace, event_id)
        url = f"{self._base}/v1/objects/{COLLECTION}/{uid}"
        try:
            resp = self._http.patch(
                url,
                json={
                    "class": COLLECTION,
                    "properties": {"raw_text_tokens": tokens or ""},
                },
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise WeaviateStoreError(f"写 raw_text_tokens 失败: {exc}") from exc

    def count_raw_text_indexed(self, namespace: str) -> tuple[int, int]:
        """`(已有原文分词的卡数, 该域总卡数)` —— 给 `/health` 用。

        为什么返回两个数：只报「已索引 4383」看不出漏没漏，
        必须能看到分母。空串不算已索引（那正是「没有可用原文」的标记）。
        """
        self.ensure_collection()
        total = 0
        indexed = 0
        offset = 0
        while True:
            gql = (
                "{ Get { " + COLLECTION + "("
                'where: {path:["namespace"], operator: Equal, valueText:"'
                + namespace + '"}, limit: 500, offset: ' + str(offset) + ") "
                "{ raw_text_tokens } } }"
            )
            try:
                data = self._http.post(
                    f"{self._base}/v1/graphql", json={"query": gql}
                ).json()
            except httpx.HTTPError as exc:
                raise WeaviateStoreError(f"统计原文索引失败: {exc}") from exc
            rows = (((data.get("data") or {}).get("Get") or {})
                    .get(COLLECTION) or [])
            if not rows:
                break
            total += len(rows)
            indexed += sum(1 for r in rows if (r.get("raw_text_tokens") or "").strip())
            if len(rows) < 500:
                break
            offset += 500
        return indexed, total

    def set_review_verdict(
        self,
        event_id: str,
        namespace: str,
        *,
        verdict: str,
        reviewer: str | None = None,
        pinned: bool | None = None,
    ) -> None:
        """写人工裁决结果，可选同步 `pinned`。

        `keep` 需要同时置 `pinned=true` / `pinned_source=manual`：
        ADR 规定 keep 等价于人工钉住。反过来 `delete` **不动 pinned** ——
        人判「可删」不该悄悄解掉一条被钉的记录，那会让审计对不上。

        Raises:
            WeaviateStoreError: 写入失败（调用方映射成 503）。
        """
        if verdict not in ("keep", "delete"):
            raise ValueError(f"verdict 必须是 keep/delete：{verdict}")

        self.ensure_collection()
        uid = deterministic_uuid(namespace, event_id)
        props: dict[str, Any] = {"review_verdict": verdict}
        if reviewer is not None:
            props["reviewer"] = reviewer
        if pinned is not None:
            props["pinned"] = pinned
            if pinned:
                props["pinned_source"] = "manual"

        url = f"{self._base}/v1/objects/{COLLECTION}/{uid}"
        try:
            resp = self._http.patch(
                url, json={"class": COLLECTION, "properties": props}
            )
        except httpx.HTTPError as exc:
            raise WeaviateStoreError(f"写 review_verdict 失败: {exc}") from exc
        if resp.status_code not in (200, 204):
            raise WeaviateStoreError(
                f"写 review_verdict 失败: HTTP {resp.status_code} {resp.text[:200]}"
            )

    # ---------- 检索（M3 召回用） ----------

    def _graphql(
        self,
        query: str,
        variables: dict[str, Any] | None = None,
        *,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """执行 GraphQL；失败转 WeaviateStoreError（调用方据此降级）。

        `where` 这类结构化过滤**必须走变量**：GraphQL 不认 JSON 对象字面量，
        内联会直接语法错误。

        `timeout_s` 按请求覆盖 client 的超时。`None` = **不覆盖**（沿用 client 默认）。
        **不要**把 client 全局超时改成通道超时：同一个 client 还被
        `list_all`（可能几千条）和写入路径共用。

        注意 httpx 的坑：`post(..., timeout=None)` **不是**「沿用 client」，
        而是「禁用超时」—— 比不传更糟。所以 None 时必须**不传这个 kwarg**。
        """
        kwargs: dict[str, Any] = {
            "json": {"query": query, "variables": variables or {}},
        }
        if timeout_s is not None:
            kwargs["timeout"] = timeout_s
        try:
            resp = self._http.post(f"{self._base}/v1/graphql", **kwargs)
        except httpx.HTTPError as exc:
            raise WeaviateStoreError(f"GraphQL 请求失败: {exc}") from exc
        if resp.status_code != 200:
            raise WeaviateStoreError(
                f"GraphQL 返回 {resp.status_code}: {resp.text[:300]}"
            )
        body = resp.json()
        if body.get("errors"):
            raise WeaviateStoreError(f"GraphQL 报错: {body['errors'][:1]}")
        return body.get("data") or {}

    @staticmethod
    def _where_graphql(namespace: str, *, date_from: str | None = None) -> str:
        """构造 where **GraphQL 对象字面量**。

        两个坑：
        1. Weaviate 不接受 `$where: WhereFilter` 变量声明（Unknown type）
        2. 也不接受 JSON 字面量（键带引号会语法错）
        所以只能拼 GraphQL 的对象语法（键不带引号、逗号分隔）。
        """
        operands = [
            '{path: ["namespace"], operator: Equal, valueText: '
            + json.dumps(namespace, ensure_ascii=False)
            + "}",
            # 软删的卡永不进检索结果（A32）；审计通道按 id 直取，不受影响
            '{path: ["is_deleted"], operator: Equal, valueBoolean: false}',
        ]
        if date_from:
            operands.append(
                '{path: ["date_start"], operator: GreaterThanEqual, valueDate: '
                + json.dumps(date_from, ensure_ascii=False)
                + "}"
            )
        if len(operands) == 2:
            return "{operator: And, operands: [" + ", ".join(operands) + "]}"
        return "{operator: And, operands: [" + ", ".join(operands) + "]}"

    # ---------- 事件管理（ADR 4.6 / 4.4） ----------

    def update_fields(
        self, event_id: str, namespace: str, *, properties: dict[str, Any]
    ) -> bool:
        """按白名单改事件卡属性。返回 False 表示目标不存在（404）。

        **校验放在发请求之前**：非法字段要立刻 400，不能发出去一半再报错 ——
        那会在索引里留下半截状态。

        白名单只有 `pinned` / `pinned_source` / `retention`。
        `summary` / `types` / `date_*` 故意不含：它们参与 `event_id` 的内容哈希，
        直接改会让卡与图/向量的派生关系对不上，必须走标签复核或重建。
        """
        if not properties:
            raise ValueError("properties 不能为空")
        bad = sorted(set(properties) - self._MUTABLE_PROPERTIES)
        if bad:
            raise ValueError(
                f"这些字段不允许直接改：{bad}；可改：{sorted(self._MUTABLE_PROPERTIES)}"
            )

        self.ensure_collection()
        uid = deterministic_uuid(namespace, event_id)
        url = f"{self._base}/v1/objects/{COLLECTION}/{uid}"
        try:
            resp = self._http.patch(
                url, json={"class": COLLECTION, "properties": properties}
            )
        except httpx.HTTPError as exc:
            raise WeaviateStoreError(f"更新事件卡失败: {exc}") from exc
        if resp.status_code == 404:
            return False
        if resp.status_code not in (200, 204):
            raise WeaviateStoreError(
                f"更新事件卡失败: HTTP {resp.status_code} {resp.text[:200]}"
            )
        return True

    def count_older_than(
        self, namespace: str, *, cutoff: str, limit: int = 5000
    ) -> tuple[int, int]:
        """统计 `observed_at < cutoff` 的卡数，返回 `(candidates, scanned)`。

        **这不是精确全量**：只扫描 `list_all` 能拉到的最近 `limit` 条。
        所以把 `scanned` 一起返回 —— 调用方能看到这个数字建立在多少条之上，
        而不是把一个可能不全的计数当全量报出去。

        Weaviate 的 `Aggregate` 在本机版本上没验证过，宁可用已知可用的
        `Get` 拉回来数。P0 的 `archive` 只出候选、`mode=logical`，
        这个精度够用；真到上万条再换 aggregate 或游标。

        时间比较直接比字符串：`observed_at` 统一是 ISO-8601 UTC，
        同格式下字典序即时间序。
        """
        rows = self.list_all(namespace, limit=limit)
        older = 0
        for row in rows:
            ts = row.get("observed_at")
            if ts and str(ts) < cutoff:
                older += 1
        return older, len(rows)

    @staticmethod
    def _to_hit(obj: dict[str, Any], *, score: float) -> dict[str, Any]:
        """GraphQL 对象 → 扁平 dict。

        **保留全部属性**，只剔除 `_additional`。以前这里是白名单，
        结果 `retention` / `recall_count` / `confirmed_by_use` / `review_verdict`
        被静默丢弃 —— 调用方 `.get()` 拿到的永远是默认值，看起来一切正常，
        实际是「遗忘策略把每张卡都当成 retention=normal、召回 0 次」。
        """
        props = dict(obj)
        extra = props.pop("_additional", {}) or {}
        # 管理员列表/删除需要对象 id；Weaviate 里它在 `_additional.id`
        if extra.get("id"):
            props.setdefault("id", extra["id"])
        props.setdefault("unresolved", [])
        props.setdefault("entity_names", [])
        props["unresolved"] = props.get("unresolved") or []
        props["entity_names"] = props.get("entity_names") or []
        # A23：版本化之前写入的卡没有这个字段。补占位值而不是留空 ——
        # 留空会让调用方以为「词表版本未知」，而其实语义是「早于版本化」。
        if not props.get("vocab_version"):
            props["vocab_version"] = LEGACY_VOCAB_VERSION
        props["score"] = score
        props["distance"] = extra.get("distance")
        return props

    #: 管理面允许直接改的属性。`summary` / `types` / `date_*` 不在其中 ——
    #: 它们参与 `event_id` 的内容哈希，改了会让卡与图/向量对不上。
    _MUTABLE_PROPERTIES: frozenset[str] = frozenset(
        {"pinned", "pinned_source", "retention", "updated_at"}
    )

    #: 管理接口要的字段集（不能用 `_FIELDS` 拼接：它结尾是 `_additional`，
    #: GraphQL 里继续追加字段会直接语法错误）
    _ADMIN_FIELDS = """
      event_id
      namespace
      summary
      date_start
      date_end
      types
      importance
      pinned
      pinned_source
      unresolved
      entity_names
      raw_quote_ids
      retention
      recall_count
      confirmed_by_use
      review_verdict
      vocab_version
      reviewer
      observed_at
      resolves
      session_id"""

    #: 两路都要请求：`distance` 给向量通道，`score` 给 BM25 通道。
    #: 缺失的那个 Weaviate 会返回 null，不影响。
    #: **踩过的坑**：只请求 `distance` 时 BM25 的分恒为 0，下游 `score > 0`
    #: 的过滤会把整个关键词通道静默清空 —— 表现是「查词命中但排序不对」。
    _FIELDS = """
      event_id
      namespace
      summary
      date_start
      importance
      pinned
      unresolved
      entity_names
      raw_quote_ids
      _additional { distance score }"""

    @staticmethod
    def _extract_hits(data: dict[str, Any]) -> list[dict[str, Any]]:
        return ((data.get("Get") or {}).get(COLLECTION)) or []

    def search_near_vector(
        self,
        vector: list[float],
        namespace: str,
        *,
        limit: int = 50,
        date_from: str | None = None,
        timeout_s: float | None = None,
    ) -> list[dict[str, Any]]:
        """向量召回。distance 转成 (0,1] 的相似度，越大越相关。

        `timeout_s`：ADR 的 `VECTOR_TIMEOUT_MS` 从这里进去。`None` 表示用 client 默认。
        """
        if len(vector) != self._settings.EMBEDDING_DIM:
            raise MixedModelError(
                f"查询向量维度 {len(vector)} 与 EMBEDDING_DIM={self._settings.EMBEDDING_DIM} 不一致"
            )
        self.ensure_collection()
        # limit 必须内联：走变量会被 Weaviate 解析成 int64 并报类型转换错
        query = (
            "query ($vector: [Float!]!) {"
            " Get { MemoryEvent("
            f"nearVector: {{vector: $vector}}, limit: {int(limit)}, where: "
            + self._where_graphql(namespace, date_from=date_from)
            + f") {{{self._FIELDS}}} }} }}"
        )
        data = self._graphql(query, {"vector": vector}, timeout_s=timeout_s)
        out = []
        for obj in self._extract_hits(data):
            distance = (obj.get("_additional") or {}).get("distance") or 0.0
            # `distance` 对 cosine 度量是 `1 - cosine`，所以余弦就是 `1 - distance`。
            # **不要用 `1/(1+d)`** —— 那会把 0.68/0.42 压成 0.757/0.632，
            # 区分度掉一半，无关查询的候选就再也过滤不掉了。
            out.append(self._to_hit(obj, score=max(0.0, 1.0 - float(distance))))
        return out

    #: BM25 检索的字段。**必须用分词字段**，不能用 `summary` 原文：
    #: `summary` 的 word tokenizer 把整句中文当单个 token，2 字查询永远 0 命中。
    _BM25_PROPERTIES = ("summary_tokens", "conclusion_tokens")

    def search_bm25_raw(
        self,
        text: str,
        namespace: str,
        *,
        limit: int = 50,
        date_from: str | None = None,
    ) -> list[dict[str, Any]]:
        """只在**原文分词**上做 BM25（spec 051 的第 4 路）。

        ## 为什么和 `search_bm25` 分成两个方法

        `search_bm25` 搜摘要/结论，代表「这张卡在讲这件事」；
        这里搜窗口内原文，代表「这句话在这张卡的窗口里出现过」。
        两个语义强度不同，**分数必须分开归一** —— 塞进同一条 BM25 的
        properties 会让 30 条原文的长文本稀释摘要的语义分（005 担心的事）。

        原文一条都没有的卡（`raw_text_tokens` 为空）自然不参与这一路。
        """
        self.ensure_collection()
        query_tokens = tokenize_for_query(text)
        if not query_tokens:
            return []
        query = (
            "query ($query: String!) {"
            " Get { MemoryEvent("
            'bm25: {query: $query, properties: ["raw_text_tokens"]}, '
            f"limit: {int(limit)}, where: "
            + self._where_graphql(namespace, date_from=date_from)
            + f") {{{self._FIELDS}}} }} }}"
        )
        try:
            data = self._graphql(query, {"query": query_tokens})
        except WeaviateStoreError as exc:
            # 老 collection 还没补属性时，说清修复方式，别让人猜
            if "raw_text_tokens" in str(exc):
                raise WeaviateStoreError(
                    "collection 缺 raw_text_tokens 属性：启动一次会自动补齐，"
                    "或跑 harness/reindex_raw_text.py"
                ) from None
            raise
        return [
            self._to_hit(
                obj, score=float((obj.get("_additional") or {}).get("score") or 0.0)
            )
            for obj in self._extract_hits(data)
        ]

    def search_bm25(
        self,
        text: str,
        namespace: str,
        *,
        limit: int = 50,
        date_from: str | None = None,
    ) -> list[dict[str, Any]]:
        """BM25 关键词召回。Weaviate 的 bm25 分没有上界，这里保留原分。

        查询词先过 `tokenize_for_query`（与索引侧同一套 bigram 规则），
        再只在这些 `*_tokens` 字段上做 BM25 —— 这样中文 2 字查询也能命中。
        """
        self.ensure_collection()
        query_tokens = tokenize_for_query(text)
        if not query_tokens:
            return []
        props = ", ".join(f'"{p}"' for p in self._BM25_PROPERTIES)
        query = (
            "query ($query: String!) {"
            " Get { MemoryEvent("
            f"bm25: {{query: $query, properties: [{props}]}}, "
            f"limit: {int(limit)}, where: "
            + self._where_graphql(namespace, date_from=date_from)
            + f") {{{self._FIELDS}}} }} }}"
        )
        data = self._graphql(query, {"query": query_tokens})
        return [
            self._to_hit(
                obj, score=float((obj.get("_additional") or {}).get("score") or 0.0)
            )
            for obj in self._extract_hits(data)
        ]

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    def __enter__(self) -> WeaviateStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
