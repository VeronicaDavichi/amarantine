"""spec 071 复盘：给 Weaviate 加 `actions` 字段。

## 为什么

重建图时发现：`actions` **从来没落过 Weaviate**，只在 EventCard 里待过一次
就被写进图。于是「只清图从卡重建」永久丢掉了 ACTION 层
（实测 1160 条边 + 24 个节点，占总边 4.2%）。

损失根源不是操作失误，是**重建所需的信息没全部落在卡上**。

## 格式选择

Weaviate 的 `text[]` 只能存字符串，而 action 是结构体。所以每个元素
存一个 JSON 字符串，而不是拆成三个数组（`verbs[]` / `patients[]` /
`primaries[]`）—— 拆开要靠下标对齐，少写一个就**静默错位**。
"""

from __future__ import annotations

import json

from memory.models.event_card import Action
from memory.services.weaviate_store import (
    SCHEMA_PROPERTIES,
    _encode_actions,
    decode_actions,
)


# ---------------------------------------------------------------- schema


def test_actions_in_schema() -> None:
    names = {p["name"] for p in SCHEMA_PROPERTIES}
    assert "actions" in names, "schema 里没有 actions —— 重建图还会丢"


def test_actions_is_text_array() -> None:
    got = [p for p in SCHEMA_PROPERTIES if p["name"] == "actions"]
    assert got and got[0]["dataType"] == ["text[]"]


# ---------------------------------------------------------------- 编解码


def test_encode_basic() -> None:
    acts = [Action(verb="发布", patient="公告", primary=True)]
    out = _encode_actions(acts)
    assert len(out) == 1
    got = json.loads(out[0])
    # spec 071 补：加了 subject（主格）。构造 Action 时没给就是 None。
    assert got == {"verb": "发布", "subject": None,
                   "patient": "公告", "primary": True}


def test_encode_empty() -> None:
    assert _encode_actions([]) == []
    assert _encode_actions(None) == []


def test_encode_skips_empty_verb() -> None:
    """没有动词的 action 没信息量，跳过。

    注意：`Action(verb="")` 会被 pydantic 拒（verb 有 min_length），
    所以这里用 `model_construct` 绕过校验构造一个畸形对象 ——
    模拟「上游传了空 verb」的情况。
    """
    bad = Action.model_construct(verb="", patient="x", primary=True)
    assert _encode_actions([bad]) == []


def test_decode_roundtrip() -> None:
    acts = [
        Action(verb="发布", patient="公告", primary=True),
        Action(verb="讨论", patient=None, primary=False),
    ]
    back = decode_actions(_encode_actions(acts))
    assert len(back) == 2
    assert back[0]["verb"] == "发布"
    assert back[0]["patient"] == "公告"
    assert back[0]["primary"] is True
    assert back[1]["patient"] is None


def test_decode_empty() -> None:
    assert decode_actions([]) == []
    assert decode_actions(None) == []


def test_decode_tolerates_bad_json() -> None:
    """单条坏 JSON 只丢那一条，不影响其它。"""
    raw = ['not json', '{"verb": "ok"}', '{"no_verb": true}']
    got = decode_actions(raw)
    assert len(got) == 1
    assert got[0]["verb"] == "ok"


def test_decode_fills_defaults() -> None:
    got = decode_actions(['{"verb": "x"}'])
    assert got[0]["patient"] is None
    assert got[0]["primary"] is False


def test_single_element_self_contained() -> None:
    """**设计断言**：每个元素自包含，不靠下标对齐。

    拆成三个数组时，少写一个就整条错位且静默。
    这里断言「第二个元素的 verb 就在第二个元素里」。
    """
    acts = [
        Action(verb="甲", patient="p1", primary=True),
        Action(verb="乙", patient=None, primary=False),
    ]
    raw = _encode_actions(acts)
    assert json.loads(raw[1])["verb"] == "乙"
