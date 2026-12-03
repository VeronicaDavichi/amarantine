"""spec 080：「@账号 + 紧邻称呼」—— 用户认定的高可信判据。

## 样本（用户给的，100% 别名）

```
我是给AI大人散热的工程师…：@Valhalla 加雷斯，看看你的
                          ↑@账号    ↑称呼
```

同一句话里 @ 了账号 X，又用称呼 Y 叫他 → Y 是 X 的别名。

## 为什么它比「引用回应」强

引用回应只能说「B 回了 A 那条」，还要猜 A 在叫谁 —— 实测 3 条里 2 条噪声。
@+称呼是**同一条消息内**的显式绑定。

## 但仍不是 100%（实测打脸）

15 对候选里混进：

```
@Ling       → 先生     尊称
@美丽的怪物  → 草       网络语
@乌角鲨邀请您加入大群 → 群   正则回溯把 @名切碎了
```

所以做了三道约束：@ 后必须空白、称呼过名字检查、排除尊称/网络语。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from memory.core.alias_from_reply import (  # noqa: E402
    PRIORS,
    SLANG,
    TITLES,
    build_claims,
    collect_mention_evidence,
    confidence_for,
    extract_mention_aliases,
    prior_for,
)


# ---------------------------------------------------------------- 用户样本


def test_user_sample() -> None:
    """**用户给的 100% 样本必须命中**。"""
    got = extract_mention_aliases("@Valhalla 加雷斯，看看你的")
    assert got == [("Valhalla", "加雷斯")]


def test_multiple_pairs_in_one_message() -> None:
    got = extract_mention_aliases("@甲 小明，@乙 小红，你们看")
    assert ("甲", "小明") in got
    assert ("乙", "小红") in got


# ---------------------------------------------------------------- 噪声拒绝


def test_rejects_title() -> None:
    """`@Ling 先生` —— 尊称不是别名。"""
    assert extract_mention_aliases("@Ling 先生，你来了") == []
    assert "先生" in TITLES


def test_rejects_slang() -> None:
    """`@美丽的怪物 草` —— 网络语不是别名。"""
    assert extract_mention_aliases("@美丽的怪物 草，这也行") == []
    assert "草" in SLANG


def test_rejects_sentence_continuation() -> None:
    """`@004 不是，你想多了` —— 句首词不是称呼。"""
    assert extract_mention_aliases("@004 不是，你想多了") == []


def test_requires_whitespace_after_mention() -> None:
    """**@名 后必须有空白** —— 否则正则回溯会把 @名 切碎。

    实测：`@乌角鲨邀请您加入大群` 被切成 `@乌角鲨邀请您加入大` + `群`。
    """
    assert extract_mention_aliases("@乌角鲨邀请您加入大群  这话说的") == []


def test_rejects_alias_inside_mention_name() -> None:
    """称呼本身是 @ 名的一部分 → 是同名截断，不是别名。"""
    assert extract_mention_aliases("@小明明 明明，你来了") == []


def test_no_at_returns_empty() -> None:
    assert extract_mention_aliases("普通句子，没有 at") == []


def test_empty_text() -> None:
    assert extract_mention_aliases("") == []


# ---------------------------------------------------------------- 先验


def test_mention_prior_higher_than_reply() -> None:
    """@+称呼 是显式绑定 → 先验必须高于引用回应。"""
    assert PRIORS["mention"] > PRIORS["reply"]


def test_mention_one_hit_is_uncertain() -> None:
    """一次 @+称呼 就到 uncertain（但够不到 probable）。"""
    conf = confidence_for(1, PRIORS["mention"])
    assert conf == pytest.approx(0.7, abs=0.01)
    from memory.core.alias_from_reply import label_for

    assert label_for(conf) == "uncertain"


def test_mention_curve() -> None:
    """真实曲线：n=1 uncertain / n=2 仍未到 / n=3 probable。

    `1-(1-0.7)·exp(-(n-1)/3)`。
    """
    from memory.core.alias_from_reply import label_for

    assert label_for(confidence_for(1, PRIORS["mention"])) == "uncertain"
    assert label_for(confidence_for(2, PRIORS["mention"])) == "uncertain"
    assert label_for(confidence_for(3, PRIORS["mention"])) == "probable"
    assert label_for(confidence_for(10, PRIORS["mention"])) != "exact"


def test_prior_for_picks_strongest() -> None:
    assert prior_for({"reply", "mention"}) == PRIORS["mention"]
    assert prior_for({"reply"}) == PRIORS["reply"]
    assert prior_for(set()) == PRIORS["reply"]


def test_never_exact_at_any_count() -> None:
    from memory.core.alias_from_reply import label_for

    for n in range(1, 60):
        assert label_for(confidence_for(n, PRIORS["mention"])) != "exact"


# ---------------------------------------------------------------- 证据收集


def test_collect_mention_evidence() -> None:
    msgs = [{"msg_id": "m1", "ts": "T1", "sender": "路人",
             "text": "@Valhalla 加雷斯，看看你的"}]
    ev = collect_mention_evidence(msgs)
    assert len(ev) == 1
    assert ev[0].alias == "加雷斯"
    assert ev[0].canonical == "Valhalla"
    assert ev[0].source == "mention"
    assert ev[0].msg_id == "m1"


def test_collect_skips_messages_without_at() -> None:
    msgs = [{"msg_id": "m1", "ts": "T1", "sender": "甲", "text": "没有 at"}]
    assert collect_mention_evidence(msgs) == []


def test_mention_claim_label_at_three_hits() -> None:
    msgs = [
        {"msg_id": f"m{i}", "ts": f"T{i}", "sender": "甲",
         "text": "@Valhalla 加雷斯，看看你的"} for i in range(1, 4)
    ]
    ev = collect_mention_evidence(msgs)
    claims, cands = build_claims(ev, min_evidence=2)
    assert len(claims) == 1
    assert claims[0].alias == "加雷斯"
    assert claims[0].canonical == "Valhalla"
    assert claims[0].label == "probable"
    assert claims[0].source == "rule"
    assert cands == []


def test_single_mention_stays_candidate() -> None:
    """一次 @+称呼 仍不够建边（`min_evidence=2`）。"""
    msgs = [{"msg_id": "m1", "ts": "T1", "sender": "甲",
             "text": "@Valhalla 加雷斯，看看你的"}]
    claims, cands = build_claims(collect_mention_evidence(msgs),
                                 min_evidence=2)
    assert claims == []
    assert cands[0]["reason"] == "below_min_evidence"
