"""commit 通道：由外部聊天 LLM 直接提交「上下文 + 记忆决策」（spec 068）。

## 与 `ingest` 的分工

| 通道 | 谁做切分 | 谁抽实体 | 一次给多少 |
|---|---|---|---|
| `POST /admin/ingest` | **系统**（`llm_split` 二分） | jieba | 一批 30 条，系统自己切 |
| `POST /admin/memory/commit` | **LLM**（已经给好边界） | 系统只做词典登记 | 每轮一条 context + N 个已定事件 |

外接的聊天 LLM 每一轮都在读完整上下文（否则它没法回应），所以它**已经知道**
「这段讲了 3 件事、各是谁、挂了哪句话」。再让系统切一次，既重复劳动又切不准
（spec 036 实测：同输入两次切分结果不同，丢过东西）。

## 系统只做三件事

1. **写原文**：`context` 每条 → `raw_quote`（`quote_id` 由内容哈希决定，幂等）
2. **建卡**：`raw_quote_ids` 按 `source_indices` 精确挂，不再整批挂
3. **写图**：`remember_event` 内部已经做了，这里不额外写

**不切分、不抽实体（只用 jieba 复核 LLM 给的名字）、不调 LLM。**

## 幂等

- `quote_id` = hash(namespace, source, session_id, ts, text) → 同一条消息永远同 id
- `event_id` = hash(namespace, anchor)（spec 067）→ 同一批原文永远同一张卡
- 因此同一份请求重发两次：quote_ids / event_ids 完全一致，`created` 第二次全 False

## 锚点（spec 068 的取舍，见 spec Notes）

`remember_event` 默认用 `raw_quote_ids[0]` 当锚点。commit 通道里常出现
「一段对话里有几件事，证据都是同一批原文」，光靠首条原文区分不开 ——
所以这里给每张卡算一个**由证据集决定的**锚点（单条原文时与 ingest 完全同锚，
跨通道去重仍然成立）。锚点只进哈希，不出现在卡上。
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

from memory.config import Settings
from memory.services.entity_attention import AttentionStore
from memory.services.labeler import load_entity_dictionary
from memory.services.raw_quote import (
    RawQuoteStore,
    db_path_from_settings,
    quote_id_for,
    quotes_for_event,
    _parse_ts as parse_quote_ts,
)
from memory.services.remember import remember_event
from memory.services.weaviate_store import WeaviateStore

logger = logging.getLogger("memory.commit")

#: 原文里允许的对话角色。commit 的 turn 没有 role 字段 —— 说话人已经由
#: `speaker` 表达了，这里统一记 `user`，不假装知道更多。
DEFAULT_ROLE = "user"

#: 从前缀里认说话人：`鱼鱼子：今天好累` / `鱼鱼子: 今天好累`。
#:
#: 1–30 个字符、不含冒号与换行 —— 放宽到整行会让「他说：xxx」这种叙述句
#: 把「他说」认成说话人，所以上限按名字长度来定。
_SPEAKER_PREFIX = re.compile(r"^([^：:\n]{1,30})[：:]")


class CommitError(ValueError):
    """请求本身不合法（入口层转 400）。

    与 `GuardError`（单条摘要不合法，来自 `remember_event`）分开：这里拦的是
    **整批**的问题 —— `context` 为空、某条摘要为空、`attention` 不在 [0,1]。
    """


@dataclass(frozen=True)
class _EventView:
    """给 `quotes_for_event` 用的最小视图 —— 它只读 `source_indices`。"""

    source_indices: list[int]


@dataclass(frozen=True)
class CommitOutcome:
    """一次 commit 的落库结果（入口层转成响应体）。"""

    #: 与请求里的 context 等长、同序
    quote_ids: list[str]
    event_ids: list[str]
    created: list[bool]
    #: 统计：实体名来自哪里（`speaker` = 前缀/显式说话人，`explicit` = entities）
    entities_used: dict[str, int] = field(default_factory=dict)
    #: 解析出的说话人（与 context 同序，解析不出是空串）—— 服务层测试用
    speakers: list[str] = field(default_factory=list)
    #: 每张卡实际用的锚点（不进卡、只进 event_id 哈希）—— 排障用
    anchors: list[str | None] = field(default_factory=list)


# ---------------------------------------------------------------- 原文


# spec 069 A：前缀解析提到 `core/speaker.py`，ingest 也用同一份。
# 这里保留同名导入，避免改动本模块内的所有调用点。
from memory.core.speaker import parse_speaker  # noqa: E402




def resolve_turn(turn: Mapping[str, Any]) -> tuple[str, str]:
    """一条 context 落到 `(speaker, 落库文本)`。

    ## 为什么空 speaker 时原文原样落库

    `speaker` 为空说明客户端没单独给说话人 —— 那说话人只可能已经写在
    `text` 里（`鱼鱼子：今天好累`）。这时把 `speaker` **再拼一遍**会变成
    `鱼鱼子：鱼鱼子：今天好累`，而 `quote_id` 由文本哈希决定，拼错就永远
    对不上同一条消息 —— 幂等直接破掉。

    所以：拼前缀只在**显式给了 speaker 且原文没带这个前缀**时做。
    """
    raw_text = str(turn.get("text") or "")
    speaker = str(turn.get("speaker") or "").strip()

    if speaker:
        if not _has_prefix(raw_text, speaker):
            raw_text = f"{speaker}：{raw_text}"
        return speaker, raw_text

    return parse_speaker(raw_text), raw_text


def _has_prefix(text: str, speaker: str) -> bool:
    """文本是否已经以 `speaker：` 开头。

    只在显式给 speaker 时用，避免把前缀拼两遍。
    """
    m = _SPEAKER_PREFIX.match(text or "")
    return bool(m) and m.group(1).strip() == speaker


# ---------------------------------------------------------------- 锚点


def _quote_set_signature(quote_ids: Iterable[str]) -> str:
    """证据集签名：只由「挂了哪几条原文」决定，与顺序/摘要/时间无关。"""
    joined = "\x1f".join(sorted(q for q in quote_ids if q))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:8]


def anchor_for(
    quote_ids: list[str],
    summary: str = "",
    seen: dict[str, list[str]] | None = None,
) -> str | None:
    """这张卡用什么锚点（进 `event_id` 哈希，不进卡）。

    ## 规则

    | 证据 | 锚点 | 理由 |
    |---|---|---|
    | 一条原文 | `msg_xxx` | 与 ingest **完全同锚**，跨通道去重成立 |
    | 多条原文 | `msg_xxx|q<证据集签名>` | 同一首条原文、不同证据 = 两件事 |
    | 与前面某张卡锚点相同 | 再拼 `|s<摘要哈希>` | 证据完全相同，只剩摘要能区分 |

    前两行是**纯函数**：同一个事件无论跟谁一起提交都是同一个锚点。
    第三行只在「证据集完全相同」时触发 —— 那是 spec 067 Notes 里写明的边界
    （同一批原文本质上是同一件事的证据），此时唯一还能区分的信息就是摘要。

    Args:
        quote_ids: 这张卡要挂的原文（已按 source_indices 过滤）。
        summary: 摘要 —— 只在「证据集完全相同」时进兜底锚点。
        seen: 本次请求内 `{基础锚点: [已占用的摘要]}`。给了才做撞车兜底。
    """
    if not quote_ids:
        return None
    base = quote_ids[0]
    if len(quote_ids) > 1:
        base = f"{base}|q{_quote_set_signature(quote_ids)}"
    if seen is None:
        return base

    text = (summary or "").strip()
    used = seen.setdefault(base, [])
    if text in used:
        # 同一件事重报（证据、摘要都一样）→ 同一个锚点 → 幂等命中
        return base
    used.append(text)
    if len(used) == 1:
        return base
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return f"{base}|s{digest[:8]}"


# ---------------------------------------------------------------- 时间


def _event_msg_time(ev: Mapping[str, Any], context: list[Mapping[str, Any]]):
    """这张卡对应哪条消息的时间：证据里最早的那个 ts。

    拿不到就退回整批最早 —— 与 `quotes_for_event` 的「回退整批」同口径，
    宁可时间粗一点，也不要空着（空着会让相对时间换算全落到导入日）。
    """
    stamps: list[datetime] = []
    for i in ev.get("source_indices") or []:
        try:
            idx = int(i)
        except (TypeError, ValueError):
            continue
        if 1 <= idx <= len(context):
            parsed = parse_quote_ts(context[idx - 1].get("ts"))
            if parsed is not None:
                stamps.append(parsed)
    if not stamps:
        for turn in context:
            parsed = parse_quote_ts(turn.get("ts"))
            if parsed is not None:
                stamps.append(parsed)
    return min(stamps) if stamps else None


# ---------------------------------------------------------------- 实体


def _accumulate_alias_evidence(
    *,
    namespace: str,
    context: list[dict],
    session_id: str | None,
    settings: Settings,
    now: datetime,
) -> None:
    """从本批上下文里抽别名证据并累积（spec 080 T6-f）。

    **必须有 msg_id**：它是证据去重键，没有就无法区分「同一句话」和
    「又一次触发」，会让计数虚高。

    没有引用信息时也跳过 —— 那说明来源不是 QQ，或导出管线没带。
    """
    try:
        from memory.core.alias_from_reply import (
            collect_evidence,
            collect_mention_evidence,
        )
        from memory.services.alias_reply_store import AliasReplyStore

        # 归一成推断模块认识的形状（它读 text/sender/msg_id/reply_to）
        msgs: list[dict[str, object]] = []
        for turn in context:
            mid = turn.get("msg_id")
            if not mid:
                continue
            speaker, text = resolve_turn(turn)
            msgs.append({
                "msg_id": str(mid),
                "ts": turn.get("ts"),
                "sender": speaker,
                "text": text,
                "reply_to": turn.get("reply_to"),
                "reply_summary": turn.get("reply_summary"),
            })
        if not msgs:
            return

        evidence = collect_evidence(msgs)            # type: ignore[arg-type]
        evidence += collect_mention_evidence(msgs)   # type: ignore[arg-type]
        if not evidence:
            return

        added = AliasReplyStore.from_settings().record(namespace, evidence)
        if added:
            logger.info("别名证据 +%d 条（session=%s）", added, session_id)
    except Exception as exc:  # noqa: BLE001 - 增强项，绝不让摄取失败
        logger.warning("别名证据累积失败（忽略）: %s: %s",
                       type(exc).__name__, exc)


def _entity_sources(events: list[Mapping[str, Any]], speakers: list[str]):
    """收集要灌进 jieba 的名字，按「来自哪」分开。

    - `speaker`：说话人（确定的真人名 → `nr`）
    - `explicit`：`CommitEvent.entities` 里给的（kind=person → `nr`，其余 → `nz`）

    返回 `(persons, others, counts)`；`counts` 是**去重后**的名字数。
    """
    persons: list[str] = []
    others: list[str] = []
    speaker_names: list[str] = []
    explicit_names: list[str] = []

    for name in speakers:
        clean = (name or "").strip()
        if clean and clean not in speaker_names:
            speaker_names.append(clean)

    for ev in events:
        for item in ev.get("entities") or []:
            if isinstance(item, str):
                name, kind = item, ""
            elif isinstance(item, Mapping):
                name, kind = str(item.get("name") or ""), str(item.get("kind") or "")
            else:
                continue
            clean = name.strip()
            if not clean or clean in explicit_names:
                continue
            explicit_names.append(clean)
            if kind.strip().lower() == "person":
                persons.append(clean)
            else:
                others.append(clean)

    persons.extend(speaker_names)
    # 显式给的人名优先按 person 处理；非 person 的进 others（标 nz）
    counts = {"speaker": len(speaker_names), "explicit": len(explicit_names)}
    return persons, others, counts


# ---------------------------------------------------------------- 校验


def _validate(context: list[Mapping[str, Any]], events: list[Mapping[str, Any]]) -> None:
    """写任何东西之前先把整批校验完。

    **为什么校验放在写之前**：原文是只增不删的事实层，写进去就撤不回。
    如果第 3 条事件才发现摘要为空，前两张卡已经落了 —— 调用方看到 400，
    库里却多了半批数据，重试还会因为幂等命中而「看起来成功」。
    """
    if not context:
        raise CommitError("context 不能为空")
    for i, turn in enumerate(context, 1):
        if not str(turn.get("text") or "").strip():
            raise CommitError(f"context 第 {i} 条 text 为空")
    for i, ev in enumerate(events, 1):
        summary = ev.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            raise CommitError(f"events 第 {i} 条 summary 为空")

        emotion = ev.get("emotion_intensity", 0.0)
        if isinstance(emotion, bool) or not isinstance(emotion, (int, float)):
            raise CommitError(f"events 第 {i} 条 emotion_intensity 必须是数字")
        if not 0.0 <= float(emotion) <= 1.0:
            raise CommitError(
                f"events 第 {i} 条 emotion_intensity 必须在 [0,1]，收到 {emotion}"
            )

        for name, value in (ev.get("attention") or {}).items():
            if not str(name).strip():
                raise CommitError(f"events 第 {i} 条 attention 里有空名字")
            try:
                v = float(value)
            except (TypeError, ValueError):
                raise CommitError(
                    f"events 第 {i} 条 attention[{name!r}] 必须是数字，收到 {value!r}"
                ) from None
            if not 0.0 <= v <= 1.0:
                raise CommitError(
                    f"events 第 {i} 条 attention[{name!r}] 必须在 [0,1]，收到 {v}"
                )


# ---------------------------------------------------------------- 主流程


def run_commit(
    *,
    namespace: str,
    settings: Settings,
    source: str = "chat",
    session_id: str | None = None,
    context: list[Mapping[str, Any]],
    events: list[Mapping[str, Any]],
    #: 让 LLM 决定「该记了」的那条消息（spec 068 复核后新增）。
    #:
    #: **如果它不在 `context` 里，会一并写入原文表** —— 否则这条真实消息
    #: 就永久丢了（事实层缺口不可恢复）。在 context 里则不重复写（幂等）。
    trigger: Mapping[str, Any] | None = None,
    store: Any = None,
    embedder: Any = None,
    graph_writer: Any = None,
    raw_store: RawQuoteStore | None = None,
    attention_store: AttentionStore | None = None,
    now: datetime | None = None,
) -> CommitOutcome:
    """把一份「上下文 + 记忆决策」落库。

    Args:
        namespace: 记忆域（入口层从 `MEMORY_NAMESPACE` 或请求取得）。
        settings: 配置。
        source: 原文来源标签（进 `quote_id` 哈希，改了就是另一条原文）。
        session_id: 会话 id（进 `quote_id` 哈希，也写进卡上）。
        context: `[{speaker, text, ts}]`，**顺序即 `source_indices` 的 1-based 序号**。
        events: `[{summary, source_indices, entities, attention, ...}]`。
        store / embedder / graph_writer: 可注入替身（测试用），语义同 `remember_event`。
        raw_store: 原文库替身（测试用）。
        attention_store: 关注度表替身（测试用）。
        now: 当前时刻（UTC），缺省取系统时间。

    Returns:
        `CommitOutcome`：quote_ids / event_ids / created / entities_used / …

    Raises:
        CommitError: 整批参数不合法（入口层转 400）。
    """
    _validate(context, events)

    moment = now or datetime.now(timezone.utc)
    raw = raw_store or RawQuoteStore(db_path_from_settings(settings))

    # 1) 原文先落库。**顺序写、不并发**：sqlite 的写锁没必要自己抢。
    quote_ids: list[str] = []
    speakers: list[str] = []
    #: `quote_id → 说话人`（spec 069 A）。建卡时按卡的原文找对应的人。
    speaker_of: dict[str, str] = {}
    for turn in context:
        speaker, text = resolve_turn(turn)
        qid = quote_id_for(
            namespace=namespace,
            source=source,
            session_id=session_id,
            ts=turn.get("ts"),
            text=text,
        )
        raw.put(
            namespace=namespace,
            quote_id=qid,
            text=text,
            role=DEFAULT_ROLE,
            source=source,
            ts=turn.get("ts"),
            session_id=session_id,
            # 引用信息（spec 080 T6-f）：别名推断的锚点，必须随原文落库
            msg_id=turn.get("msg_id"),
            reply_to=turn.get("reply_to"),
            now=moment,
        )
        quote_ids.append(qid)
        speakers.append(speaker)
        if speaker:
            speaker_of[qid] = speaker

    # 1.5) trigger 也落库（spec 068 复核后新增）
    #
    # HTTP 层原先只把 trigger 写日志。若调用方没把它放进 `context`，
    # 那条真实消息就**永久丢了**（事实层缺口，不可恢复）。
    #
    # 在 context 里就不重复写 —— `quote_id` 由内容哈希决定，`put` 幂等。
    if trigger:
        _t_speaker, _t_text = resolve_turn(trigger)
        _t_qid = quote_id_for(
            namespace=namespace,
            source=source,
            session_id=session_id,
            ts=trigger.get("ts"),
            text=_t_text,
        )
        raw.put(
            namespace=namespace,
            quote_id=_t_qid,
            text=_t_text,
            role=DEFAULT_ROLE,
            source=source,
            ts=trigger.get("ts"),
            session_id=session_id,
            msg_id=trigger.get("msg_id"),
            reply_to=trigger.get("reply_to"),
        )
        # trigger 的说话人也进映射 —— 它常是这张卡最关键的当事人
        if _t_speaker and _t_qid not in speaker_of:
            speaker_of[_t_qid] = _t_speaker

    # 1.9) 别名证据累积（spec 080 T6-f）
    #
    # 「A 用称呼点人 → B 引用回应」与「@账号 + 紧邻称呼」两种模式，
    # 累积到 `alias_reply_evidence` 表；够格了才由离线任务升进图。
    #
    # **增强项**：失败只 warning，绝不拖垮摄取。
    _accumulate_alias_evidence(
        namespace=namespace,
        context=context,
        session_id=session_id,
        settings=settings,
        now=moment,
    )

    # 2) 实体先灌词典 —— `remember_event` 内部的 jieba 抽取必须已经认识它们。
    #
    # 灌的是**确定性信息**：说话人是真人名，entities 是 LLM 指名道姓给的。
    # 这正是 commit 通道相对 ingest 的增益：不必等「出现过几次」才学会一个名字。
    persons, others, counts = _entity_sources(events, speakers)
    added = load_entity_dictionary(persons=persons, entities=others)
    entities_used = {**counts, "added": int(added)}

    # 3) 逐事件建卡。锚点按证据集算，同请求内撞车时退回摘要区分。
    outcome_ids: list[str] = []
    outcome_created: list[bool] = []
    outcome_anchors: list[str | None] = []
    seen: dict[str, list[str]] = {}

    active_store = store
    owns_store = active_store is None
    if active_store is None:
        active_store = WeaviateStore(settings)
    try:
        for ev in events:
            view = _EventView(source_indices=list(ev.get("source_indices") or []))
            quotes = quotes_for_event(view, quote_ids, len(context))
            summary = str(ev.get("summary") or "")
            anchor = anchor_for(quotes, summary, seen) if quotes else None

            attention = ev.get("attention") or {}
            # `remember_event(attention=)` 只收单个 float。这里取这批的最高值：
            # 它决定「写卡时顺手记进关注度表」的那一档，之后逐名字的精确值
            # 会由下面的 AttentionStore.set 覆盖（decided_by="llm"）。
            top = max((float(v) for v in attention.values()), default=None)

            # spec 069 A：这张卡挂的原文涉及哪些说话人 → 注入 person 实体。
            # `speaker_of` 在写原文那段已经建好（quote_id → 说话人）。
            _speakers = list(dict.fromkeys(
                speaker_of[q] for q in quotes if q in speaker_of))
            result = remember_event(
                namespace=namespace,
                summary=summary,
                raw_quote_ids=quotes,
                speakers=_speakers,
                anchor=anchor,
                attention=top,
                emotion_intensity=float(ev.get("emotion_intensity") or 0.0),
                # spec 068：这两个字段原先只接收不落库（静默丢弃）
                conclusion=(str(ev["conclusion"]).strip()
                            if ev.get("conclusion") else None),
                unresolved=[str(x) for x in (ev.get("unresolved") or [])],
                session_id=session_id,
                msg_time=_event_msg_time(ev, context),
                settings=settings,
                store=active_store,
                embedder=embedder,
                graph_writer=graph_writer,
                now=moment,
            )
            outcome_ids.append(result.event_id)
            outcome_created.append(bool(result.created))
            outcome_anchors.append(anchor)
    finally:
        if owns_store and active_store is not None:
            active_store.close()

    # 4) 关注度写表。放在建卡**之后**：卡是主路径，表是增强项。
    if any(ev.get("attention") for ev in events):
        att = attention_store or AttentionStore(db_path_from_settings(settings))
        for ev in events:
            for name, value in (ev.get("attention") or {}).items():
                try:
                    att.set(
                        namespace,
                        str(name),
                        float(value),
                        note=f"commit:{session_id or '-'}",
                        decided_by="llm",
                        now=moment,
                    )
                except Exception as exc:  # noqa: BLE001 - 增强项，不该让卡失败
                    logger.warning("commit 写关注度失败（已忽略）%s: %s", name, exc)

    logger.info(
        "commit 落库 | ns=%s quotes=%d events=%d created=%d | speaker=%d entity=%d",
        namespace,
        len(quote_ids),
        len(events),
        sum(1 for c in outcome_created if c),
        entities_used.get("speaker", 0),
        entities_used.get("explicit", 0),
    )

    return CommitOutcome(
        quote_ids=quote_ids,
        event_ids=outcome_ids,
        created=outcome_created,
        entities_used=entities_used,
        speakers=speakers,
        anchors=outcome_anchors,
    )
