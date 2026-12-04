"""spec 068 复核修复的回归测试。

## 抓到的两个真缺口

1. **`trigger` 不落库** —— HTTP 层只写日志。调用方若没把它放进
   `context`，那条真实消息就**永久丢了**（事实层缺口，不可恢复）。
2. **`conclusion` / `unresolved` 静默丢弃** —— `EventCard` 有这两个字段、
   `_BACKFILL_FIELDS` 也认，但 `remember_event` 从来没接过。
   典型的「组件在、接线没接」（与 spec 057 / 062 / 065 同一类）。

## 为什么单独一个文件

原 `test_068_commit.py` 由子代理写的 26 条覆盖接口主路径，
本文件只锁这两个修复 + 两个锚点边界。

## 测试自身的坑（踩过）

`db_path_from_settings(Settings())` 会算出**真实开发库**，
而 fixture 把 store 指向 tmp。断言必须用 fixture 给的那个路径，
否则会去查真库、拿到空结果（第一次写这文件就错了）。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

TOKEN = "review-token"
NS = "test068r"


#: 这些是**真库集成测试**（要 Weaviate + embedding + Neo4j）。
#:
#: CI 里没有这些服务，接口会返回 `{"detail":"索引层不可用: ..."}`。
#: 这种情况要 skip 并说明原因，不是 fail —— 否则每次 CI 都红，
#: 红久了就没人看 CI 了（本轮连续 6 次推送全红就是这么来的）。
#:
#: **探测放在 `env` fixture 里**：依赖不可用是「整个测试的前提不成立」，
#: 不是某条断言的失败。挂在 assert 前后都试过，都不对 ——
#: 多行 post 的插入位置不可靠，而且有的测试根本不查状态码。
_NO_INDEX_HINTS = ("索引层不可用", "Connection refused", "不可用",
                   "不可达", "ConnectionError", "Max retries")


def _probe_index() -> None:
    """探**索引层可达性**（不是探业务接口）；不可用就 skip。

    上一版往 `/admin/memory/commit` 发了个最小请求，但缺 `EventCard`
    必填字段 → `ValidationError` → 被误判成「服务不可用」→ 6 条测试全跳过。
    那是假绿：测试没红，但也没验。比假红更糟。

    现在直接探 Weaviate 的 ready 端点：连不上 → skip（CI 的正常情况），
    连得上 → 测试真跑。
    """
    import httpx

    from memory.services.local_paths import load_settings_from_project

    s = load_settings_from_project()
    base = str(getattr(s, "WEAVIATE_URL", "") or "").rstrip("/")
    if not base:
        pytest.skip("没有配置 WEAVIATE_URL")
    try:
        r = httpx.get(f"{base}/v1/.well-known/ready", timeout=3.0)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Weaviate 不可达，跳过集成测试: {type(exc).__name__}")
    if r.status_code >= 400:
        pytest.skip(f"Weaviate 未就绪（HTTP {r.status_code}），跳过集成测试")


@pytest.fixture()

def env(tmp_path, monkeypatch) -> tuple[TestClient, Path]:
    """返回 (client, 原文库路径)。路径必须和 client 用的是同一个。

    **要 patch 每一个「模块级 import 了 db_path_from_settings」的模块** ——
    `commit.py` / `attention.py` 都在模块级 `from ... import db_path_from_settings`，
    只 patch `raw_quote` 不会影响它们（名字已绑定到各自命名空间）。
    """
    from memory.config import Settings
    from memory.entrypoints.admin_http import create_app
    import memory.services.commit as cmod
    import memory.services.entity_attention as amod
    import memory.services.raw_quote as rq

    settings = Settings()
    settings.MEMORY_NAMESPACE = NS
    settings.ADMIN_TOKEN = TOKEN
    db = tmp_path / "t.db"
    for mod in (rq, cmod, amod):
        if hasattr(mod, "db_path_from_settings"):
            monkeypatch.setattr(mod, "db_path_from_settings", lambda cfg: db)
    _probe_index()
    return TestClient(create_app(settings)), db


def _h() -> dict:
    return {"Authorization": f"Bearer {TOKEN}"}


def _raw_texts(db_path: Path, ns: str) -> list[str]:
    con = sqlite3.connect(str(db_path))
    try:
        return [r[0] for r in con.execute(
            "SELECT text FROM raw_quote WHERE namespace=?", (ns,))]
    finally:
        con.close()


# ---------------------------------------------------------------- trigger


def test_trigger_is_stored_when_absent_from_context(env) -> None:
    """**核心修复**：trigger 不在 context 里时必须落库，否则消息永久丢失。"""
    client, db = env
    r = client.post("/admin/memory/commit", headers=_h(), json={
        "namespace": NS, "source": "review", "session_id": "s1",
        "trigger": {"speaker": "甲", "text": "只在trigger里的一句话"},
        "context": [{"speaker": "乙", "text": "上下文第一条"}],
        "events": [{"summary": "trigger 测试", "source_indices": [1],
                    "entities": [{"name": "乙", "kind": "person"}]}],
    })
    assert r.status_code == 200, r.text
    texts = _raw_texts(db, NS)
    assert any("只在trigger里的一句话" in t for t in texts), (
        f"trigger 没落库 —— 这条真实消息丢了。库里只有：{texts}"
    )


def test_trigger_not_duplicated_when_in_context(env) -> None:
    """trigger 已在 context 里时不重复写（幂等）。"""
    client, db = env
    turn = {"speaker": "甲", "text": "重复检测用的同一句"}
    r = client.post("/admin/memory/commit", headers=_h(), json={
        "namespace": NS, "source": "review", "session_id": "s2",
        "trigger": turn, "context": [turn],
        "events": [{"summary": "不重复测试", "source_indices": [1],
                    "entities": [{"name": "甲", "kind": "person"}]}],
    })
    assert r.status_code == 200, r.text
    texts = _raw_texts(db, NS)
    n = sum(1 for t in texts if "重复检测用的同一句" in t)
    assert n == 1, f"trigger 被重复写入 {n} 次"


# ---------------------------------------------------------------- 两个字段


def _cards(ns: str, fields: str) -> dict[str, dict]:
    from memory.services.local_paths import load_settings_from_project
    from memory.services.weaviate_store import COLLECTION, WeaviateStore

    ws = WeaviateStore(load_settings_from_project())
    try:
        where = '{path: ["namespace"], operator: Equal, valueText: "' + ns + '"}'
        q = ("query { Get { " + COLLECTION + f"(limit: 30, where: {where}) "
             "{ event_id " + fields + " } } }")
        data = ws._graphql(q)
        return {x["event_id"]: x
                for x in (data.get("Get") or {}).get(COLLECTION) or []}
    finally:
        ws.close()


def test_conclusion_is_persisted(env) -> None:
    """`conclusion` 传了必须落库（原先静默丢弃）。"""
    client, _ = env
    r = client.post("/admin/memory/commit", headers=_h(), json={
        "namespace": NS, "source": "review", "session_id": "s3",
        "context": [{"speaker": "甲", "text": "上下文A"}],
        "events": [{"summary": "结论落库测试", "source_indices": [1],
                    "entities": [{"name": "甲", "kind": "person"}],
                    "conclusion": "这就是结论"}],
    })
    assert r.status_code == 200, r.text
    eid = r.json()["event_ids"][0]
    rows = _cards(NS, "conclusion unresolved")
    assert rows.get(eid), "卡没找到"
    assert rows[eid].get("conclusion") == "这就是结论", (
        f"conclusion 没落库：{rows[eid].get('conclusion')!r}")


def test_unresolved_is_persisted(env) -> None:
    """`unresolved` 传了必须落库（原先静默丢弃）。"""
    client, _ = env
    items = ["待办1", "待办2"]
    r = client.post("/admin/memory/commit", headers=_h(), json={
        "namespace": NS, "source": "review", "session_id": "s4",
        "context": [{"speaker": "甲", "text": "上下文B"}],
        "events": [{"summary": "未解决落库测试", "source_indices": [1],
                    "entities": [{"name": "甲", "kind": "person"}],
                    "unresolved": items}],
    })
    assert r.status_code == 200, r.text
    eid = r.json()["event_ids"][0]
    rows = _cards(NS, "unresolved")
    assert rows.get(eid), "卡没找到"
    assert sorted(rows[eid].get("unresolved") or []) == sorted(items), (
        f"unresolved 没落库：{rows[eid].get('unresolved')!r}")


# ---------------------------------------------------------------- 锚点边界


def test_same_evidence_two_events_get_distinct_ids(env) -> None:
    """同一批原文里两件事必须拿到不同 id（否则后一件被静默丢掉）。"""
    client, _ = env
    r = client.post("/admin/memory/commit", headers=_h(), json={
        "namespace": NS, "source": "review", "session_id": "s5",
        "context": [{"speaker": "乙", "text": "同一段证据"}],
        "events": [
            {"summary": "第一件事", "source_indices": [1],
             "entities": [{"name": "乙", "kind": "person"}]},
            {"summary": "第二件事", "source_indices": [1],
             "entities": [{"name": "乙", "kind": "person"}]},
        ],
    })
    assert r.status_code == 200, r.text
    ids = r.json()["event_ids"]
    assert len(ids) == 2
    assert ids[0] != ids[1], "两件事撞成同一个 id —— 后一件被丢了"


def test_summary_change_does_not_change_id(env) -> None:
    """改摘要后重报同一个请求，id 必须不变（spec 067 的目标不能破）。

    兜底锚点的第三层用**请求里的**摘要算，不是库里的 ——
    所以改库里的摘要不影响重报。这里锁住这个性质。
    """
    client, _ = env
    payload = {
        "namespace": NS, "source": "review", "session_id": "s6",
        "context": [{"speaker": "丙", "text": "改摘要边界"}],
        "events": [{"summary": "原始摘要", "source_indices": [1],
                    "entities": [{"name": "丙", "kind": "person"}]}],
    }
    r1 = client.post("/admin/memory/commit", headers=_h(), json=payload)
    eid1 = r1.json()["event_ids"][0]

    from memory.services.local_paths import load_settings_from_project
    from memory.services.weaviate_store import WeaviateStore

    ws = WeaviateStore(load_settings_from_project())
    try:
        ws.update_summary(NS, eid1, "改过的摘要")
    finally:
        ws.close()

    r2 = client.post("/admin/memory/commit", headers=_h(), json=payload)
    assert r2.json()["event_ids"][0] == eid1, "改摘要后 id 变了"
