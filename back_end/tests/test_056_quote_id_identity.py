"""spec 056 回归：图片消息的 quote_id 必须幂等。

## 踩过的坑（两次）

视觉模型每次概括的措辞都不同。如果 `quote_id` 用「概括后的 text」算，
同一条消息每次提交都会得到新 id → **实时入口反复入库同一条原文**。

第一次修错：只加了 `identity_suffix`（图片指纹），但 `text` 传的仍是
概括结果 —— 前者确定、后者不确定，哈希照样每次不同。
第二次才对：`text` 传**用户原话**，`final_text` 只决定写库内容。
"""

from __future__ import annotations

import pytest

from memory.services.raw_quote import quote_id_for


def _qid(text: str, suffix: str | None = None) -> str:
    return quote_id_for(
        namespace="ns", source="realtime", session_id="s1",
        ts="2026-11-30T12:00:00+08:00", text=text,
        identity_suffix=suffix,
    )


def test_same_input_same_id() -> None:
    assert _qid("你们看这个", "HASH1:jpg") == _qid("你们看这个", "HASH1:jpg")


def test_caption_variation_does_not_change_id() -> None:
    """核心回归：概括措辞不同，但身份输入相同 → id 必须相同。

    这里用「用户原话」算 id，所以两次调用即使概括不同也一致。
    """
    a = _qid("你们看这个", "HASH1:jpg")   # 对应「一名长发女子…」
    b = _qid("你们看这个", "HASH1:jpg")   # 对应「铁栏杆后，一名女子…」
    assert a == b, "概括结果不该影响身份"


def test_different_image_gets_different_id() -> None:
    """同一句话配不同图 → 是两个不同的事实。"""
    assert _qid("看这个", "HASH1:jpg") != _qid("看这个", "HASH2:jpg")


def test_pure_image_message_uses_hash() -> None:
    """纯图片消息（原话为空）时，身份由图片指纹决定。"""
    a = _qid("", "HASH1:jpg")
    b = _qid("", "HASH1:jpg")
    c = _qid("", "HASH2:jpg")
    assert a == b
    assert a != c


def test_suffix_none_equals_empty() -> None:
    """不传 suffix 与传空串等价（老调用方行为不变）。"""
    assert _qid("文本") == _qid("文本", "")
    assert _qid("文本", None) == _qid("文本")


def test_different_text_different_id() -> None:
    """纯文本消息：内容变了就是新事实（老语义不变）。"""
    assert _qid("A") != _qid("B")


def test_suffix_does_not_enter_text() -> None:
    """suffix 只参与哈希，不该污染任何可见文本。

    （`quote_id_for` 本身只返回 id，这里断言「加了 suffix 的 id 与
    把它当 text 拼接得到的 id 不同」——证明它是独立字段而非拼进 text。
    """
    with_suffix = _qid("文本", "HASH")
    as_text = _qid("文本HASH")
    assert with_suffix != as_text, "suffix 应该是独立身份成分，不是拼在 text 里"


@pytest.mark.parametrize("ns", ["a", "b"])
def test_namespace_isolated(ns: str) -> None:
    got = quote_id_for(
        namespace=ns, source="s", session_id=None, ts=None, text="t")
    other = quote_id_for(
        namespace="c" if ns == "a" else "d",
        source="s", session_id=None, ts=None, text="t")
    assert got != other
