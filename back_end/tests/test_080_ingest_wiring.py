"""spec 080 T6-f：把别名证据累积接进摄取链路。

## 为什么需要「接进摄取」

原来只能手动跑 `harness/infer_alias_from_reply.py`，数据躺在导出语料里。
接进摄取之后，**每次聊天的新消息都会自动累积证据**，不用再想起手动跑。

## 链路（每一环都可能丢字段）

```
导出语料 reply_to
  → load_turns 带进 turn            （seed_dingtalk）
  → IngestTurn 收下（extra=ignore 会丢）  （admin_http）
  → normalize_turn 保留（重建 dict 会丢）  （raw_quote）
  → put 落 raw_quote.msg_id/reply_to      （raw_quote）
  → 抽证据 + AliasReplyStore.record      （admin_http / commit）
```

任何一环丢了，引用信息就到不了推断层 —— 所以每一环都要测。

## 为什么不改 quote_id

`quote_id = sha256(namespace, source, session_id, ts, text)`。
引用是**派生标注**，不是身份。加进哈希会让同一句话因为「有没有被回复」
变成两条原文，直接破坏幂等。
"""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from memory.services.raw_quote import RawQuoteStore, normalize_turn  # noqa: E402


# ---------------------------------------------------------------- 落库


def test_put_accepts_msg_id_and_reply_to(tmp_path: Path) -> None:
    """`put` 要能存引用字段。"""
    store = RawQuoteStore(tmp_path / "t.db")
    ok = store.put(namespace="ns", quote_id="q1", text="甲：你好",
                   role="user", source="qq", ts="T1", session_id="s1",
                   msg_id="m1", reply_to="m0")
    assert ok is True


def test_reply_fields_persisted(tmp_path: Path) -> None:
    store = RawQuoteStore(tmp_path / "t.db")
    store.put(namespace="ns", quote_id="q1", text="甲：你好", role="user",
              source="qq", ts="T1", session_id="s1",
              msg_id="m1", reply_to="m0")
    import sqlite3

    con = sqlite3.connect(str(tmp_path / "t.db"))
    row = con.execute("SELECT msg_id, reply_to FROM raw_quote"
                      " WHERE quote_id='q1'").fetchone()
    con.close()
    assert row == ("m1", "m0")


def test_old_db_gets_new_columns(tmp_path: Path) -> None:
    """**旧库迁移**：已存在的 raw_quote 表要能补上两列。"""
    import sqlite3

    db = tmp_path / "old.db"
    con = sqlite3.connect(str(db))
    con.executescript("""
        CREATE TABLE raw_quote (
            namespace TEXT NOT NULL, quote_id TEXT NOT NULL,
            text TEXT NOT NULL, role TEXT NOT NULL, ts TEXT,
            source TEXT NOT NULL, session_id TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY (namespace, quote_id));
    """)
    con.commit()
    con.close()

    # 打开即迁移
    store = RawQuoteStore(db)
    store.put(namespace="ns", quote_id="q1", text="x", role="user",
              source="qq", msg_id="m1", reply_to="m0")

    con = sqlite3.connect(str(db))
    cols = {r[1] for r in con.execute("PRAGMA table_info(raw_quote)")}
    row = con.execute("SELECT msg_id, reply_to FROM raw_quote").fetchone()
    con.close()
    assert {"msg_id", "reply_to"} <= cols
    assert row == ("m1", "m0")


def test_quote_id_ignores_reply_fields(tmp_path: Path) -> None:
    """**同一句话带不带引用，都必须是同一个 quote_id**（幂等）。

    引用是派生标注，不能影响身份哈希。
    """
    from memory.services.raw_quote import quote_id_for

    args = dict(namespace="ns", source="qq", session_id="s1", ts="T1",
                text="甲：你好")
    a = quote_id_for(**args)
    b = quote_id_for(**args)
    assert a == b
    # 函数签名里没有引用参数 —— 想传也传不进去
    sig = inspect.signature(quote_id_for)
    assert "msg_id" not in sig.parameters
    assert "reply_to" not in sig.parameters


# ---------------------------------------------------------------- 规整层


def test_normalize_turn_keeps_reply_fields() -> None:
    """`normalize_turn` 重建 dict —— 引用字段必须保留。"""
    got = normalize_turn({
        "text": "甲：你好", "role": "user", "ts": "T1",
        "msg_id": "m1", "reply_to": "m0", "reply_summary": "球。今天",
    })
    assert got is not None
    assert got["msg_id"] == "m1"
    assert got["reply_to"] == "m0"
    assert got["reply_summary"] == "球。今天"


def test_normalize_turn_drops_empty_reply_fields() -> None:
    got = normalize_turn({"text": "甲：你好", "msg_id": "", "reply_to": None})
    assert got is not None
    assert "msg_id" not in got
    assert "reply_to" not in got


def test_normalize_turn_still_validates_text() -> None:
    """加字段不能放松原有校验。"""
    assert normalize_turn({"text": "   "}) is None
    assert normalize_turn({"text": "x", "role": "bogus"}) is None


# ---------------------------------------------------------------- HTTP 模型


def test_ingest_turn_model_keeps_fields() -> None:
    """`IngestTurn` 是 extra=ignore —— 不显式声明就会被静默丢掉。"""
    from memory.entrypoints.admin_http import IngestTurn

    turn = IngestTurn(text="甲：你好", msg_id="m1", reply_to="m0",
                      reply_summary="球。今天")
    dumped = turn.model_dump()
    assert dumped["msg_id"] == "m1"
    assert dumped["reply_to"] == "m0"
    assert dumped["reply_summary"] == "球。今天"


# ---------------------------------------------------------------- 链路源码


def test_seed_passes_reply_fields(tmp_path: Path) -> None:
    """`load_turns` 必须把语料里的引用字段带进 turn。"""
    import json

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "harness"))
    from seed_dingtalk import load_turns  # type: ignore[import-not-found]

    p = tmp_path / "c.json"
    p.write_text(json.dumps({
        "cid": "qq-g-1", "title": "t",
        "messages": [
            {"type": 1, "text": "甲：球。今天", "ts": "T1", "sender": "甲",
             "msg_id": "m1"},
            {"type": 1, "text": "乙：是这样的", "ts": "T2", "sender": "乙",
             "msg_id": "m2", "reply_to": "m1",
             "reply_summary": "甲：球。今天"},
        ],
    }, ensure_ascii=False))
    _cid, _title, turns = load_turns(p)
    assert turns[0]["msg_id"] == "m1"
    assert turns[1]["reply_to"] == "m1"
    assert turns[1]["reply_summary"] == "甲：球。今天"


def test_commit_accumulates_alias_evidence() -> None:
    """`commit.py` 里必须有累积调用（且包在 try 里）。"""
    from memory.services import commit

    src = inspect.getsource(commit)
    assert "_accumulate_alias_evidence(" in src
    assert "collect_mention_evidence" in src
    # 必须是增强项：异常不能冒出去
    assert "except Exception" in src


def test_ingest_endpoint_wires_reply_fields() -> None:
    """`/admin/ingest` 的原文落库与证据累积都要在。"""
    from memory.entrypoints import admin_http

    src = inspect.getsource(admin_http)
    assert "msg_id=turn.get(\"msg_id\")" in src
    assert "reply_to=turn.get(\"reply_to\")" in src
    assert "collect_mention_evidence" in src
