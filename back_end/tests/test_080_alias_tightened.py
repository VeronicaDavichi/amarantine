"""spec 080 收紧后的规则：短呼语约束、感叹词/动词黑名单、词频过滤、LLM 复核。

## 这一轮的真实教训（都写成了测试）

### ① 引用 ≠ 被称呼

807 条导出跑出 3 条证据，两条是噪声：

```
'哇'     → Veronica   （`哇，那大佬能看看仓库链接吗`）
'写代码' → Veronica   （`写代码，这我熟。`）
```

引用只是「接着这段对话聊」的线程手段，被引用的句子常常是普通陈述。

### ② 长度门槛不能太严

挡掉上面两条后我一度把门槛收到 16 字，结果把**真实案例**误杀了：

```
乌角鲨，你现在还有想伤害自己的念头吗     ← 18 字，但「乌角鲨」是用户的旧昵称
```

放宽到 30 字后立刻找回。精度靠「句首 + 句读 + 黑名单」，不靠长度。

### ③ 词频过滤对「只出现一次的噪声」无效

`高度近视` / `emmm` 各只出现一次，DF 比例极低 —— 词频过滤救不了它们。
它们和真昵称过了**完全相同**的规则检查，只能靠语义区分 → LLM 复核。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from memory.core.alias_from_reply import (  # noqa: E402
    INTERJECTIONS,
    MAX_DF_RATIO,
    MAX_QUOTED_LEN,
    VERB_CHARS,
    build_claims,
    collect_evidence,
    document_frequency,
    extract_vocative,
)


def _m(mid, sender, text, ts, reply_to=None, reply_summary=None):
    return {"msg_id": mid, "sender": sender, "text": text, "ts": ts,
            "reply_to": reply_to, "reply_summary": reply_summary}


# ---------------------------------------------------------------- 感叹词/动词


def test_rejects_single_char_interjection() -> None:
    """实测噪声：`哇，那大佬能看看仓库链接吗` 的「哇」。"""
    assert extract_vocative("哇，那大佬能看看仓库链接吗") is None
    for ch in ("啊", "哦", "嗯", "喂", "诶"):
        assert extract_vocative(f"{ch}，你说什么") is None, ch


def test_single_char_name_still_works() -> None:
    """单字昵称必须还能过 —— 用户的例子 `球。` 就是单字。"""
    assert extract_vocative("球。今天xxx") == "球"


def test_rejects_verb_phrase() -> None:
    """实测噪声：`写代码，这我熟。`"""
    assert extract_vocative("写代码，这我熟.") is None
    assert extract_vocative("想吃鱼，谁请客") is None


def test_interjection_set_has_expected_members() -> None:
    assert "哇" in INTERJECTIONS
    assert "球" not in INTERJECTIONS


def test_verb_chars_has_expected_members() -> None:
    assert "写" in VERB_CHARS
    assert "做" in VERB_CHARS


# ---------------------------------------------------------------- 短呼语上限


def test_real_vocative_survives_length_limit() -> None:
    """**真实案例不得被长度门槛误杀**。

    `乌角鲨，你现在还有想伤害自己的念头吗`（18 字）——
    「乌角鲨」是用户在群里的旧昵称。
    """
    assert MAX_QUOTED_LEN >= 18
    quoted = "乌角鲨，你现在还有想伤害自己的念头吗"
    assert extract_vocative(quoted) == "乌角鲨"


def test_overlong_quote_is_skipped() -> None:
    """超长被引用文本直接跳过（长句开头的词基本不是称呼）。"""
    body = "乌角鲨，" + "很长的正文" * 10
    msgs = [
        _m("1", "甲", "x", "T1"),
        _m("2", "鱼鱼", "回应", "T2", reply_to="1", reply_summary=body),
    ]
    assert collect_evidence(msgs) == []


# ---------------------------------------------------------------- 词频过滤


def test_document_frequency_counts_messages() -> None:
    msgs = [
        {"text": "球。今天"}, {"text": "球。明天"}, {"text": "无关"},
    ]
    df = document_frequency({"球", "无关"}, msgs)
    assert df["球"] == 2
    assert df["无关"] == 1


def test_too_common_candidate_rejected() -> None:
    """出现率超过阈值 → 当普通词拒掉，理由 `too_common`。"""
    # 造 100 条消息，其中 50 条含「哇」（50% >> 2%）
    msgs = [{"text": "哇，好"} for _ in range(50)]
    msgs += [{"text": "无关内容"} for _ in range(50)]
    msgs.append(_m("1", "甲", "哇。今天", "T1"))
    msgs.append(_m("2", "鱼鱼", "回应", "T2", reply_to="1",
                   reply_summary="哇。今天"))
    ev = collect_evidence(msgs)
    # 「哇」是感叹词，规则层已拒 → 这里改用非感叹词的常见词验证
    assert ev == []

    common = [{"text": "好物推荐"} for _ in range(50)]
    common += [{"text": "无关"} for _ in range(50)]
    common.append(_m("1", "甲", "好物推荐。今天", "T1"))
    common.append(_m("2", "鱼鱼", "回应", "T2", reply_to="1",
                     reply_summary="好物推荐。今天"))
    ev2 = collect_evidence(common)
    claims, cands = build_claims(ev2, min_evidence=1, messages=common)
    reasons = {c["reason"] for c in cands}
    assert "too_common" in reasons or claims == []


def test_df_threshold_is_small() -> None:
    assert 0 < MAX_DF_RATIO <= 0.05


# ---------------------------------------------------------------- LLM 复核


def test_verify_returns_none_on_llm_failure() -> None:
    """LLM 不可用时返回 None（未复核）—— 调用方必须按「不建边」处理。"""
    from memory.services.alias_reply_verify import verify_candidates

    class Boom:
        def post(self, *a, **kw):
            raise RuntimeError("no relay")

    got = verify_candidates(["乌角鲨"], object(), client=Boom())
    assert got == [None], "失败必须是 None，不能是 True 也不能是 False"


def test_verify_empty_input() -> None:
    from memory.services.alias_reply_verify import verify_candidates

    assert verify_candidates([], object()) == []


def test_parse_bool_array() -> None:
    from memory.services.alias_reply_verify import _parse_bool_array

    assert _parse_bool_array("[true, false]") == [True, False]
    assert _parse_bool_array('```json\n[true]\n```') == [True]
    assert _parse_bool_array("不是 JSON") == []
    assert _parse_bool_array('[1, 2]') == []
