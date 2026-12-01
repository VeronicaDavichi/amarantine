"""spec 068：commit 通道 —— 外部 LLM 直接提交「上下文 + 记忆决策」。

## 这个入口存在的理由

`/admin/ingest` 收到一批原始消息后自己切分（`llm_split` 二分）、自己抽实体、
自己猜每张卡挂哪些原文。外接的聊天 LLM 每一轮都在读完整上下文，它**已经知道**
「这段讲了 3 件事、各是谁、挂了哪句话」。再让系统切一次，既重复劳动又切不准。

## 覆盖

1. 基本建卡：2 条 context + 1 个 event → 1 张卡、2 条原文
2. `source_indices` 精确映射（不是整批）
3. 幂等：同一请求两次 → 同 id，`created` 第二次全 False
4. `speaker` 为空时从前缀解析
5. `attention` 写进 `entity_attention` 表（`decided_by="llm"`）
6. 实体来自 `CommitEvent.entities` 时出现在卡的 `entity_names` 里
7. 空 `context` → 400
8. `source_indices` 越界不崩（回退整批）
9. 一批原文里认出 3 件事 → 3 张卡（锚点不能撞）
10. 不传 `anchor` 时 `remember_event` 行为与 spec 067 完全一致

外部依赖全部用替身（Weaviate / embedding / Neo4j / 关注度表都不联网）。
"""

from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient

from memory.services.commit import (
    CommitError,
    anchor_for,
    parse_speaker,
    resolve_turn,
    run_commit,
)
from memory.services.graph_outbox import OutboxResult
from memory.services.weaviate_store import to_properties

NS = "cm68"
TOKEN = "test-token"


# ---------------------------------------------------------------- 替身


class FakeStore:
    """内存版 Weaviate：行为对齐真实 store 的幂等语义。"""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict] = {}
        self.closed = False

    def ensure_collection(self) -> None:
        pass

    def get_by_event_id(self, namespace: str, event_id: str):
        return self.rows.get((namespace, event_id))

    def insert_event(self, card, vector, *, anomaly=None, vocab_version=None) -> str:
        self.rows[(card.namespace, card.event_id)] = {
            "id": f"uuid-{card.event_id}",
            **to_properties(card, anomaly=anomaly),
        }
        return f"uuid-{card.event_id}"

    def backfill_event(self, card, *, anomaly=None) -> int:
        return 0

    def revive(self, *a, **kw) -> None:  # pragma: no cover - 本文件不测复活
        raise AssertionError("不该走到复活")

    def close(self) -> None:
        self.closed = True


def _embedder(text: str, settings) -> list[float]:
    return [0.01] * settings.EMBEDDING_DIM


def _ok_graph(card, *, settings, weaviate_id, context=None):
    return OutboxResult(ok=True)


@pytest.fixture()
def settings(tmp_path):
    """把 SQLite 钉到 tmp —— 原文 / 关注度 / 意图日志都不许落到开发库。"""
    from memory.config import Settings

    s = Settings()
    s.MEMORY_NAMESPACE = NS
    s.DATABASE_URL = f"sqlite:///{tmp_path / 'commit.db'}"
    s.ADMIN_TOKEN = TOKEN
    return s


@pytest.fixture()
def env(settings):
    """(settings, store) —— 所有外部依赖都是替身。"""
    return settings, FakeStore()


def _commit(settings, store, *, context, events, **over):
    kwargs = dict(
        namespace=NS,
        settings=settings,
        source="chat68",
        session_id="s68",
        context=context,
        events=events,
        store=store,
        embedder=_embedder,
        graph_writer=_ok_graph,
        now=None,
    )
    kwargs.update(over)
    return run_commit(**kwargs)


def _turn(text: str, speaker: str = "", ts: str = "2026-11-30T10:00:00+08:00"):
    return {"speaker": speaker, "text": text, "ts": ts}


def _event(summary: str, indices: list[int], **over):
    base = {
        "summary": summary,
        "source_indices": indices,
        "entities": [],
        "attention": {},
        "emotion_intensity": 0.0,
        "conclusion": None,
        "unresolved": [],
    }
    base.update(over)
    return base


# ---------------------------------------------------------------- 1. 基本建卡


def test_two_turns_one_event_makes_one_card(env) -> None:
    settings, store = env
    out = _commit(
        settings,
        store,
        context=[
            _turn("今天好累", speaker="鱼鱼子", ts="2026-11-30T10:00:00+08:00"),
            _turn("老板又要加班", speaker="鱼鱼子", ts="2026-11-30T10:01:00+08:00"),
        ],
        events=[_event("鱼鱼子今天很累，还要加班", [1, 2])],
    )

    assert len(out.quote_ids) == 2, "quote_ids 必须与 context 等长"
    assert len(out.event_ids) == 1
    assert out.created == [True]
    assert len(store.rows) == 1, "只该建一张卡"

    (_, props) = next(iter(store.rows.items()))
    assert props["raw_quote_ids"] == out.quote_ids, "两条原文都要挂上"
    assert props["summary"] == "鱼鱼子今天很累，还要加班"


# ---------------------------------------------------------------- 2. 精确映射


def test_source_indices_picks_only_those_quotes(env) -> None:
    """一张卡只挂指定的那几条原文，不是整批 —— 这是 spec 055 的教训。"""
    settings, store = env
    out = _commit(
        settings,
        store,
        context=[
            _turn("今天好累", speaker="鱼鱼子", ts="2026-11-30T10:00:00+08:00"),
            _turn("老板又要加班", speaker="鱼鱼子", ts="2026-11-30T10:01:00+08:00"),
            _turn("明天还得早起", speaker="鱼鱼子", ts="2026-11-30T10:02:00+08:00"),
        ],
        events=[_event("老板要求加班", [2])],
    )

    (_, props) = next(iter(store.rows.items()))
    assert props["raw_quote_ids"] == [out.quote_ids[1]]
    assert len(props["raw_quote_ids"]) == 1


# ---------------------------------------------------------------- 3. 幂等


def test_same_request_twice_is_idempotent(env) -> None:
    settings, store = env
    context = [
        _turn("今天好累", speaker="鱼鱼子", ts="2026-11-30T10:00:00+08:00"),
        _turn("老板又要加班", speaker="鱼鱼子", ts="2026-11-30T10:01:00+08:00"),
    ]
    events = [_event("鱼鱼子今天很累", [1]), _event("老板要求加班", [2])]

    first = _commit(settings, store, context=context, events=events)
    second = _commit(settings, store, context=context, events=events)

    assert first.quote_ids == second.quote_ids, "同一条消息必须同 quote_id"
    assert first.event_ids == second.event_ids, "同一批原文必须同 event_id"
    assert first.created == [True, True]
    assert second.created == [False, False], "第二次全是幂等命中"
    assert len(store.rows) == 2, "库里不该多出卡"


# ---------------------------------------------------------------- 4. speaker 前缀


def test_speaker_parsed_from_prefix(env) -> None:
    settings, store = env
    out = _commit(
        settings,
        store,
        context=[_turn("鱼鱼子：今天好累")],
        events=[_event("鱼鱼子今天很累", [1], entities=[{"name": "鱼鱼子", "kind": "person"}])],
    )

    assert out.speakers == ["鱼鱼子"]
    assert out.entities_used["speaker"] == 1
    # 原文原样落库，不能拼成「鱼鱼子：鱼鱼子：…」
    from memory.services.raw_quote import RawQuoteStore, db_path_from_settings

    raw = RawQuoteStore(db_path_from_settings(settings))
    assert raw.get(NS, out.quote_ids[0]).text == "鱼鱼子：今天好累"


def test_explicit_speaker_prepends_once(env) -> None:
    settings, store = env
    from memory.services.raw_quote import RawQuoteStore, db_path_from_settings

    out = _commit(
        settings,
        store,
        context=[_turn("今天好累", speaker="鱼鱼子"), _turn("鱼鱼子：今天好累", speaker="鱼鱼子")],
        events=[_event("鱼鱼子今天很累", [1, 2])],
    )
    raw = RawQuoteStore(db_path_from_settings(settings))
    texts = [raw.get(NS, q).text for q in out.quote_ids]
    assert texts == ["鱼鱼子：今天好累", "鱼鱼子：今天好累"], "两条不能一条带双前缀"


def test_parse_speaker_edge_cases() -> None:
    assert parse_speaker("鱼鱼子：今天好累") == "鱼鱼子"
    assert parse_speaker("鱼鱼子: 今天好累") == "鱼鱼子"
    assert parse_speaker("今天好累") == ""
    assert parse_speaker("") == ""
    # 超过 30 字符的「前缀」是句子，不是名字
    long_prefix = "这是一句非常非常长的、明显不是人名的前缀文字不是吗我猜就是那种"
    assert len(long_prefix) > 30
    assert parse_speaker(f"{long_prefix}：内容") == ""
    # 换行后的冒号不算前缀
    assert parse_speaker("第一行\n鱼鱼子：第二行") == ""


def test_resolve_turn_keeps_text_when_no_prefix() -> None:
    assert resolve_turn({"text": "今天好累"}) == ("", "今天好累")
    assert resolve_turn({"text": "x", "speaker": "鱼鱼子"}) == ("鱼鱼子", "鱼鱼子：x")


# ---------------------------------------------------------------- 5. attention


def test_attention_written_to_store(env) -> None:
    settings, store = env
    _commit(
        settings,
        store,
        context=[_turn("今天好累", speaker="鱼鱼子")],
        events=[_event("鱼鱼子今天很累", [1], attention={"鱼鱼子": 0.9})],
    )

    from memory.services.entity_attention import AttentionStore
    from memory.services.raw_quote import db_path_from_settings

    got = AttentionStore(db_path_from_settings(settings)).get(NS, "鱼鱼子")
    assert got is not None
    assert got.attention == pytest.approx(0.9)
    assert got.decided_by == "llm", "要能区分「LLM 转达」与「人工设置」"


def test_bad_attention_rejected_before_any_write(env) -> None:
    """attention 越界 → 整批拒绝，且**一条原文都没写**（事实层不可回滚）。"""
    settings, store = env
    with pytest.raises(CommitError):
        _commit(
            settings,
            store,
            context=[_turn("今天好累", speaker="鱼鱼子")],
            events=[_event("鱼鱼子今天很累", [1], attention={"鱼鱼子": 1.5})],
        )

    from memory.services.raw_quote import RawQuoteStore, db_path_from_settings

    assert RawQuoteStore(db_path_from_settings(settings)).count(NS) == 0


# ---------------------------------------------------------------- 6. 实体


def test_entities_seeded_into_dictionary(env) -> None:
    """LLM 明确给了名字 → 灌进 jieba → 卡的 entity_names 里有它。

    「乌角鲨」是词典里没有的词：不灌的话会被切成「乌」+「角鲨」，
    抽出来的实体和 LLM 说的对不上。
    """
    settings, store = env
    out = _commit(
        settings,
        store,
        context=[_turn("乌角鲨说他要换工作了", speaker="乌角鲨")],
        events=[
            _event(
                "乌角鲨要换工作",
                [1],
                entities=[{"name": "乌角鲨", "kind": "person"}],
            )
        ],
    )

    (_, props) = next(iter(store.rows.items()))
    assert "乌角鲨" in props["entity_names"]
    assert out.entities_used["explicit"] == 1


def test_entities_used_counts_by_source(env) -> None:
    settings, store = env
    out = _commit(
        settings,
        store,
        context=[_turn("今天好累", speaker="鱼鱼子"), _turn("我也是", speaker="乌角鲨")],
        events=[
            _event(
                "鱼鱼子和乌角鲨都很累",
                [1, 2],
                entities=[{"name": "加班", "kind": "topic"}],
            )
        ],
    )

    assert out.entities_used["speaker"] == 2, "两个说话人都算 speaker 来源"
    assert out.entities_used["explicit"] == 1
    assert "added" in out.entities_used


# ---------------------------------------------------------------- 7. 空 context


def test_empty_context_over_http_returns_400(settings) -> None:
    from memory.entrypoints.admin_http import create_app

    client = TestClient(create_app(settings))
    r = client.post(
        "/admin/memory/commit",
        json={"context": [], "events": []},
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert r.status_code == 400, r.text
    assert "context" in r.json()["detail"]


def test_endpoint_requires_token(settings) -> None:
    from memory.entrypoints.admin_http import create_app

    client = TestClient(create_app(settings))
    r = client.post("/admin/memory/commit", json={"context": [], "events": []})
    assert r.status_code in (401, 403)


def test_empty_context_service_raises(env) -> None:
    settings, store = env
    with pytest.raises(CommitError):
        _commit(settings, store, context=[], events=[])


def test_empty_summary_rejected(env) -> None:
    settings, store = env
    with pytest.raises(CommitError):
        _commit(settings, store, context=[_turn("x", speaker="鱼鱼子")],
                events=[_event("  ", [1])])


# ---------------------------------------------------------------- 8. 越界兜底


def test_out_of_range_indices_fall_back_to_whole_batch(env) -> None:
    settings, store = env
    out = _commit(
        settings,
        store,
        context=[_turn("a", speaker="鱼鱼子"), _turn("b", speaker="鱼鱼子")],
        events=[_event("全都不在范围内", [99])],
    )

    (_, props) = next(iter(store.rows.items()))
    assert props["raw_quote_ids"] == out.quote_ids, "越界不能丢溯源，退回整批"
    assert len(props["raw_quote_ids"]) == 2


def test_mixed_indices_keep_the_valid_ones(env) -> None:
    """部分越界：合法的照用，不合法的跳过（不是整批回退）。"""
    settings, store = env
    out = _commit(
        settings,
        store,
        context=[_turn("a", speaker="鱼鱼子"), _turn("b", speaker="鱼鱼子")],
        events=[_event("只看第二条", [2, 99, 0])],
    )

    (_, props) = next(iter(store.rows.items()))
    assert props["raw_quote_ids"] == [out.quote_ids[1]]


def test_no_events_still_writes_quotes(env) -> None:
    """只记原文、不建卡是合法的（LLM 判断「这条不用记」）。"""
    settings, store = env
    out = _commit(settings, store, context=[_turn("哈哈", speaker="鱼鱼子")], events=[])
    assert len(out.quote_ids) == 1
    assert out.event_ids == []
    assert store.rows == {}


# ---------------------------------------------------------------- 9. 一批原文多件事


def test_three_events_from_two_turns_make_three_cards(env) -> None:
    """2 条 context 里 3 件事 → 3 张卡。

    这是 commit 通道最典型的形态，也是 spec 067 Notes 里写的边界：
    `raw_quote_ids[0]` 相同会让后两张卡被当成「重复上报」静默丢掉。
    """
    settings, store = env
    out = _commit(
        settings,
        store,
        context=[
            _turn("今天好累", speaker="鱼鱼子", ts="2026-11-30T10:00:00+08:00"),
            _turn("老板又要加班，明天还得早起", speaker="鱼鱼子", ts="2026-11-30T10:01:00+08:00"),
        ],
        events=[
            _event("鱼鱼子今天很累", [1]),
            _event("老板要求加班", [2]),
            _event("明天要早起", [1, 2]),
        ],
    )

    assert out.created == [True, True, True], "三件事都要落成卡"
    assert len(set(out.event_ids)) == 3, "三张卡必须是不同的 id"
    assert len(store.rows) == 3
    assert len(set(out.anchors)) == 3, "锚点必须各不相同"


def test_identical_evidence_disambiguated_by_summary(env) -> None:
    """证据完全相同的两件事：只剩摘要能区分（唯一不纯的分支）。"""
    settings, store = env
    out = _commit(
        settings,
        store,
        context=[_turn("今天好累", speaker="鱼鱼子")],
        events=[_event("鱼鱼子很累", [1]), _event("鱼鱼子想请假", [1])],
    )
    assert out.created == [True, True]
    assert len(store.rows) == 2


def test_identical_evidence_and_summary_is_one_card(env) -> None:
    """证据、摘要都一样 = 同一件事，不该建两张。"""
    settings, store = env
    out = _commit(
        settings,
        store,
        context=[_turn("今天好累", speaker="鱼鱼子")],
        events=[_event("鱼鱼子很累", [1]), _event("鱼鱼子很累", [1])],
    )
    assert out.created == [True, False]
    assert len(store.rows) == 1


def test_anchor_rules() -> None:
    assert anchor_for([]) is None
    assert anchor_for(["q1"]) == "q1", "单条原文与 ingest 完全同锚"
    two = anchor_for(["q1", "q2"])
    assert two is not None and two.startswith("q1|q")
    assert anchor_for(["q2", "q1"]) != two, "首条变了就是另一张卡"
    # 顺序无关的签名：证据集相同 → 同锚
    assert anchor_for(["q1", "q2"]) == anchor_for(["q1", "q2"])
    # 证据集完全相同：摘要不同才分家，摘要相同还是同一张卡
    seen = {two: ["A"]}
    assert anchor_for(["q1", "q2"], "A", seen) == two
    assert anchor_for(["q1", "q2"], "B", seen) != two
    assert anchor_for(["q1", "q2"], "B", seen) == anchor_for(["q1", "q2"], "B", seen)


# ---------------------------------------------------------------- 10. 老路径不变


def test_default_anchor_is_first_quote(env, monkeypatch) -> None:
    """不传 `anchor` 时，`remember_event` 与 spec 067 逐字一致。"""
    from memory.core.event_id import make_event_id
    from memory.services.remember import remember_event

    settings, store = env
    result = remember_event(
        namespace=NS,
        summary="鱼鱼子今天很累",
        raw_quote_ids=["msg_aaaa"],
        settings=settings,
        store=store,
        embedder=_embedder,
        graph_writer=_ok_graph,
    )

    expected = make_event_id(
        namespace=NS,
        anchor="msg_aaaa",
        date_start=date(2026, 1, 1),
        date_end=None,
        types=[],
        entity_names=[],
        summary="忽略",
    )
    assert result.event_id == expected


def test_explicit_anchor_changes_id(env) -> None:
    from memory.services.remember import remember_event

    settings, store = env
    a = remember_event(
        namespace=NS, summary="鱼鱼子今天很累", raw_quote_ids=["msg_aaaa"],
        settings=settings, store=store, embedder=_embedder, graph_writer=_ok_graph,
    )
    b = remember_event(
        namespace=NS, summary="鱼鱼子今天很累", raw_quote_ids=["msg_aaaa"],
        anchor="msg_aaaa|q1234", settings=settings, store=store,
        embedder=_embedder, graph_writer=_ok_graph,
    )
    assert a.event_id != b.event_id


# ---------------------------------------------------------------- HTTP 主链路


def test_endpoint_end_to_end(settings, monkeypatch) -> None:
    """真走 HTTP：路由 → 服务 → 卡落库（外部依赖仍为替身）。"""
    from memory.entrypoints import admin_http as mod
    from memory.services import commit as commit_mod
    from memory.services import remember as remember_mod

    store = FakeStore()
    monkeypatch.setattr(commit_mod, "WeaviateStore", lambda cfg: store)
    monkeypatch.setattr(remember_mod, "embed_one", _embedder)
    monkeypatch.setattr(remember_mod, "write_event_node", _ok_graph)

    client = TestClient(mod.create_app(settings))
    body = {
        "source": "chat68",
        "session_id": "s68e",
        "trigger": {"text": "鱼鱼子：今天好累"},
        "context": [
            {"text": "鱼鱼子：今天好累"},
            {"text": "鱼鱼子：老板又要加班"},
        ],
        "events": [
            {
                "summary": "鱼鱼子今天很累，老板还要求加班",
                "source_indices": [1, 2],
                "entities": [{"name": "鱼鱼子", "kind": "person"}],
                "attention": {"鱼鱼子": 0.8},
                "emotion_intensity": 0.4,
            }
        ],
    }
    r = client.post("/admin/memory/commit", json=body,
                    headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200, r.text
    data = r.json()
    assert len(data["quote_ids"]) == 2
    assert data["created"] == [True]
    assert data["entities_used"]["speaker"] == 1
    assert len(store.rows) == 1

    # 再发一次：幂等，且响应完全一致
    again = client.post("/admin/memory/commit", json=body,
                        headers={"Authorization": f"Bearer {TOKEN}"}).json()
    assert again["quote_ids"] == data["quote_ids"]
    assert again["event_ids"] == data["event_ids"]
    assert again["created"] == [False]

    from memory.services.entity_attention import AttentionStore
    from memory.services.raw_quote import db_path_from_settings

    got = AttentionStore(db_path_from_settings(settings)).get(NS, "鱼鱼子")
    assert got is not None and got.attention == pytest.approx(0.8)


def test_endpoint_reports_embedding_failure_as_503(settings, monkeypatch) -> None:
    """embedding 挂了是 503，不是 500 —— 调用方要能区分「等会儿再试」。"""
    from memory.entrypoints import admin_http as mod
    from memory.services import commit as commit_mod
    from memory.services.embedding import EmbeddingError

    class BrokenStore(FakeStore):
        pass

    def boom(text, cfg):
        raise EmbeddingError("embed 服务没起")

    from memory.services import remember as remember_mod

    monkeypatch.setattr(commit_mod, "WeaviateStore", lambda cfg: BrokenStore())
    monkeypatch.setattr(remember_mod, "embed_one", boom)
    monkeypatch.setattr(remember_mod, "write_event_node", _ok_graph)

    client = TestClient(mod.create_app(settings))
    r = client.post(
        "/admin/memory/commit",
        json={
            "source": "chat68",
            "context": [{"text": "鱼鱼子：今天好累"}],
            "events": [{"summary": "鱼鱼子很累", "source_indices": [1]}],
        },
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert r.status_code == 503, r.text
