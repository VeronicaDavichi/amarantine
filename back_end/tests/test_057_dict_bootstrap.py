"""spec 057：词典引导 —— 冷启动不再死锁、人不再被标成物。"""

from __future__ import annotations

import pytest

from memory.services.identity import KIND_PERSON, classify_identity_name
from memory.services.labeler import (
    PLACEHOLDER_OVERRIDE_MIN_FREQ,
    _extract_with_jieba,
    _split_persons_entities,
    reset_dictionary,
)


@pytest.fixture(autouse=True)
def clean_dict():
    """词典是进程级全局状态 —— 每条测试后必须撤。"""
    reset_dictionary()
    yield
    reset_dictionary()


# ---------------------------------------------------------------- 分流


def test_split_puts_real_names_in_persons() -> None:
    persons, others = _split_persons_entities(["乌角鲨", "凉橙", "海嗣"])
    assert set(persons) >= {"乌角鲨", "凉橙", "海嗣"}
    assert others == []


def test_split_puts_services_in_others() -> None:
    persons, others = _split_persons_entities(["钉钉小秘书", "AI助理"])
    assert persons == []
    assert set(others) == {"钉钉小秘书", "AI助理"}


def test_split_high_freq_placeholder_becomes_person() -> None:
    """`kk` 被判 placeholder，但出现频次高 → 应当作人。"""
    assert classify_identity_name("kk")[0] != KIND_PERSON, "前提：当前判 placeholder"
    persons, others = _split_persons_entities({"kk": PLACEHOLDER_OVERRIDE_MIN_FREQ})
    assert "kk" in persons


def test_split_low_freq_placeholder_stays_other() -> None:
    persons, others = _split_persons_entities({"kk": 1})
    assert "kk" not in persons
    assert "kk" in others


def test_split_accepts_plain_list() -> None:
    """不带频次时，placehloder 一律不进 persons（无法证明它是名字）。"""
    persons, _others = _split_persons_entities(["kk", "乌角鲨"])
    assert "乌角鲨" in persons
    assert "kk" not in persons


def test_split_strips_leading_conj() -> None:
    persons, _ = _split_persons_entities(["和小王"])
    assert persons == ["小王"]


def test_split_empty_input() -> None:
    assert _split_persons_entities([]) == ([], [])
    assert _split_persons_entities({}) == ([], [])


# ---------------------------------------------------------------- 效果验证


def test_persons_loaded_as_nr_extracts_person() -> None:
    """核心验收（D1）：灌入 persons 后能抽出人。"""
    from memory.services.labeler import load_entity_dictionary

    load_entity_dictionary(persons=["乌角鲨"])
    ents = _extract_with_jieba("乌角鲨在群里发了图片")
    assert ents, "灌了词典还抽不出来"
    assert any(e.name == "乌角鲨" and e.kind == "person" for e in ents), \
        f"期望 乌角鲨(person)，实际 {[(e.name, e.kind) for e in ents]}"


def test_entities_loaded_as_nz_is_not_person() -> None:
    """标成 nz 的东西不该变成 person（D2）。"""
    from memory.services.labeler import load_entity_dictionary

    load_entity_dictionary(entities=["西伯利亚"])
    ents = _extract_with_jieba("西伯利亚太冷了")
    assert not any(e.kind == "person" for e in ents), \
        f"nz 词被当成人：{[(e.name, e.kind) for e in ents]}"


def test_all_nz_regression_avoided() -> None:
    """回归：不能再用「全标 nz」的做法。

    旧行为下 `乌角鲨在群里发了图片` → `乌角鲨(topic)`。
    现在按分类灌之后必须是 `person`。
    """
    from memory.services.labeler import load_entity_dictionary

    load_entity_dictionary(persons=["乌角鲨"], entities=[])
    ents = _extract_with_jieba("乌角鲨在群里发了图片")
    kinds = {e.kind for e in ents if e.name == "乌角鲨"}
    assert kinds == {"person"}, f"期望 person，实际 {kinds}"
