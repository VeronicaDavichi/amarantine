"""spec 080：别名证据的持久化累积（「反复触发才拉高」能真正成立）。

## 为什么必须有这张表

用户的设计是「**反复触发才拉高置信度**」。而 harness 原来每次从零扫语料，
同一个触发在下次运行里又变成「第 1 次」——**证据永远累不起来**。

实测验证（4769 条语料）：

```
第一次跑 --record → 新增 3 条，累积 3 条
第二次跑 --record → 新增 0 条，累积 3 条   ← 幂等
```

## 去重键为什么是 msg_id

「触发次数」的语义是**不同的消息**，不是「跑了几次脚本」。
否则重跑一次就把候选刷成正例，用户的低置信度设计被绕过。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from memory.core.alias_from_reply import ReplyEvidence  # noqa: E402
from memory.services.alias_reply_store import AliasReplyStore  # noqa: E402


def _ev(alias: str, canonical: str, msg_id: str, ts: str = "T1") -> ReplyEvidence:
    return ReplyEvidence(alias=alias, canonical=canonical, caller="甲",
                         quoted_text="球。今天", ts=ts, msg_id=msg_id)


@pytest.fixture()
def store(tmp_path: Path) -> AliasReplyStore:
    return AliasReplyStore(tmp_path / "t.db")


# ---------------------------------------------------------------- 基本累积


def test_record_and_count(store: AliasReplyStore) -> None:
    added = store.record("ns", [_ev("球", "鱼鱼", "m1")])
    assert added == 1
    assert store.total("ns") == 1
    pairs = store.pairs("ns")
    assert len(pairs) == 1
    assert (pairs[0].alias, pairs[0].canonical, pairs[0].count) == ("球", "鱼鱼", 1)


def test_same_message_not_counted_twice(store: AliasReplyStore) -> None:
    """**核心**：同一条消息重复记录不增加计数。

    这是「反复触发」语义的基础 —— 否则重跑脚本就能刷高置信度。
    """
    store.record("ns", [_ev("球", "鱼鱼", "m1")])
    added = store.record("ns", [_ev("球", "鱼鱼", "m1")])
    assert added == 0
    assert store.pairs("ns")[0].count == 1


def test_different_messages_accumulate(store: AliasReplyStore) -> None:
    """不同消息才算新的触发 —— 计数到 2 才够 uncertain。"""
    store.record("ns", [_ev("球", "鱼鱼", "m1")])
    added = store.record("ns", [_ev("球", "鱼鱼", "m2", ts="T2")])
    assert added == 1
    assert store.pairs("ns")[0].count == 2


def test_different_pairs_are_separate(store: AliasReplyStore) -> None:
    store.record("ns", [_ev("球", "鱼鱼", "m1"), _ev("球", "别人", "m2")])
    counts = {(p.alias, p.canonical): p.count for p in store.pairs("ns")}
    assert counts == {("球", "鱼鱼"): 1, ("球", "别人"): 1}


def test_namespace_isolation(store: AliasReplyStore) -> None:
    store.record("a", [_ev("球", "鱼鱼", "m1")])
    store.record("b", [_ev("球", "鱼鱼", "m2")])
    assert store.total("a") == 1
    assert store.total("b") == 1


# ---------------------------------------------------------------- 证据回读


def test_evidence_roundtrip(store: AliasReplyStore) -> None:
    """回读的证据要能重建 claim（含 msg_id 与样本）。"""
    store.record("ns", [_ev("球", "鱼鱼", "m1", ts="2026-01-01")])
    got = store.evidence_for("ns", "球", "鱼鱼")
    assert len(got) == 1
    assert got[0].alias == "球"
    assert got[0].canonical == "鱼鱼"
    assert got[0].msg_id == "m1"
    assert got[0].ts == "2026-01-01"


def test_evidence_ordered_by_ts(store: AliasReplyStore) -> None:
    store.record("ns", [_ev("球", "鱼鱼", "m2", ts="2026-02-01"),
                        _ev("球", "鱼鱼", "m1", ts="2026-01-01")])
    got = store.evidence_for("ns", "球", "鱼鱼")
    assert [e.ts for e in got] == ["2026-01-01", "2026-02-01"]


# ---------------------------------------------------------------- 边界


def test_empty_evidence(store: AliasReplyStore) -> None:
    assert store.record("ns", []) == 0
    assert store.total("ns") == 0
    assert store.pairs("ns") == []


def test_evidence_without_msg_id_is_skipped(store: AliasReplyStore) -> None:
    """没有 msg_id 就无法去重 —— 宁可不记，也不要虚增计数。"""
    added = store.record("ns", [_ev("球", "鱼鱼", "")])
    assert added == 0
    assert store.total("ns") == 0


# ---------------------------------------------------------------- 端到端


def test_two_triggers_reach_uncertain(store: AliasReplyStore) -> None:
    """累积 2 次 → 够 `uncertain`（跨两次运行也要能升）。"""
    from memory.core.alias_from_reply import build_claims, confidence_for, label_for

    store.record("ns", [_ev("球", "鱼鱼", "m1")])
    store.record("ns", [_ev("球", "鱼鱼", "m2")])
    ev = store.evidence_for("ns", "球", "鱼鱼")
    claims, cands = build_claims(ev, min_evidence=2)
    assert len(claims) == 1
    assert claims[0].label == "uncertain"
    assert confidence_for(2) == pytest.approx(0.463, abs=0.002)
    assert label_for(confidence_for(2)) == "uncertain"
    assert cands == []


def test_single_trigger_stays_candidate(store: AliasReplyStore) -> None:
    """只 1 次 → 仍是候选，不建边（用户要求低置信度）。"""
    from memory.core.alias_from_reply import build_claims

    store.record("ns", [_ev("球", "鱼鱼", "m1")])
    ev = store.evidence_for("ns", "球", "鱼鱼")
    claims, cands = build_claims(ev, min_evidence=2)
    assert claims == []
    assert cands[0]["reason"] == "below_min_evidence"
