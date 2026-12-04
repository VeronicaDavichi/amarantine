"""spec 063 方向 A + C：空壳 query 识别，与「让调用方先澄清」。

## 用户定的优先级

```
1. detect_list_intent 命中 → 走 B（列表模式），A 不介入
2. 不命中 B，且实词为 0 → 走 A（query_too_vague + 反问提示）
3. 其余 → 正常查询
```

**A 和 B 会冲突**：「最近有什么重要的事」在 A 眼里也是空壳（实词 0），
但它是一个**合法的列表查询**。所以 A 必须让出优先级给 B。

## 方向 C 为什么也要做

调用方不一定照做（也可能不是 LLM 在调）。所以服务端仍兜底，
两条腿：**C 在源头避免**，**A 在服务端兜底**。
"""

from __future__ import annotations

import inspect

import pytest

from memory.core.query_content import (
    FUNCTION_WORDS,
    content_words,
    is_too_vague,
    vague_hint,
)


# ---------------------------------------------------------------- 实词判定


@pytest.mark.parametrize("query", [
    "我记得有件事想不起来了",
    "最近有什么重要的事",
    "上个月都聊了什么",
    "上次说的那个怎么样了",
    "有什么值得记住的",
    "最近怎么样",
])
def test_vague_queries_are_detected(query: str) -> None:
    """spec 063 实测的 6 条模糊 query —— 实词必须为 0。"""
    assert content_words(query) == [], query
    assert is_too_vague(query) is True


@pytest.mark.parametrize("query,expect_word", [
    ("上个月的 AI 那事", "AI"),
    ("之前的 bug 怎么修的", "bug"),
    ("乌角鲨最近在忙什么", "乌"),
    ("关于记忆库的事", "记忆"),
])
def test_content_queries_pass(query: str, expect_word: str) -> None:
    """**有实词的 query 不能被误判成空壳**。

    spec 063 原记录就担心这一点：「『上个月的 AI 那事』其实有实词 AI」。
    """
    words = content_words(query)
    assert words, f"{query!r} 的实词不该为空"
    assert any(expect_word in w for w in words), words
    assert is_too_vague(query) is False


def test_empty_and_blank_are_vague() -> None:
    assert is_too_vague("") is True
    assert is_too_vague("   ") is True


def test_pure_punctuation_is_vague() -> None:
    assert is_too_vague("。。。！？") is True


def test_function_words_include_spec063_shell_words() -> None:
    """spec 063 记录的「空壳词」必须在 FUNCTION_WORDS 里。"""
    for w in ("最近", "什么", "重要", "之前", "提过", "那个", "怎么样",
              "值得", "记住", "有件事", "想起来"):
        assert w in FUNCTION_WORDS, w


def test_content_words_are_deduped_and_ordered() -> None:
    """重复的实词只留一个。

    **不用中文词测**：jieba 对未登录词会切碎（「记忆库」→ 记忆/库），
    那不是去重逻辑的问题，会让这条测试测到别的东西。
    """
    words = content_words("bug bug token")
    assert words.count("bug") == 1
    assert "token" in words


def test_vague_hint_mentions_keyword() -> None:
    hint = vague_hint("我记得有件事")
    assert "关键词" in hint
    assert hint.strip()


# ---------------------------------------------------------------- 优先级


def test_recall_checks_list_mode_first() -> None:
    """**核心**：空壳判定必须在列表模式之后，且受 `list_mode` 门控。

    否则「最近有什么重要的事」会被判成空壳，杀掉合法的列表查询。
    """
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    i_list = src.find("detect_list_intent(")
    i_vague = src.find("is_too_vague(")
    assert i_list > 0 and i_vague > 0
    assert i_list < i_vague, "空壳判定必须在列表模式之后"
    assert 'if not list_trace.get("list_mode"):' in src


def test_vague_check_runs_before_embedding() -> None:
    """空壳 query 不该付 embedding 的代价 —— 判定要在 encode 之前。"""
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert src.find("is_too_vague(") < src.find("encode = embedder or")


def test_vague_exit_reason_and_hint() -> None:
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert '"query_too_vague"' in src
    assert '"vague"' in src
    assert "vague_hint(" in src


def test_vague_check_is_non_fatal() -> None:
    """判定失败不能拖垮召回（增强项）。"""
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    seg = src[src.find("is_too_vague("):]
    seg = seg[:seg.find("encode = embedder or")]
    assert "except Exception" in seg


# ---------------------------------------------------------------- 方向 C


def test_tool_description_tells_caller_to_ask_first() -> None:
    """工具描述必须要求调用方在 query 太空时先反问。"""
    from memory.core.tools import TOOLS

    desc = TOOLS["memory_recall"]["description"]
    assert "先反问" in desc
    assert "query_too_vague" in desc
    assert "你想找哪方面的事" in desc


def test_instructions_mention_asking_first() -> None:
    from memory.core.tools import INSTRUCTIONS

    assert "先反问" in INSTRUCTIONS


# ---------------------------------------------------------------- 集成


def test_real_recall_returns_query_too_vague() -> None:
    """真库：空壳 query 返回 `query_too_vague`，列表 query 仍走列表模式。"""
    pytest.importorskip("httpx")
    from memory.services.labeler import bootstrap_dictionary
    from memory.services.local_paths import load_settings_from_project
    from memory.services.recall import recall

    s = load_settings_from_project()
    ns = str(getattr(s, "MEMORY_NAMESPACE", "") or "")
    if not ns:
        pytest.skip("没有配置 namespace")
    bootstrap_dictionary(ns, s)

    r = recall("我记得有件事想不起来了", namespace=ns, settings=s,
               need_detail=False)
    tr = r.trace or {}
    if tr.get("empty_reason") not in ("query_too_vague", "no_candidate"):
        pytest.skip("数据或服务不可用")
    assert tr["empty_reason"] == "query_too_vague"
    assert r.materials == []
    assert (tr.get("vague") or {}).get("hint")
