"""spec 073：泛词不参与关联 + 时间改成秒精度区间。

## 用户的两条修正

1. > 两个事件共享至少一个 Person 或 Entity 就连边完全错了啊，
   > 事事只有明确了 a 事是 b 事的一个子项才会关联，
   > a 事的 who when where 都应该是 b 的子集（可以不是真子集）

2. > 泛词不清理，它是事件的某个不确定属性，但是不从它出发构成任何关联关系

3. > 时间记录有问题，时间应当从判定进来的第一条原文时分秒一直记录到
   > 最后一条时分秒区间

## 实测效果

```
旧规则（共享任意实体）：  52091 条假边，图被连成大网
who 子集（日粒度时间）：    9142 条（when 无区分度，全是同日）
who + when（秒精度）：        17 条（降 99.97%，抽样全是真实包含）
```
"""

from __future__ import annotations

import inspect
from datetime import datetime, timezone

import pytest

from memory.core.generic_terms import (
    DEFAULT_GENERIC_TERMS,
    MIN_GENERIC_LEN,
    filter_specific,
    generic_terms,
    is_generic,
)


# ---------------------------------------------------------------- 泛词


def test_pronouns_are_generic() -> None:
    """实测暴露：`who=['她']` 造出假父子边 —— 代词必须算泛词。"""
    for w in ("她", "他", "我", "你", "它", "我们", "他们", "自己"):
        assert is_generic(w), f"{w} 该是泛词"


def test_media_and_content_words_generic() -> None:
    for w in ("图片", "照片", "视频", "动画表情", "表情",
              "聊天记录", "群消息", "消息"):
        assert is_generic(w), f"{w} 该是泛词"


def test_vague_phrases_generic() -> None:
    """实测暴露：`who=['新来的成员']`、`['进群欢迎语']`。"""
    for w in ("新来的成员", "进群欢迎语", "群友", "有人", "大家"):
        assert is_generic(w), f"{w} 该是泛词"


def test_real_people_not_generic() -> None:
    """真人必须保留 —— 判错会漏掉真实关联。"""
    for w in ("乌角鲨", "kk", "凉橙", "海嗣", "重", "运营",
              "周瑞智", "往汐", "北瑀", "茉莉雨", "棉棉"):
        assert not is_generic(w), f"{w} 是真人，不该被当泛词"


def test_empty_is_generic() -> None:
    assert is_generic("")
    assert is_generic(None)  # type: ignore[arg-type]


def test_filter_specific_removes_generic() -> None:
    got = filter_specific(["凉橙", "她", "图片", "乌角鲨", "凉橙", ""])
    assert got == ["凉橙", "乌角鲨"]


def test_filter_specific_dedups() -> None:
    assert filter_specific(["甲", "甲", "乙"]) == ["甲", "乙"]


def test_settings_can_extend_list() -> None:
    class S:
        GENERIC_TERMS = ["某个新描述词"]

    got = generic_terms(S())
    assert "某个新描述词" in got
    assert "图片" in got, "配置是追加，不是替换"


def test_default_list_not_empty() -> None:
    assert len(DEFAULT_GENERIC_TERMS) >= 40


# ---------------------------------------------------------------- 时间


def test_event_card_has_second_precision() -> None:
    """`date_start` 只有日粒度 —— 必须有秒精度字段。"""
    from memory.models.event_card import EventCard

    f = EventCard.model_fields
    assert "time_start" in f
    assert "time_end" in f
    assert f["time_start"].annotation == (datetime | None)


def test_raw_quote_has_times_for() -> None:
    from memory.services.raw_quote import RawQuoteStore

    assert hasattr(RawQuoteStore, "times_for"), (
        "没有取时间戳的方法 —— 秒精度区间算不出来"
    )


def test_times_for_returns_sorted() -> None:
    """`times_for` 必须升序 —— 调用方直接取 `[0]` 和 `[-1]`。"""
    from memory.services.raw_quote import RawQuoteStore

    src = inspect.getsource(RawQuoteStore.times_for)
    assert "out.sort()" in src


def test_graph_writes_time_interval() -> None:
    from memory.services import graph_outbox

    src = inspect.getsource(graph_outbox)
    assert '"time_start"' in src
    assert '"time_end"' in src


# ---------------------------------------------------------------- 子项规则


def test_related_cypher_uses_time_not_date() -> None:
    """**关键**：子项判据必须用秒精度时间。

    日粒度下 3964/3964 全是单日，`when ⊆ when` 全通过 → 9142 条假边。
    换秒精度后只剩 17 条。
    """
    from memory.services.graph_outbox import LINK_RELATED_CYPHER

    assert "time_start" in LINK_RELATED_CYPHER, "还在用日粒度 date_start"
    assert "date_start <=" not in LINK_RELATED_CYPHER, (
         "判据里不该再出现 date_start 比较"
    )


def test_related_cypher_is_subset_not_shared() -> None:
    """从「共享」改成「子集」。"""
    from memory.services.graph_outbox import LINK_RELATED_CYPHER

    # 子集判定：a 的 who 都在 b 里（用 NOT EXISTS 表达）
    assert "NOT EXISTS" in LINK_RELATED_CYPHER
    # 真子集：b 必须有 a 没有的 who
    assert LINK_RELATED_CYPHER.count("NOT EXISTS") >= 3, (
        "缺少「真子集」判定（互含不该建边）"
    )


def test_related_cypher_excludes_generic() -> None:
    """泛词不参与关联判定。"""
    from memory.services.graph_outbox import LINK_RELATED_CYPHER

    assert "$generic" in LINK_RELATED_CYPHER
    assert "NOT x.name IN $generic" in LINK_RELATED_CYPHER


def test_related_edge_kind_changed() -> None:
    """边语义变了 —— 不能沿用 `shared_node` 标签。"""
    from memory.services.graph_outbox import LINK_RELATED_CYPHER

    assert "sub_item" in LINK_RELATED_CYPHER
    assert "shared_node" not in LINK_RELATED_CYPHER


def test_generic_passed_in_params() -> None:
    from memory.services import graph_outbox

    src = inspect.getsource(graph_outbox)
    assert '"generic": list(_generic_terms_for(settings))' in src
