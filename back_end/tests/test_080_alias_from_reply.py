"""spec 080：从「A 用称呼点人 → B 引用回应」推断别名（低置信度 + 反复触发才升）。

## 用户的判据

> 是否可以通过 a 用某个名称叫了 b，然后 b 响应了，就认为 b 可能有这个名称的别名
> 但置信度不要太高，只有反复触发这个过程才拉高置信度

例子：

```
A：球。今天xxx            ← A 用称呼 "球"，没 @
B：【引用 A 这条】是这样的   ← B 明确引用 A 那条
```

## 为什么必须先有引用关系

早期只试「A 的句子里有词 + 下一条来自 B」，全是噪声：

```
称呼='响应错误' → 可能属于 '小⑨'
称呼='failed'   → 可能属于 '小⑨'
称呼='来了来了' → 可能属于 '爱丽希雅的狗'
```

因为「句子里出现某个词」和「在叫某人」是两件事。
加**引用关系**才成为结构化锚点：B 主动引用了 A 那条具体消息。

实测源头有引用数据（200 条样本 14 条，7%），但 `toCorpus()` 原来把它丢了
—— 本 spec 同时修了导出管线。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from memory.core.alias_from_reply import (  # noqa: E402
    PRIOR_CONFIDENCE,
    TAU,
    build_claims,
    collect_evidence,
    confidence_for,
    extract_vocative,
    label_for,
)


# ---------------------------------------------------------------- 称呼抽取


def test_user_example_single_char() -> None:
    """**用户给的例子**：`球。今天xxx` 的称呼是单字「球」。"""
    assert extract_vocative("球。今天xxx") == "球"
    assert extract_vocative("球，你来了") == "球"


def test_multi_char_vocative() -> None:
    assert extract_vocative("肥鱼，你在吗") == "肥鱼"
    assert extract_vocative("粳米，软一点的那种。籼米太散了") == "粳米"


def test_not_vocative_when_no_separator() -> None:
    """后面没跟句读 → 是句子的一部分，不是称呼。"""
    assert extract_vocative("球是圆的") is None
    assert extract_vocative("肥鱼很好吃") is None


def test_rejects_noise_from_real_probe() -> None:
    """实测踩过的噪声，必须全部拒掉。"""
    for noise in (
        "响应错误: All chat models failed: APIConnection",
        "欢迎，海最近人多起来了",
        "然后消消毒，棉花拧成细线塞进去",
        "求群友救济，11月到现在一口饭也没吃",
        "因为贴着眼睑，怕给眼睑做坏了",
        "肘击听着疼，不过我这尾巴挺硬",
    ):
        assert extract_vocative(noise) is None, noise


def test_rejects_generic_terms() -> None:
    """泛词不能当别名（`有人`/`群友` 之类）。"""
    assert extract_vocative("群友，你好") is None
    assert extract_vocative("有人，来了") is None


def test_rejects_at_prefixed() -> None:
    """`@某人` 是显式点名，不是自然称呼。"""
    assert extract_vocative("@someone 你好") is None


def test_rejects_too_long() -> None:
    assert extract_vocative("这是一个很长很长的称呼啊，对") is None


# ---------------------------------------------------------------- 置信度曲线


def test_prior_is_below_uncertain() -> None:
    """起点必须**低于** uncertain 的 0.4 —— 第 1 次只记候选，不建边。"""
    assert PRIOR_CONFIDENCE < 0.4
    assert confidence_for(1) == pytest.approx(PRIOR_CONFIDENCE)
    assert label_for(confidence_for(1)) is None


def test_curve_rises_with_repetition() -> None:
    """反复触发才拉高（用户的核心要求）。"""
    vals = [confidence_for(n) for n in (1, 2, 3, 5, 7, 10)]
    assert vals == sorted(vals), "置信度必须单调上升"
    assert vals[0] < 0.4 < vals[1] < vals[-1]


def test_two_triggers_reach_uncertain() -> None:
    assert label_for(confidence_for(2)) == "uncertain"


def test_enough_triggers_reach_probable() -> None:
    """≥5 次才到 probable —— 「反复触发」才升档。"""
    assert label_for(confidence_for(4)) != "probable"
    assert label_for(confidence_for(5)) == "probable"


def test_never_exact() -> None:
    """**永远不发 `exact`** —— 那是「用户自己说」的专属。"""
    for n in range(1, 60):
        assert label_for(confidence_for(n)) != "exact"


def test_tau_is_three() -> None:
    assert TAU == 3.0


# ---------------------------------------------------------------- 证据收集


def _m(mid: str, sender: str, text: str, ts: str,
       reply_to: str | None = None, reply_summary: str | None = None) -> dict:
    return {"msg_id": mid, "sender": sender, "text": text, "ts": ts,
            "reply_to": reply_to, "reply_summary": reply_summary}


def test_collects_from_quote() -> None:
    """A 说「球。」，B 引用并回应 → 证据 (球, B)。"""
    msgs = [
        _m("1", "甲", "球。今天做什么", "T1"),
        _m("2", "鱼鱼", "是这样的", "T2", reply_to="1"),
    ]
    ev = collect_evidence(msgs)
    assert len(ev) == 1
    assert ev[0].alias == "球"
    assert ev[0].canonical == "鱼鱼"
    assert ev[0].caller == "甲"


def test_uses_reply_summary_when_target_missing() -> None:
    """被引用消息不在本批时，用 QQ 给的 `reply_summary`。"""
    msgs = [
        _m("9", "鱼鱼", "是这样的", "T2", reply_to="1",
           reply_summary="甲：球。今天做什么"),
    ]
    ev = collect_evidence(msgs)
    assert len(ev) == 1
    assert ev[0].alias == "球"
    assert ev[0].canonical == "鱼鱼"


def test_skips_self_quote() -> None:
    """自己引用自己 = 补发，不是称呼。"""
    msgs = [
        _m("1", "鱼鱼", "球。今天做什么", "T1"),
        _m("2", "鱼鱼", "补充一句", "T2", reply_to="1"),
    ]
    assert collect_evidence(msgs) == []


def test_skips_when_no_reply() -> None:
    """没有引用关系 → 不产证据（这正是旧版全是噪声的原因）。"""
    msgs = [
        _m("1", "甲", "球。今天做什么", "T1"),
        _m("2", "鱼鱼", "是这样的", "T2"),
    ]
    assert collect_evidence(msgs) == []


def test_skips_when_alias_equals_replier_name() -> None:
    """称呼正好是回应者的名字 → 那是直呼其名，不是别名。"""
    msgs = [
        _m("1", "甲", "鱼鱼。今天做什么", "T1"),
        _m("2", "鱼鱼", "是这样的", "T2", reply_to="1"),
    ]
    assert collect_evidence(msgs) == []


# ---------------------------------------------------------------- 聚合与产出


def _ev(alias: str, canonical: str, n: int):
    """造 n 组「甲用称呼说话 → canonical 引用回应」。

    每组两条：`{i}a` 是甲的原话，`{i}b` 是回应且 reply_to 指向 `{i}a`。
    """
    msgs: list[dict] = []
    for i in range(1, n + 1):
        msgs.append(_m(f"{i}a", "甲", f"{alias}。今天{i}", f"T{i}"))
        msgs.append(_m(f"{i}b", canonical, f"第{i}次回应", f"T{i}r",
                       reply_to=f"{i}a"))
    return collect_evidence(msgs)


def test_single_trigger_is_only_candidate() -> None:
    """**核心**：只触发 1 次 → 不产出声明，只留候选。"""
    claims, cands = build_claims(_ev("球", "鱼鱼", 1))
    assert claims == []
    assert len(cands) == 1
    assert cands[0]["reason"] == "below_min_evidence"
    assert cands[0]["evidence_count"] == 1


def test_two_triggers_produce_claim() -> None:
    claims, cands = build_claims(_ev("球", "鱼鱼", 2))
    assert len(claims) == 1
    assert claims[0].alias == "球"
    assert claims[0].canonical == "鱼鱼"
    assert claims[0].label == "uncertain"
    assert cands == []


def test_repetition_upgrades_label() -> None:
    claims, _ = build_claims(_ev("球", "鱼鱼", 5))
    assert len(claims) == 1
    assert claims[0].label == "probable"


def test_source_is_rule_not_user_declared() -> None:
    """来源必须是 `rule` —— 这是系统推的，不是用户明说的。

    混用会毁掉「这条关系谁说的」的可追溯性。
    """
    claims, _ = build_claims(_ev("球", "鱼鱼", 2))
    assert claims[0].source == "rule"


def test_candidates_carry_samples() -> None:
    """没够格的候选要带样本，方便回答「为什么没建边」。"""
    _, cands = build_claims(_ev("球", "鱼鱼", 1))
    assert cands[0]["samples"]
    assert "quoted" in cands[0]["samples"][0]


# ---------------------------------------------------------------- 导出管线


def test_export_keeps_reply_fields() -> None:
    """导出管线必须保留 msgId / reply_to / reply_summary。"""
    p = (Path(__file__).resolve().parents[2]
         / "harness" / "export_qq.mjs")
    src = p.read_text(encoding="utf-8")
    assert "msg_id:" in src
    assert "reply_to:" in src
    assert "reply_summary:" in src
    assert 'x.type === "reply"' in src or "type === \"reply\"" in src
