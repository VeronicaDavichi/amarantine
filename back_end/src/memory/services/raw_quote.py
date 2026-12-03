"""原文层：`raw_quote`（事实层原文）+ `ingest_job`（导入任务状态）。

两个表同库（`DATABASE_URL` 指向的 SQLite），与 `pending_task` / `recall_trace`
等派生表同口径。

**`raw_quote` 只增不改不删**：ADR A32 要求「软删事件卡后原文仍可读」，
所以这里连删除方法都不提供 —— 不给，比「给了但藏着」更难被误用。

**为什么不复用 `pending_task` 存导入任务**：`retry_pending()` 对**所有 kind**
都会 `write_event_node()` 重放。对话原文被当图写任务重放，会在图上刷出
一堆垃圾节点。省几行换来一个静默的破坏源，不值。
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from memory.config import Settings
from memory.services.importer import (
    assign_event_dates,
    assign_event_msg_times,
    relative_time_hint,
)

from memory.services.sqlite_conn import open_db
from memory.services.weaviate_store import WeaviateStore

logger = logging.getLogger("memory.raw_quote")

#: 任务状态机。`rejected` 是「整批被 do_not_store 拦下」，不是失败。
JOB_QUEUED = "queued"
JOB_RUNNING = "running"
JOB_DONE = "done"
JOB_REJECTED = "rejected"
JOB_FAILED = "failed"
JOB_STATES = (JOB_QUEUED, JOB_RUNNING, JOB_DONE, JOB_REJECTED, JOB_FAILED)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS raw_quote (
    namespace  TEXT NOT NULL,
    quote_id   TEXT NOT NULL,
    text       TEXT NOT NULL,
    role       TEXT NOT NULL,
    ts         TEXT,
    source     TEXT NOT NULL,
    session_id TEXT,
    -- 消息 id 与被引用消息 id（spec 080 T6-f）。
    -- `msg_id` 是**证据去重键**：同一句话重复记录不该算两次触发。
    -- `reply_to` 是「B 引用了 A 那条」的锚点，别名推断靠它。
    -- **两者都不参与 quote_id 哈希** —— 引用是派生标注，不是身份。
    msg_id     TEXT,
    reply_to   TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (namespace, quote_id)
);
CREATE INDEX IF NOT EXISTS idx_raw_quote_session
    ON raw_quote(namespace, session_id);

CREATE TABLE IF NOT EXISTS ingest_job (
    job_id         TEXT PRIMARY KEY,
    namespace      TEXT NOT NULL,
    dedupe_key     TEXT NOT NULL,
    status         TEXT NOT NULL,
    source         TEXT NOT NULL,
    session_id     TEXT,
    turns_total    INTEGER NOT NULL DEFAULT 0,
    turns_skipped  INTEGER NOT NULL DEFAULT 0,
    events_created INTEGER NOT NULL DEFAULT 0,
    dropped_events INTEGER NOT NULL DEFAULT 0,
    split_rounds   INTEGER NOT NULL DEFAULT 1,
    error          TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_ingest_job_dedupe
    ON ingest_job(namespace, dedupe_key);
"""

#: 后续版本加的列。`CREATE TABLE IF NOT EXISTS` 对**已存在**的表是空操作，
#: 所以老库必须靠 `ALTER TABLE` 补齐 —— 否则升级后第一次写入就报 no such column。
#: 加列只允许「带默认值的 NOT NULL」或可空列，不能让老行变非法。
_ADDED_COLUMNS: tuple[tuple[str, str], ...] = (
    # spec 036：切分超限时丢了几条（0 = 一条没丢）
    ("dropped_events", "INTEGER NOT NULL DEFAULT 0"),
    # spec 036：切分用掉了几轮二分（1 = 没二分）
    ("split_rounds", "INTEGER NOT NULL DEFAULT 1"),
)


def _ensure_added_columns(conn: sqlite3.Connection) -> None:
    """给老库补列（幂等）。"""
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(ingest_job)")}
    for name, ddl in _ADDED_COLUMNS:
        if name not in existing:
            conn.execute(f"ALTER TABLE ingest_job ADD COLUMN {name} {ddl}")
            logger.info("ingest_job 补列 %s %s", name, ddl)


#: `back_end/` 目录（raw_quote.py → services → memory → src → back_end）
BACK_END_DIR = Path(__file__).resolve().parents[3]


def db_path_from_settings(settings: Settings) -> Path:
    """从 `DATABASE_URL` 推出 SQLite 文件路径（与 pending_task 同口径）。

    **相对路径按 `back_end/` 解析，不按当前工作目录**。

    踩过：`.env` 写的是 `sqlite:///./data/memory.db`，从仓库根跑脚本时
    被解析成 `<repo>/data/memory.db` —— 文件不存在，SQLite 就**静默建了个空库**，
    表现为「原文一条都查不到 / 闸把 100% 挡掉」，而且不报错。
    """
    url = settings.DATABASE_URL
    if not url.startswith("sqlite"):
        raise ValueError(f"raw_quote 目前只支持 SQLite：{url}")
    raw = url.split("///", 1)[-1]
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = BACK_END_DIR / path
    return path.resolve()


def _now_iso(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()


#: 允许的 turn role。白名单而不是自由字符串：`role` 会原样回给调用方，
#: 让任意值进来等于给了一个不受控的字段。
ALLOWED_ROLES = ("user", "assistant", "system", "tool")


def quote_id_for(
    *,
    namespace: str,
    source: str,
    session_id: str | None,
    ts: str | None,
    text: str,
    identity_suffix: str | None = None,
) -> str:
    """给一条原始消息算稳定 id：`msg_` + sha256(...)[:16]。

    含 `namespace`：同一段对话导入两个域要各自可查、不互相覆盖。
    含 `text`：内容变了就是新 quote —— 事实层不可变，改了就该是新东西。

    稳定是幂等的基础：同一 turn 重复导入落到同一个 id，
    `INSERT OR IGNORE` 就天然去重，不需要额外的「已导入」判断。

    Args:
        identity_suffix: 额外的身份成分，**参与哈希但不进 `text`**（spec 056 修复）。
            图片消息要传图片指纹 —— 否则 `text` 是视觉模型概括出来的，
            而概括每次措辞不同 → id 每次都变 → **同一条消息反复入库**。

            身份应该由「输入是什么」决定（用户原话 + 图片指纹），
            而不是「我把它概括成了什么」。照片的 id 由照片本身算，
            不由识别结果算。
    """
    canonical = "\x1f".join(
        [
            namespace,
            source or "",
            session_id or "",
            (ts or "").strip(),
            text or "",
            (identity_suffix or "").strip(),
        ]
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return "msg_" + digest


@dataclass(frozen=True)
class RawQuote:
    namespace: str
    quote_id: str
    text: str
    role: str
    ts: str | None
    source: str
    session_id: str | None
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "quote_id": self.quote_id,
            "text": self.text,
            "role": self.role,
            "ts": self.ts,
            "source": self.source,
            "session_id": self.session_id,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class IngestJob:
    job_id: str
    namespace: str
    dedupe_key: str
    status: str
    source: str
    session_id: str | None
    turns_total: int
    turns_skipped: int
    events_created: int
    error: str | None
    created_at: str
    updated_at: str
    #: spec 036：切分超限丢掉的条数（0 = 一条没丢）
    dropped_events: int = 0
    #: spec 036：切分用掉的二分轮次（1 = 没二分）
    split_rounds: int = 1
    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "events_created": self.events_created,
            "turns_total": self.turns_total,
            "turns_skipped": self.turns_skipped,
            "dropped_events": self.dropped_events,
            "split_rounds": self.split_rounds,
            "source": self.source,
            "session_id": self.session_id,
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class IngestOutcome:
    """一次后台导入的结果（只用于内部汇报与测试断言）。"""

    job_id: str
    events_created: int = 0
    turns_skipped: int = 0
    #: spec 036：切分超限丢掉的条数（0 = 一条没丢）
    dropped_events: int = 0
    #: spec 036：切分用掉的二分轮次（1 = 没二分）
    split_rounds: int = 1
    #: spec 046 A3：模型给的 source_indices 全部越界 → 不建卡的条数
    out_of_range: int = 0
    errors: list[str] = field(default_factory=list)


class RawQuoteStore:
    """事实层原文。只增不改不删。"""

    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = open_db(self._db_path)  # spec 024：并发参数由 DB_BUSY_TIMEOUT_MS 决定
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
            # **旧库补列**：`CREATE TABLE IF NOT EXISTS` 不会给已存在的表加列。
            cols = {r[1] for r in conn.execute("PRAGMA table_info(raw_quote)")}
            for col in ("msg_id", "reply_to"):
                if col not in cols:
                    conn.execute(f"ALTER TABLE raw_quote ADD COLUMN {col} TEXT")

    def put(
        self,
        *,
        namespace: str,
        quote_id: str,
        text: str,
        role: str,
        source: str,
        ts: str | None = None,
        session_id: str | None = None,
        #: 来源消息 id（QQ 的 msgId）。别名证据的去重键。
        msg_id: str | None = None,
        #: 被引用的消息 id —— 「B 回了 A 那条」的锚点（spec 080）。
        reply_to: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """写一条原文。返回 True 表示**新插入**，False 表示已存在。

        `INSERT OR IGNORE`：同 `quote_id` 不覆盖。事实层不可变 ——
        哪怕调用方重传了不同文本（id 由 hash 决定，文本变了 id 也会变），
        这里也不该悄悄改掉已有记录。
        """
        if role not in ALLOWED_ROLES:
            raise ValueError(f"role 必须是 {ALLOWED_ROLES} 之一，收到 {role!r}")
        if not text or not text.strip():
            raise ValueError("text 不能为空")
        moment = _now_iso(now)
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO raw_quote"
                " (namespace, quote_id, text, role, ts, source, session_id,"
                "  msg_id, reply_to, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    namespace,
                    quote_id,
                    text,
                    role,
                    ts,
                    source,
                    session_id,
                    msg_id,
                    reply_to,
                    moment,
                ),
            )
            return cur.rowcount > 0

    def get(self, namespace: str, quote_id: str) -> RawQuote | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM raw_quote WHERE namespace = ? AND quote_id = ?",
                (namespace, quote_id),
            ).fetchone()
        return _row_to_quote(row) if row is not None else None

    def text_map(self, namespace: str, quote_ids: list[str]) -> dict[str, str]:
        """一次查询返回 `{quote_id: text}`（查不到的 id 不在结果里）。

        与 `texts_for` 的区别：那个按**传入顺序**返回、跳过缺失项，
        调用方得自己对齐；这里直接给映射，组材料时不用猜。
        """
        ids = [q for q in dict.fromkeys(quote_ids or []) if q]
        if not ids:
            return {}
        placeholders = ",".join("?" * len(ids))
        con = self._connect()
        try:
            rows = con.execute(
                f"SELECT quote_id, text FROM raw_quote "
                f"WHERE namespace=? AND quote_id IN ({placeholders})",
                (namespace, *ids),
            ).fetchall()
        finally:
            con.close()
        return {r["quote_id"]: (r["text"] or "") for r in rows}

    def times_for(
        self, namespace: str, quote_ids: list[str]
    ) -> list[datetime]:
        """取这批原文的**时间戳**（秒精度，升序）。

        spec 073：事件的时间区间 = 这批原文 ts 的 min..max。
        `date_start` 只有日粒度，同日事件无法区分 —— 秒精度才对得上
        「a 的 when 是 b 的子集」这个判据。

        Returns:
            解析失败的时间戳被跳过（不阻断）；全部失败返回空列表。
        """
        ids = [str(q) for q in (quote_ids or []) if q]
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        sql = (
            f"SELECT ts FROM raw_quote WHERE namespace = ? "
            f"AND quote_id IN ({marks}) AND ts IS NOT NULL AND ts <> ''"
        )
        out: list[datetime] = []
        with self._connect() as con:
            for (raw,) in con.execute(sql, [namespace, *ids]):
                got = _parse_ts(raw)
                if got is not None:
                    out.append(got)
        out.sort()
        return out

    def texts_for(self, namespace: str, quote_ids: list[str]) -> list[str]:
        """按给定顺序取原文文本（**一次查询**，不要循环调 `get`）。

        spec 051 的材料组装要按卡的 `raw_quote_ids` 批量取；
        N+1 在 30 条/卡 × 5 卡 = 150 次查询时是致命的。
        查不到的 id 直接跳过（不返回占位符，调用方不该看到假的空串）。
        """
        ids = [q for q in (quote_ids or []) if q]
        if not ids:
            return []
        placeholders = ",".join("?" * len(ids))
        con = self._connect()
        try:
            rows = con.execute(
                f"SELECT quote_id, text FROM raw_quote "
                f"WHERE namespace=? AND quote_id IN ({placeholders})",
                (namespace, *ids),
            ).fetchall()
        finally:
            con.close()
        found = {r["quote_id"]: (r["text"] or "") for r in rows}
        return [found[q] for q in ids if q in found]

    def count(self, namespace: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM raw_quote WHERE namespace = ?",
                (namespace,),
            ).fetchone()
        return int(row["n"]) if row is not None else 0

    def recent_for_session(
        self,
        namespace: str,
        session_id: str,
        *,
        before_ts: str | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        """同会话更早的原文（spec 046 的回溯来源）。

        按 ts 倒序取最近 `limit` 条，再翻回时间正序（提示词里要从旧到新）。
        `before_ts` 排除本次批次自己的消息 —— 否则会拿未来当上文。
        """
        # **按 (ts, text) 去重**（spec 079）。
        #
        # 反复摄取（不同 source / 不同会话名）会让同一条消息存多行，
        # 各带不同 `quote_id`。这些行**每一行都被某张卡引用**，
        # 删了会让卡片 `raw_quote_ids` 悬空 —— 所以只能查询时去重。
        #
        # 去重键用 `(ts, text)` 而不是 `text`：同一句话在不同时间说两次
        # 是真实重复（刷屏），不该合并；只有 (ts, text) 全同才是多副本。
        #
        # **多取一些再截断**：去重后条数会变少，先按 limit 取会因为
        # 重复行占位而拿不够。多取 4 倍作为补偿。
        sql = "SELECT text, ts FROM raw_quote WHERE namespace = ? AND session_id = ?"
        args: list[Any] = [namespace, session_id]
        if before_ts:
            sql += " AND ts < ?"
            args.append(before_ts)
        sql += " ORDER BY ts DESC LIMIT ?"
        args.append(int(limit) * 4)
        with self._connect() as conn:
            rows = [dict(r) for r in conn.execute(sql, args)]

        seen: set[tuple[Any, Any]] = set()
        deduped: list[dict[str, Any]] = []
        for r in rows:
            key = (r.get("ts"), r.get("text"))
            if key in seen:
                continue
            seen.add(key)
            deduped.append(r)
            if len(deduped) >= int(limit):
                break
        deduped.reverse()
        return deduped


def _row_to_quote(row: sqlite3.Row) -> RawQuote:
    return RawQuote(
        namespace=row["namespace"],
        quote_id=row["quote_id"],
        text=row["text"],
        role=row["role"],
        ts=row["ts"],
        source=row["source"],
        session_id=row["session_id"],
        created_at=row["created_at"],
    )


class IngestJobStore:
    """导入任务状态。`UNIQUE(namespace, dedupe_key)` 是幂等的落点。"""

    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = open_db(self._db_path)  # spec 024：并发参数由 DB_BUSY_TIMEOUT_MS 决定
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
            _ensure_added_columns(conn)

    def find_by_dedupe(self, namespace: str, dedupe_key: str) -> IngestJob | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM ingest_job WHERE namespace = ? AND dedupe_key = ?",
                (namespace, dedupe_key),
            ).fetchone()
        return _row_to_job(row) if row is not None else None

    def create(
        self,
        *,
        namespace: str,
        dedupe_key: str,
        source: str,
        session_id: str | None,
        turns_total: int,
        turns_skipped: int = 0,
        status: str = JOB_QUEUED,
        error: str | None = None,
        now: datetime | None = None,
    ) -> IngestJob:
        """建任务。同 `dedupe_key` 已存在时**返回已有那条**，不新建。

        唯一索引兜底并发：两个请求同时冲进来，另一个会拿到
        `IntegrityError`，这里重查一次把它变成「返回已有 job」，
        而不是把异常抛给调用方。
        """
        if status not in JOB_STATES:
            raise ValueError(f"status 必须是 {JOB_STATES} 之一")
        moment = _now_iso(now)
        job_id = "job_" + hashlib.sha256(
            f"{namespace}\x1f{dedupe_key}".encode("utf-8")
        ).hexdigest()[:16]
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO ingest_job"
                    " (job_id, namespace, dedupe_key, status, source, session_id,"
                    "  turns_total, turns_skipped, events_created, error,"
                    "  created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
                    (
                        job_id,
                        namespace,
                        dedupe_key,
                        status,
                        source,
                        session_id,
                        turns_total,
                        turns_skipped,
                        error,
                        moment,
                        moment,
                    ),
                )
        except sqlite3.IntegrityError:
            existing = self.find_by_dedupe(namespace, dedupe_key)
            if existing is None:  # 唯一索引冲突但查不到，只可能是别的问题
                raise
            return existing
        got = self.get(job_id)
        if got is None:  # 理论上不可能
            raise RuntimeError(f"刚写入的任务读不回来: {job_id}")
        return got

    def get(self, job_id: str) -> IngestJob | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM ingest_job WHERE job_id = ?", (job_id,)
            ).fetchone()
        return _row_to_job(row) if row is not None else None

    def set_status(
        self,
        job_id: str,
        *,
        status: str,
        events_created: int | None = None,
        turns_skipped: int | None = None,
        dropped_events: int | None = None,
        split_rounds: int | None = None,
        error: str | None = None,
        now: datetime | None = None,
    ) -> None:
        """更新状态。`error=None` 表示**不改** error（用显式清空代替不了，
        但保留旧错误比误清更有用 —— 失败过一次的记录不该因为后续成功就消失）。
        """
        if status not in JOB_STATES:
            raise ValueError(f"status 必须是 {JOB_STATES} 之一")
        sets = ["status = ?", "updated_at = ?"]
        args: list[Any] = [status, _now_iso(now)]
        if events_created is not None:
            sets.append("events_created = ?")
            args.append(events_created)
        if turns_skipped is not None:
            sets.append("turns_skipped = ?")
            args.append(turns_skipped)
        # spec 036：两个观测字段也要能落库，否则「丢了几条」只活在日志里
        if dropped_events is not None:
            sets.append("dropped_events = ?")
            args.append(dropped_events)
        if split_rounds is not None:
            sets.append("split_rounds = ?")
            args.append(split_rounds)
        if error is not None:
            sets.append("error = ?")
            args.append(error)
        args.append(job_id)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE ingest_job SET {', '.join(sets)} WHERE job_id = ?", args
            )


def _row_to_job(row: sqlite3.Row) -> IngestJob:
    keys = row.keys()
    return IngestJob(
        job_id=row["job_id"],
        namespace=row["namespace"],
        dedupe_key=row["dedupe_key"],
        status=row["status"],
        source=row["source"],
        session_id=row["session_id"],
        turns_total=row["turns_total"],
        turns_skipped=row["turns_skipped"],
        events_created=row["events_created"],
        error=row["error"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        # 兜底：万一拿到的是迁移前的库（没走 `_ensure_added_columns`），
        # 也按「没丢、没二分」读，而不是让整个 GET 500。
        dropped_events=int(row["dropped_events"]) if "dropped_events" in keys else 0,
        split_rounds=int(row["split_rounds"]) if "split_rounds" in keys else 1,
    )


# ---------------------------------------------------------------- 导入编排


def normalize_turn(raw: Any) -> dict[str, Any] | None:
    """校验并规整一个 turn。非法返回 None（由调用方计入 skipped）。

    `do_not_store` 不在这里处理 —— 它决定「要不要产卡」，
    是编排层的事，规整层只负责字段形状。
    """
    if not isinstance(raw, dict):
        return None
    text = raw.get("text")
    role = raw.get("role") or "user"
    if not isinstance(text, str) or not text.strip():
        return None
    if role not in ALLOWED_ROLES:
        return None
    ts = raw.get("ts")
    out: dict[str, Any] = {
        "text": text,
        "role": role,
        "ts": ts if isinstance(ts, str) and ts.strip() else None,
        "do_not_store": bool(raw.get("do_not_store", False)),
    }
    # **引用信息必须透传**（spec 080 T6-f）：规整层若把它们丢掉，
    # 别名推断就永远拿不到「B 引用了 A 那条」这个锚点。
    for key in ("msg_id", "reply_to", "reply_summary"):
        val = raw.get(key)
        if isinstance(val, str) and val.strip():
            out[key] = val.strip()
    return out


#: embedding 服务的单条上限是 8192 token；中文约 1 字 ≈ 1 token，
#: 留足余量按 4000 字符切。超过这个长度的「一张卡」一定是 LLM 切分降级
#: 成整段了（实测 10334 token 被 413 拒掉）。
MAX_CARD_CHARS = 4000


#: 过度切分阈值：产出事件数 > 输入条数 × 这个倍数就告警。
#:
#: 实测（QQ 语料）：30 条短消息被切成 141 个事件（80 入库 + 61 丢弃）。
#: 这不是 036 的「丢尾部」，而是模型把每条消息都拆碎了 —— 卡太小、
#: 召回价值低，还会把 embedding 和 LLM 预算吃光。
OVERSPLIT_RATIO = 3


def _split_long_parts(parts: list[str], *, limit: int = MAX_CARD_CHARS) -> list[str]:
    """把超长事件按**行**再切，避免 embedding 413。

    优先按换行切（语料是 `role: text` 一行一条），单行仍超长时硬切。
    切出来的每段都是独立事件，时间继承仍然按 4-gram 匹配各自源消息。
    """
    out: list[str] = []
    for part in parts:
        text = (part or "").strip()
        if not text:
            continue
        if len(text) <= limit:
            out.append(text)
            continue
        buf: list[str] = []
        size = 0
        for line in text.split("\n"):
            piece = line.strip()
            if not piece:
                continue
            while len(piece) > limit:
                out.append(piece[:limit])
                piece = piece[limit:]
            if size + len(piece) + 1 > limit and buf:
                out.append("\n".join(buf))
                buf, size = [], 0
            buf.append(piece)
            size += len(piece) + 1
        if buf:
            out.append("\n".join(buf))
    return out or [p for p in parts if (p or "").strip()]


#: 建卡时带多少条会话上文（spec 046）
CONTEXT_TURNS = 30
#: 模型说「不够」时回溯的上限
MAX_CONTEXT_TURNS = 120




def _recent_cards(
    namespace: str,
    session_id: str | None,
    settings: Settings,
    *,
    limit: int = 8,
) -> list[dict[str, Any]]:
    """取同会话最近的已有卡（event_id + summary），供 `merge_into` 判断。

    **为什么要传**：第一版提示词只说「如果与【已有卡片】是同一件事」，
    却没把卡片内容给模型 —— 它无从知道 event_id，`merge_into` 永远是 null。
    这是 spec 046 A5 之前「真库不稳定触发」的真正原因。

    失败返回空表：图/向量库不可用时归并降级，不影响建卡。
    """
    if not session_id:
        return []
    try:
        store = WeaviateStore(settings)
        try:
            rows = store.list_all(namespace, limit=200)
        finally:
            close = getattr(store, "close", None)
            if callable(close):
                close()
        mine = [r for r in rows if str(r.get("session_id") or "") == session_id]
        mine.sort(key=lambda r: str(r.get("date_start") or ""), reverse=True)
        return [
            {"event_id": r.get("event_id"), "summary": r.get("summary")}
            for r in mine[:limit] if r.get("event_id")
        ]
    except Exception as exc:  # noqa: BLE001 - 归并降级，不影响建卡
        logger.warning("取已有卡失败（归并降级）: %s", exc)
        return []


def _min_ts(turns: list[dict[str, Any]]) -> str | None:
    """本批最早消息时间（作为「上文」的截止点，避免拿未来当上文）。"""
    stamps = [t.get("ts") for t in turns if t.get("ts")]
    return min(stamps) if stamps else None


def _detail_level_for(namespace: str, texts: list[str], settings) -> str:
    """这一批原文涉及的最高关注度 → 摘要详略档位（spec 053 第①层）。

    ## 为什么用原文提实体

    循环依赖：摘要 → 提实体 → 查 attention → 改摘要长度。
    原文里出现「小张」就够匹配，不必等摘要。

    ## 为什么任何失败都退回低档

    attention 是增强项。查表失败（表不存在 / SQLite 锁）就退回 brief ——
    与没有这个特性时行为完全一致。**写卡是主路径，不能被它拖垮。**

    Returns:
        `"brief"` / `"normal"` / `"rich"`
    """
    try:
        from memory.services.entity_attention import (
            AttentionStore,
            detail_level as _to_level,
        )
        from memory.services.labeler import extract_entities

        names: list[str] = []
        for text in texts:
            for ent in extract_entities(text or ""):
                name = getattr(ent, "name", None) or str(ent)
                if name:
                    names.append(name)
        if not names:
            return "brief"
        store = AttentionStore(db_path_from_settings(settings))
        return _to_level(store.max_attention(namespace, names))
    except Exception as exc:  # noqa: BLE001 - 增强项，绝不阻断写卡
        logger.debug("取 attention 档位失败（退回 brief）: %s", exc)
        return "brief"


def quotes_for_event(
    event: object,
    quote_ids: list[str],
    turns_count: int,
) -> list[str]:
    """这张卡该挂哪些原文（按 `source_indices`，不是整批）。

    ## 为什么必须按事件映射

    30 条是**滑动窗口**，一个窗口里通常有多个「事项」。切分器把它们拆成
    若干事件，每个事件有自己的 `source_indices`（1-based，指向本批 turns）。

    原来的实现是 `raw_quote_ids=list(quote_ids)` —— 整批 30 条挂到**每张**卡上。
    实测后果（2026-11-27）：

    - 每卡原文条数 P50 = P90 = max = **30**（一窗切 ~14 卡，每卡本该 2-3 条）
    - 90% 的原话与卡片摘要零内容交集（摘要只写一个话题，窗口里却有多个）
    - 卡级向量把 30 条混成一条 → 语义被稀释（纯向量 hit@5 0.400）
    - 「每原文一向量」也救不了：同卡其余原文根本不相关（hit@5 0.267）

    ## 兜底

    模型没给 `source_indices` 时**退回整批**（保持旧行为）。
    宁可多挂，也不能让卡失去溯源 —— 原文是事实层，卡挂丢了就查不回去。
    """
    indices = getattr(event, "source_indices", None) or []
    picked: list[str] = []
    for i in indices:
        try:
            idx = int(i)
        except (TypeError, ValueError):
            continue
        # source_indices 是 1-based，且必须落在本批范围内
        if 1 <= idx <= min(turns_count, len(quote_ids)):
            qid = quote_ids[idx - 1]
            if qid and qid not in picked:
                picked.append(qid)
    return picked or list(quote_ids)


def _event_time(event: Any, turns: list[dict[str, Any]], fallback: str | None):
    """事件时间：优先用 source_indices 指向消息的最早 ts，其次 4-gram 兜底。"""
    indices = [i for i in (event.source_indices or []) if 1 <= i <= len(turns)]
    if indices:
        stamps = [turns[i - 1].get("ts") for i in indices if turns[i - 1].get("ts")]
        if stamps:
            return _parse_ts(min(stamps))
    return _parse_ts(fallback)


def _parse_ts(value: str | None) -> datetime | None:
    """把语料里的 `YYYY-MM-DD HH:MM:SS` 解析成**带时区**的 datetime。

    聊天记录里的时间都是本地时间（`+08:00`）。必须带时区 —— Weaviate 的
    date 属性只收 RFC3339，裸 datetime 会被 422 拒掉（实测报错：
    `invalid date property 'msg_time' ... requires a string with a RFC3339`）。
    """
    if not value:
        return None
    text = value.strip()
    # ISO 8601：`2026-04-25T11:12:05Z` / `+08:00` / 带小数秒 —— QQ 语料就是这个
    iso = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(iso)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone(timedelta(hours=8)))
        return parsed
    except ValueError:
        pass
    local = timezone(timedelta(hours=8))
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=local)
        except ValueError:
            continue
    return None


def run_ingest(
    *,
    job_id: str,
    namespace: str,
    session_id: str | None = None,
    turns: list[dict[str, Any]],
    quote_ids: list[str],
    settings: Settings,
    raw_store: RawQuoteStore | None = None,
    job_store: IngestJobStore | None = None,
    #: 这一批的关注度 0–1（spec 053 补充）。
    #:
    #: 传了就直接用它决定摘要详略，**不查关注度表** —— 调用方比表更权威
    #: （用户当场说「这次的事多记点」）。不传则退回查表的老行为。
    attention: float | None = None,
) -> IngestOutcome:
    """后台把一批 turn 变成事件卡。

    **单条失败不整批 failed**：200 条里第 50 条超时，不该让前 49 条白干。
    只有「连切分都做不了」这种批级故障才置 failed。

    切分用 `split_all()`（spec 036）：超上限会二分而不是丢尾部。
    它自己会把失败降级成 `[整段文本]`，所以这里不需要 try 包切分 ——
    但它也可能因为配置缺失直接抛，那种才是批级故障。
    """
    from memory.services.llm_split import split_all
    from memory.services.remember import remember_event

    raw_store = raw_store or RawQuoteStore(db_path_from_settings(settings))
    job_store = job_store or IngestJobStore(db_path_from_settings(settings))
    job_store.set_status(job_id, status=JOB_RUNNING)

    outcome = IngestOutcome(job_id=job_id)
    usable = [t for t in turns if not t.get("do_not_store")]
    outcome.turns_skipped = len(turns) - len(usable)

    if not usable:
        # 防御性：入口已经拦过全批 do_not_store，这里再兜一层
        job_store.set_status(
            job_id,
            status=JOB_REJECTED,
            events_created=0,
            turns_skipped=outcome.turns_skipped,
            error="do_not_store",
        )
        return outcome

    # spec 046：有会话 id 时带上下文切分（指代回溯）；否则保留 036 的二分切分。
    #
    # 为什么保留老路径：`/admin/ingest` 之外还有调用方（批量脚本/测试）不传
    # session_id，它们仍需要 036 的「二分不丢事件」保证。
    from memory.services.llm_split import (
        SourcedEvent,
        split_all,
        split_with_sources,
    )

    # spec 053 第①层：这批原文涉及的最高关注度决定摘要写多细。
    # 用原文提实体（不等摘要），失败退回 brief（与无此特性时一致）。
    if attention is not None:
        # 调用方显式给了关注度 → 直接换算档位，不查表。
        from memory.services.entity_attention import detail_level as _to_level

        _level = _to_level(float(attention))
        logger.info("ingest 用调用方给的关注度 %.2f → 档位 %s",
                    float(attention), _level)
    else:
        _level = _detail_level_for(
            namespace, [str(t.get("text") or "") for t in usable], settings)

    rounds, dropped = 1, 0
    if session_id:
        try:
            batch_min_ts = _min_ts(usable)
            context = raw_store.recent_for_session(
                namespace, session_id, before_ts=batch_min_ts, limit=CONTEXT_TURNS
            )
            existing = _recent_cards(namespace, session_id, settings)
            events = split_with_sources(
                context, usable, settings, existing=existing,
                detail_level=_level)
            if any(e.needs_more_context for e in events):
                context = raw_store.recent_for_session(
                    namespace, session_id, before_ts=batch_min_ts,
                    limit=MAX_CONTEXT_TURNS,
                )
                existing = _recent_cards(namespace, session_id, settings)
                events = split_with_sources(
                    context, usable, settings, existing=existing,
                    detail_level=_level)
        except Exception as exc:  # noqa: BLE001
            outcome.errors.append(f"{type(exc).__name__}: {exc}")
            job_store.set_status(
                job_id, status=JOB_FAILED,
                turns_skipped=outcome.turns_skipped, error=f"切分失败: {exc}",
            )
            logger.warning("ingest 切分失败 %s: %s", job_id, exc)
            return outcome
    else:
        joined = "\n".join(f'{t["role"]}: {t["text"]}' for t in usable)
        try:
            split = split_all(joined, settings, detail_level=_level)
        except Exception as exc:  # noqa: BLE001 - 批级故障才把整批标 failed
            outcome.errors.append(f"{type(exc).__name__}: {exc}")
            job_store.set_status(
                job_id, status=JOB_FAILED,
                turns_skipped=outcome.turns_skipped, error=f"切分失败: {exc}",
            )
            logger.warning("ingest 切分失败 %s: %s", job_id, exc)
            return outcome
        events = [
            SourcedEvent(summary=p) for p in _split_long_parts(split.parts)
        ]
        rounds, dropped = split.rounds, split.dropped

    outcome.split_rounds = rounds
    outcome.dropped_events = dropped
    if dropped:
        logger.warning(
            "ingest 切分丢弃事件 | job=%s kept=%d dropped=%d rounds=%d",
            job_id, len(events), dropped, rounds,
        )

    # spec 046 A3：索引**全越界**的事件不建卡（模型搞混了范围）。
    # 只丢「给了索引但一个都不合法」的；没给索引的仍走 4-gram 兜底。
    bad_source = [e for e in events if getattr(e, "invalid_source", False)]
    outcome.out_of_range = len(bad_source)
    if bad_source:
        logger.warning(
            "ingest 索引越界不建卡 | job=%s n=%d 例=%s",
            job_id, len(bad_source), [e.summary[:20] for e in bad_source[:3]],
        )
        events = [e for e in events if not getattr(e, "invalid_source", False)]

    # 兜底时间：模型没给 source_indices 时，仍用 4-gram 匹配（spec 040 的老办法）
    fallback_dates = assign_event_dates([e.summary for e in events], usable)
    summaries = [e.summary for e in events]

    # 过度切分告警：产出远多于输入（QQ 短消息实测 30 条 → 141 事件）
    if usable and len(summaries) > max(10, OVERSPLIT_RATIO * len(usable)):
        msg = (
            f"切分过度: {len(usable)} 条输入 → {len(summaries)} 个事件"
            f"（阈值 {OVERSPLIT_RATIO}x）"
        )
        logger.warning("ingest %s | job=%s", msg, job_id)
        outcome.errors.append(msg)

    # spec 066：批量判情绪（一次 LLM 调用给整批，**不逐条**）
    #
    # 位置必须在循环之前 —— `remember_event` 的 guards 在第 3 步就要用
    # emotion，而它的 LLM 打标在第 4 步，顺序冲突。为不动那段核心流程，
    # 改成「调用方先批量判、再逐条传」。
    #
    # **失败全 0**：情绪是 importance 的加成项，拿不到就是不加成，
    # 与现状（全是 0）一致，不影响写卡。
    emotions: list[float] = []
    try:
        from memory.services.llm_labeler import label_emotions_batch

        emotions = label_emotions_batch([e.summary for e in events], settings)
    except Exception as exc:  # noqa: BLE001 - 旁路信号，失败按 0
        logger.debug("批量判情绪失败（按 0）: %s", exc)

    # spec 069 A：从原文前缀解析说话人。
    #
    # **为什么在写卡前一次性算好**：每张卡要挂哪些原文由 `quotes_for_event`
    # 决定（spec 055），所以要知道「quote_id → speaker」才能给卡注入正确的
    # 那几个人。放在循环里逐条查是 N 次 SQLite 读。
    #
    # 失败不阻断：解析不到说话人就退回老行为（只有 jieba 抽的实体）。
    speaker_of: dict[str, str] = {}
    try:
        from memory.core.speaker import parse_speaker

        texts = raw_store.text_map(namespace, quote_ids)
        for qid in quote_ids:
            name = parse_speaker(texts.get(qid, ""))
            if name:
                speaker_of[qid] = name
    except Exception as exc:  # noqa: BLE001 - 增强项，失败退回老行为
        logger.debug("解析说话人失败（忽略）: %s", exc)

    created_ids: list[str] = []
    for idx, event in enumerate(events):
        try:
            msg_time = _event_time(event, usable, fallback_dates[idx])
            # spec 069 A：这张卡挂的原文涉及哪些说话人 → 直接注入 person 实体
            _quotes = quotes_for_event(event, quote_ids, len(usable))
            _speakers = list(dict.fromkeys(
                speaker_of[q] for q in _quotes if q in speaker_of))
            result = remember_event(
                namespace=namespace,
                summary=event.summary,
                date_hint=relative_time_hint(event.summary),
                msg_time=msg_time,
                session_id=session_id,
                resolves=[event.merge_into] if event.merge_into else None,
                settings=settings,
                # 只挂这张卡自己的原文（spec 055）。整批挂会让每卡 30 条、
                # 话题混在一起，摘要/向量/BM25 三条路全被稀释。
                raw_quote_ids=_quotes,
                # spec 066：情绪强度进 importance 的加成项
                # （importance = 0.5 + EMOTION_BOOST × emotion）。
                # 注意这是**观察**（这段话有多激动），不是「这件事多重要」——
                # ADR 怀疑的是后者。
                # spec 065 复核：打标失败（`label_emotions_batch` 返回 `[]`）
                # → 传 `None`（未知），**不要伪装成 0.0**。
                # `0.0` 是「平静」这个断言，失败是「不知道」。
                emotion_intensity=(
                    emotions[idx] if idx < len(emotions) else None
                ),
                speakers=_speakers,
            )
            outcome.events_created += 1
            if getattr(result, "event_id", None):
                created_ids.append(result.event_id)
        except Exception as exc:  # noqa: BLE001 - 单条失败只跳过
            # **不**把它计进 `turns_skipped`：那一栏记的是「被 do_not_store
            # 拦下的 turn 数」，写卡失败是「摘要没变成卡」，两码事。
            outcome.errors.append(f"第 {idx + 1} 条: {type(exc).__name__}: {exc}")
            logger.warning("ingest 单条写卡失败 %s #%d: %s", job_id, idx + 1, exc)

    # spec 051：给刚建的卡写原文分词（开关关闭时什么都不做）
    if created_ids:
        from memory.services import raw_text_index

        raw_text_index.index_cards(
            namespace=namespace,
            event_ids=created_ids,
            quote_ids=list(quote_ids),
            settings=settings,
            raw_store=raw_store,
        )

    final = JOB_DONE if outcome.events_created > 0 else JOB_FAILED
    job_store.set_status(
        job_id,
        status=final,
        events_created=outcome.events_created,
        turns_skipped=outcome.turns_skipped,
        dropped_events=outcome.dropped_events,
        split_rounds=outcome.split_rounds,
        error="; ".join(outcome.errors[:3]) if outcome.errors else None,
    )
    return outcome
