"""A5 MCP stdio 入口：JSON-RPC 2.0 over stdin/stdout。

硬约束：
  - **stdout 只写协议消息**；运行日志一律落 `LOG_FILE`（见 core/logging.py），不走 std。
  - 一行一个 JSON 对象（MCP 用换行分隔的 JSON-RPC，不是 batch）。

启动：
    MEMORY_NAMESPACE=agent-a uv run memory-mcp
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any

from memory.config import Settings, load_settings
from memory.core.logging import fatal, setup_logging
from memory.core.tools import INSTRUCTIONS, PROTOCOL_VERSION, SERVER_NAME, SERVER_VERSION, TOOLS
from memory.services.feedback import submit_feedback
from memory.services.forget import MCP_REASONS, forget_event
from memory.services.recall import recall
from memory.services.recall_trace import trace_store_from_settings
from memory.services.remember import remember_event

log = logging.getLogger("memory.mcp")

JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603


def _write(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _result(msg_id: Any, result: dict[str, Any]) -> None:
    _write({"jsonrpc": "2.0", "id": msg_id, "result": result})


def _error(msg_id: Any, code: int, message: str) -> None:
    _write({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}})


def _tool_text(payload: dict[str, Any], *, is_error: bool = False) -> dict[str, Any]:
    """把业务结果包成 MCP tool result。"""
    out: dict[str, Any] = {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]
    }
    if is_error:
        out["isError"] = True
    return out


# ---------- 工具处理器（M1 为桩，B/C/E 阶段逐个实现） ----------


def _tool_recall(settings: Settings, args: dict[str, Any]) -> dict[str, Any]:
    """C7 `memory_recall`：检索与 query 相关的记忆材料。

    事实源不可用会抛 `RecallUnavailableError`，由外层转成 `isError`——
    MCP 没有 HTTP 状态码，调用方只能靠 isError 区分「查不到」和「查失败」。
    """
    namespace = settings.MEMORY_NAMESPACE
    if namespace is None:  # 防御性：main 已拦截
        raise RuntimeError("MEMORY_NAMESPACE 未设置")

    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query 必须是非空字符串")

    # 传 trace_store 才会产出 trace_id —— 这是 memory_feedback 的前置凭据。
    # **但存储初始化必须容错**：trace 是辅助数据，不能让「账本写不了」
    # 连累「查记忆」这件正事。真踩过：目录不可写时整个 recall 变 isError。
    try:
        trace_store = trace_store_from_settings(settings)
    except Exception as exc:  # noqa: BLE001 - 放弃 feedback 能力，召回照常
        log.warning("引用凭据存储不可用，本次召回不带 trace_id: %s", exc)
        trace_store = None

    # spec 075：`need_detail` 是**入参**（用户要求），默认 False = 只查图。
    # 由调用方（agent）判定「这次要不要原文细节」，不由关键词猜。
    need_detail = bool(args.get("need_detail", False))

    # spec 065 附录：接上召回计数器。用单例（理由同 admin_http）。
    try:
        from memory.services.recall_count import get_counter as _get_counter

        _counter = _get_counter(settings)
    except Exception as exc:  # noqa: BLE001 - 计数是派生数据
        log.warning("召回计数器不可用（本次不计数）: %s", exc)
        _counter = None

    result = recall(
        query,
        namespace=namespace,
        settings=settings,
        trace_store=trace_store,
        need_detail=need_detail,
        counter=_counter,
    )
    return result.to_payload()


def _tool_remember(settings: Settings, args: dict[str, Any]) -> dict[str, Any]:
    """B1 `memory_remember`：把 LLM 的意图落成一条事件卡。

    namespace 来自进程环境（已在 main 里校验非空），不进工具参数。
    参数非法 / 下游不可用都会由外层转成 isError，这里不吞异常。
    """
    namespace = settings.MEMORY_NAMESPACE
    if namespace is None:  # 理论上 main 已拦截，防御性保留
        raise RuntimeError("MEMORY_NAMESPACE 未设置")

    result = remember_event(
        namespace=namespace,
        summary=args.get("summary"),
        date_hint=args.get("date_hint"),
        pinned=args.get("pinned", False),
        important=args.get("important", False),
        emotion_intensity=args.get("emotion_intensity", 0.0),
        context=args.get("context"),
        # spec 053 补充：写入方可以直接表达关注度，不必先调 memory_attention。
        # 它只写表（summary 已成型，改不了这条的详略），影响之后的切分。
        attention=args.get("attention"),
        settings=settings,
    )
    return result.to_tool_result()


def _tool_forget(settings: Settings, args: dict[str, Any]) -> dict[str, Any]:
    """D7 遗忘：软删，移出索引但保留事实层（A32）。"""
    namespace = settings.MEMORY_NAMESPACE
    if namespace is None:  # 防御性：main 已拦截
        raise RuntimeError("MEMORY_NAMESPACE 未设置")

    event_id = args.get("event_id")
    if not isinstance(event_id, str) or not event_id.strip():
        raise ValueError("event_id 必须是非空字符串")

    reason = args.get("reason", "user_forget")
    # 入口自己收窄：service 的 `ALLOWED_REASONS` 含管理侧专用的
    # `retention_expired`，那个理由 LLM 没有能力判断，不该从这里进来。
    if reason not in MCP_REASONS:
        raise ValueError(f"reason 必须是 {MCP_REASONS} 之一，收到 {reason!r}")
    result = forget_event(
        namespace=namespace,
        event_id=event_id,
        reason=reason,
        settings=settings,
    )
    return result.to_tool_result()


def _tool_feedback(settings: Settings, args: dict[str, Any]) -> dict[str, Any]:
    """E2 引用上报：告诉服务端本次召回里哪些材料真的被用了。

    `confirmed_by_use` 的**唯一**写入通道（C.B6 禁止自动判定）。
    参数不合法 → `FeedbackError` → 外层转 `isError`，让调用方自己修正重试。
    """
    namespace = settings.MEMORY_NAMESPACE
    if namespace is None:  # 防御性：main 已拦截
        raise RuntimeError("MEMORY_NAMESPACE 未设置")

    trace_id = args.get("trace_id")
    if not isinstance(trace_id, str) or not trace_id.strip():
        raise ValueError("trace_id 必须是非空字符串")

    used = args.get("used_material_ids")
    if not isinstance(used, list) or not used:
        raise ValueError("used_material_ids 必须是非空数组")

    outcome = submit_feedback(
        namespace=namespace,
        trace_id=trace_id,
        used_material_ids=used,
        settings=settings,
    )
    return outcome.to_tool_result()


def _tool_whoami(settings: Settings, args: dict[str, Any]) -> dict[str, Any]:
    """`memory_whoami`：我是谁 + 我与别人的关系。

    为什么给 LLM 用：用户会问「你记得我是谁吗」「我和某人什么关系」，
    这些答案必须来自记忆，不能让模型凭空编。
    """
    from memory.services.whoami import build_whoami

    include_relations = args.get("include_relations", True)
    namespace = settings.MEMORY_NAMESPACE or ""
    got = build_whoami(settings, namespace=namespace)
    ident = got.get("identity") or {}

    lines = []
    if not ident.get("configured"):
        lines.append("还没有配置「我是谁」（SELF_QQ）—— 我不知道登录的是哪个账号。")
    elif not ident.get("uid"):
        lines.append(f"配了 SELF_QQ={ident.get('qq')}，但成员表里查不到这个账号。")
    else:
        name = ident.get("canonical") or ident.get("qq")
        lines.append(f"你是 {name}（QQ {ident.get('qq')}，uid {ident.get('uid')}）。")
        names = ident.get("names") or []
        if names:
            lines.append(f"你在这个域里有 {len(names)} 个群名片，例如："
                         + "、".join(names[:5]))
        if ident.get("reason"):
            lines.append(f"注意：{ident['reason']}")

    rels = got.get("relations") or []
    if include_relations:
        if rels:
            lines.append(f"以你为起点的关系 {len(rels)} 条：")
            for r in rels[:10]:
                lines.append(f"  - {r['predicate']} → {r['target']}")
        else:
            lines.append(f"（没有以你为起点的关系：{got.get('relations_note') or '无'}）")

    return {
        "content": [{"type": "text", "text": "\n".join(lines)}],
        "structuredContent": got,
        "isError": False,
    }

def _text_result(text: str, *, is_error: bool = False) -> dict[str, Any]:
    """纯文本工具结果。

    `memory_attention` 这类「只回一句话」的工具用它，省掉手写
    `{"content": [{"type": "text", "text": ...}], ...}` 的重复。
    """
    out: dict[str, Any] = {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }
    return out


def _tool_block(settings: Settings, args: dict[str, Any]) -> dict[str, Any]:
    """`memory_block`：屏蔽/解除/查看（spec 062）。

    ## 为什么给 LLM 这个工具

    用户会直接说「别再提他了」。如果只能人去开管理接口，那这个功能
    就等于不存在（和 `attention` 同一个理由）。

    ## 但护栏更严

    屏蔽比调 attention 更狠 —— 调错了用户会**真的看不到内容**。
    所以 description 只允许「用户明确说不想再看到」，禁止从
    「用户好像不喜欢」这种推测触发。
    """
    from memory.services.entity_block import store_for

    namespace = settings.MEMORY_NAMESPACE or ""
    action = str(args.get("action") or "block").strip().lower()
    name = str(args.get("name") or "").strip()
    store = store_for(settings)

    if action == "list":
        rows = store.list_all(namespace)
        if not rows:
            return _text_result("当前没有被屏蔽的实体。")
        lines = [f"当前屏蔽了 {len(rows)} 个实体（它们的事不会出现在召回里）："]
        for b in rows:
            tail = f"（{b.reason}）" if b.reason else ""
            lines.append(f"- {b.name}{tail}")
        return _text_result("\n".join(lines))

    if not name:
        return _text_result(f"action={action} 时必须给出 name。")

    if action == "unblock":
        removed = store.remove(namespace, name)
        if removed:
            return _text_result(
                f"已解除对「{name}」的屏蔽 —— 关于它的历史记忆立刻重新可见。"
            )
        return _text_result(f"「{name}」本来就不在屏蔽名单里。")

    if action != "block":
        return _text_result(f"不认识的 action：{action}（应为 block/unblock/list）")

    try:
        got = store.add(namespace, name, reason=str(args.get("reason") or ""))
    except ValueError as exc:
        return _text_result(f"屏蔽失败：{exc}", is_error=True)
    except Exception as exc:  # noqa: BLE001
        log.warning("屏蔽失败: %s", exc)
        return _text_result(f"屏蔽失败：{exc}", is_error=True)
    return _text_result(
        f"已屏蔽「{got.name}」—— 它的事不会再出现在召回结果里。\n"
        "历史记忆**没有删**，解除后立刻回来（action=unblock）。"
    )


def _tool_attention(settings: Settings, args: dict[str, Any]) -> dict[str, Any]:
    """`memory_attention`：设置实体关注度（spec 053）。

    ## 三道护栏

    1. **note 必填**：必须写用户原话依据。空 note 直接拒绝 ——
       逼 LLM 留下可审计的理由，而不是凭感觉设值。
    2. **记 decided_by="llm"**：人能在管理接口一眼分辨并推翻。
    3. 值必须落在 0–1，名字不能为空。

    ## 为什么不接受「自动推断」

    attention 会长期影响之后所有记忆的详略。让 LLM 从聊天频次去猜，
    一旦猜错就污染了整条时间线的记忆粒度，而且很难被发现。
    所以这里只接受「用户明确表达」这一种来源，由工具的 description 约束。
    """
    from memory.services.entity_attention import (
        AttentionStore,
        detail_level,
    )
    from memory.services.raw_quote import db_path_from_settings

    name = str(args.get("name") or "").strip()
    note = str(args.get("note") or "").strip()
    raw_value = args.get("attention")

    if not name:
        return _text_result("必须给出实体名（name）。")
    if not note:
        return _text_result(
            "note 必填：请写清用户的原话依据（例如「用户说：小张的事多记一点」）。"
            "没有明确依据就不要设置关注度。"
        )
    try:
        value = float(raw_value)
    except (TypeError, ValueError):
        return _text_result(f"attention 必须是 0–1 的数字，收到 {raw_value!r}。")
    if not 0.0 <= value <= 1.0:
        return _text_result(f"attention 必须在 0–1 之间，收到 {value}。")

    namespace = settings.MEMORY_NAMESPACE or ""
    try:
        store = AttentionStore(db_path_from_settings(settings))
        got = store.set(namespace, name, value, note=note, decided_by="llm")
    except Exception as exc:  # noqa: BLE001
        log.warning("设置关注度失败: %s", exc)
        return _text_result(f"设置失败：{exc}")

    level = detail_level(got.attention)
    label = {"brief": "日常（一句话）", "normal": "比较在意（两三句）",
             "rich": "很在意（完整段落）"}.get(level, level)
    return _text_result(
        f"已把「{got.name}」的关注度设为 {got.attention:.2f}（{label}）。\n"
        f"依据：{got.note}\n"
        "注意：只影响**之后**新写入的记忆，早期已经记下的卡片保持原样（刻意的）。"
    )


HANDLERS = {
    "memory_recall": _tool_recall,
    "memory_remember": _tool_remember,
    "memory_forget": _tool_forget,
    "memory_whoami": _tool_whoami,
    "memory_attention": _tool_attention,
    "memory_block": _tool_block,
    "memory_feedback": _tool_feedback,
}


# ---------- 方法分派 ----------


def handle_message(msg: dict[str, Any], settings: Settings) -> None:
    method = msg.get("method")
    msg_id = msg.get("id")
    is_notification = "id" not in msg

    if method == "initialize":
        namespace = settings.MEMORY_NAMESPACE
        _result(
            msg_id,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": INSTRUCTIONS,
                "_meta": {"namespace": namespace},
            },
        )
        log.info("initialize: namespace=%r", namespace)

    elif method == "tools/list":
        _result(msg_id, {"tools": list(TOOLS.values())})

    elif method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}

        if name not in TOOLS:
            _error(msg_id, JSONRPC_INVALID_PARAMS, f"unknown tool: {name!r}")
            return

        # 入参不允许携带 namespace——它只能来自进程环境
        if "namespace" in args:
            log.warning("拒绝工具 %s 的 namespace 入参", name)
            _result(
                msg_id,
                _tool_text(
                    {"error": "namespace 不可作为入参传入；它由 MEMORY_NAMESPACE 环境变量决定"},
                    is_error=True,
                ),
            )
            return

        try:
            payload = HANDLERS[name](settings, args)
        except NotImplementedError as exc:
            _result(msg_id, _tool_text({"error": str(exc)}, is_error=True))
        except Exception as exc:  # 兜底：任何异常都转成 tool error，不让进程崩
            log.exception("tool %s failed", name)
            _result(
                msg_id,
                _tool_text({"error": f"{type(exc).__name__}: {exc}"}, is_error=True),
            )
        else:
            _result(msg_id, _tool_text(payload))

    elif method == "ping":
        _result(msg_id, {})

    elif method in ("notifications/initialized", "notifications/cancelled"):
        if not is_notification:
            _result(msg_id, {})
        # 通知无需响应

    else:
        if is_notification:
            log.warning("忽略未知通知: %s", method)
        else:
            _error(msg_id, JSONRPC_METHOD_NOT_FOUND, f"method not found: {method!r}")


def main() -> int:
    try:
        settings = load_settings()
    except Exception as exc:  # 配置阶段失败：日志文件可能还没建
        fatal(None, f"配置加载失败: {exc}")
        return 1

    setup_logging(settings)

    # 注意判的是「空」而不是「None」：空字符串过不了 pydantic 校验，
    # 会在 `load_settings()` 阶段就抛出一大段 validation error ——
    # 那条错误对用户没有任何指导意义（真正的修法是配一个域）。
    # 这个分支只在配置层放行空串时才走到，属于 defensive；但保持「空即未设置」的口径一致。
    if not (settings.MEMORY_NAMESPACE or "").strip():
        fatal(settings, "MEMORY_NAMESPACE 未设置——MCP server 必须由 host 通过环境变量注入 namespace")
        return 1

    log.info(
        "%s %s started, namespace=%s, log=%s",
        SERVER_NAME,
        SERVER_VERSION,
        settings.MEMORY_NAMESPACE,
        settings.LOG_FILE,
    )

    # 用图上的已有名字预热 jieba 词典。
    #
    # **必须在这里做，不能每次写入后做**：反哺会改变下一次的分词结果，
    # 而 `event_id` 的哈希里有 `entity_names` —— 同一句话写两次会得到
    # 两个不同的 id，一条记忆裂成两条。启动时灌一次就没有这个问题：
    # 同一个进程内词典固定，切分必然一致。
    from memory.services.remember import warm_up_dictionary

    warmed = warm_up_dictionary(settings.MEMORY_NAMESPACE, settings=settings)
    log.info("分词词典预热完成，新增 %d 个词", warmed)

    # 灌回已声明的姓氏（`这人姓种`）。jieba 未必认识生僻姓，但用户说过，
    # 判据要靠这个才放过 `种小明` 这类名字。
    from memory.services.surname_decl import load_into_labeler

    log.info("姓氏声明加载完成，新增 %d 个", load_into_labeler(settings))

    # 补上上次进程被杀时欠下的图写入。
    #
    # **这是 SIGKILL 之后唯一的补课机会**：关闭时的钩子（atexit / SIGTERM）
    # 在 kill -9、WSL 重启、taskkill /F、OOM 面前一次都不会执行。
    # 所以账要记在动手之前，补课要放在启动之时。
    #
    # 结果由 `startup_recover` 自己记日志，这里不重复打。
    from memory.services.maintenance import startup_recover

    startup_recover(settings.MEMORY_NAMESPACE, settings=settings)

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            log.warning("parse error: %s", exc)
            _error(None, JSONRPC_PARSE_ERROR, f"parse error: {exc}")
            continue
        if not isinstance(msg, dict):
            _error(None, JSONRPC_INVALID_REQUEST, "batch requests are not supported")
            continue
        handle_message(msg, settings)

    log.info("stdin closed, exiting")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
