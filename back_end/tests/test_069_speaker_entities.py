"""spec 069 A：说话人从前缀直达，不走 jieba。

## 为什么需要

实测：卡片有 `xxx：` 前缀的占 94.5%，但 `entity_names` 只覆盖其中 4%
（4920 个说话人里 4724 个丢了）。jieba 对「带括号后缀的昵称」几乎全失效：

    海嗣（考驾照/减肥中）  → ['海嗣', '考驾照']   切开
    kk（周末不在）        → （空）              全丢
    胖吉小猫活力满满版     → （空）              全丢
"""

from __future__ import annotations

import pytest

from memory.core.speaker import NOT_A_SPEAKER, parse_speaker, split_speaker


# ---------------------------------------------------------------- 前缀解析


def test_parse_basic() -> None:
    assert parse_speaker("鱼鱼子：今天好累") == "鱼鱼子"


def test_parse_english_colon() -> None:
    assert parse_speaker("鱼鱼子: 今天好累") == "鱼鱼子"


def test_parse_no_prefix() -> None:
    assert parse_speaker("今天好累") == ""


def test_parse_empty() -> None:
    assert parse_speaker("") == ""
    assert parse_speaker(None) == ""  # type: ignore[arg-type]


def test_parse_keeps_brackets_and_emoji() -> None:
    """**核心**：括号后缀、emoji 都完整保留 —— 这正是 jieba 丢掉的部分。"""
    assert parse_speaker("海嗣（考驾照/减肥中）：hi") == "海嗣（考驾照/减肥中）"
    assert parse_speaker("索琳家的🐟：新人来了") == "索琳家的🐟"
    assert parse_speaker("kk（周末不在）：在吗") == "kk（周末不在）"


def test_parse_rejects_system_prompts() -> None:
    """系统提示不是人 —— 注进人实体会污染图。"""
    for text in NOT_A_SPEAKER:
        assert parse_speaker(f"{text}：xxx") == "", f"{text} 被当成人了"


def test_parse_long_prefix_rejected() -> None:
    """超过 30 字符不像名字（可能是整句）。"""
    long_name = "很" * 31
    assert parse_speaker(f"{long_name}：内容") == ""


def test_parse_multiline_not_merged() -> None:
    """多行文本不能把两行拼成一个前缀。"""
    assert parse_speaker("第一行\n第二行：内容") == ""


def test_split_speaker() -> None:
    name, rest = split_speaker("鱼鱼子：今天好累")
    assert name == "鱼鱼子"
    assert rest == "今天好累"


def test_split_speaker_no_prefix() -> None:
    name, rest = split_speaker("今天好累")
    assert name == ""
    assert rest == "今天好累"


def test_split_strips_colon_from_rest() -> None:
    """拆出来的正文不含前缀冒号。"""
    _, rest = split_speaker("甲：乙：丙")
    assert not rest.startswith("：")


# ---------------------------------------------------------------- 注入合并


def _labels(summary: str):
    from memory.services.labeler import label_by_rules

    return label_by_rules(summary)


def test_merge_adds_speaker_as_person() -> None:
    from memory.services.labeler import merge_speaker_entities

    labels = _labels("今天开会讨论方案")
    merged = merge_speaker_entities(labels, ["鱼鱼子"])
    names = {e.name: e.kind for e in merged.entities}
    assert names.get("鱼鱼子") == "person"


def test_merge_handles_bracketed_name() -> None:
    """带括号的昵称（jieba 抽不出来的那种）必须能注入成功。"""
    from memory.services.labeler import merge_speaker_entities

    labels = _labels("随便一句话")
    merged = merge_speaker_entities(labels, ["海嗣（考驾照/减肥中）"])
    names = [e.name for e in merged.entities]
    assert "海嗣（考驾照/减肥中）" in names


def test_merge_does_not_duplicate() -> None:
    from memory.services.labeler import merge_speaker_entities

    labels = _labels("张三说他明天来")
    # 先确认 jieba 抽到了张三（若没抽到，这条断言会提示换样例）
    if not any(e.name == "张三" for e in labels.entities):
        pytest.skip("jieba 没抽出张三，换样例再测去重")
    merged = merge_speaker_entities(labels, ["张三"])
    n = sum(1 for e in merged.entities if e.name == "张三")
    assert n == 1, f"张三被重复加了 {n} 次"


def test_merge_empty_speakers_returns_same() -> None:
    from memory.services.labeler import merge_speaker_entities

    labels = _labels("今天开会")
    assert merge_speaker_entities(labels, []) is labels
    assert merge_speaker_entities(labels, None) is labels


def test_merge_skips_blank_and_long() -> None:
    from memory.services.labeler import merge_speaker_entities

    labels = _labels("随便")
    before = len(labels.entities)
    merged = merge_speaker_entities(labels, ["", "   ", "很" * 31])
    assert len(merged.entities) == before


def test_merge_dedupes_within_speakers() -> None:
    from memory.services.labeler import merge_speaker_entities

    labels = _labels("随便")
    merged = merge_speaker_entities(labels, ["甲", "甲", "甲"])
    n = sum(1 for e in merged.entities if e.name == "甲")
    assert n == 1


def test_merge_keeps_types_and_actions() -> None:
    """合并实体不能丢掉 types / actions（它们参与后续逻辑）。"""
    from memory.services.labeler import merge_speaker_entities

    labels = _labels("张三决定项目A延期到六月")
    merged = merge_speaker_entities(labels, ["李四"])
    assert merged.types == labels.types
    assert len(merged.actions) == len(labels.actions)
