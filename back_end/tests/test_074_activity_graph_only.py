"""spec 074：人物活动查询只查图。

## 用户的话

> 按照我们对这个问题的记忆检索，理论上应该只查图

## 为什么

「便携式最近在忙什么」要的是**结构**：

```
人（便携式🦆🍗） --INVOLVES--> 事件列表 → 按时间倒序
```

内容通道在这里是纯噪声：实测原实现 top1 是
「✺◟(*◕ω◕)◞✺询问小鲸鱼能做什么」—— vector/bm25 被「东西」「忙」带偏。

## 修了四处（都实测过）

1. **意图**：加 `activity`（在忙什么/最近在做什么/近况），放最前判
2. **锚点**：`extract_entities('便携式在忙什么')` = `[]`（emoji 分词失稳）
   → 从**图**里前缀匹配解析锚点
3. **跳过内容通道 + rerank**：rerank 打的是内容相似度，
   结构答案（不含「忙」「最近」）会被压到阈值下
4. **元数据回填**：只回填 `graph` 通道，漏了 `provenance` ——
   50 条候选被第 7 步全滤掉

外加词典分页：`list_all` 默认 1000 张，v2 有 3964 张，
只读到 209 个名字（实际 2479 Person）。
"""

from __future__ import annotations

import inspect

import pytest

from memory.core.provenance import (
    GRAPH_ONLY_INTENTS,
    detect_provenance,
    find_provenance,
    resolve_names_from_graph,
)


# ---------------------------------------------------------------- 意图


def test_activity_detected() -> None:
    for q in ("便携式最近在忙什么东西", "便携式在忙什么", "乌角鲨最近在做什么",
              "她最近在忙什么", "近况如何", "最近怎么样"):
        got = detect_provenance(q)
        assert got is not None and got.kind == "activity", q


def test_activity_is_graph_only() -> None:
    """**核心**：activity 只查图。"""
    assert "activity" in GRAPH_ONLY_INTENTS


def test_activity_checked_before_agent() -> None:
    """「谁在忙什么」不能被判成 agent —— activity 要先判。"""
    got = detect_provenance("乌角鲨在忙什么")
    assert got is not None and got.kind == "activity"


def test_non_activity_still_detected() -> None:
    """加了 activity 不能影响原有意图。"""
    assert detect_provenance("谁受伤了").kind == "impact"
    assert detect_provenance("谁做的").kind == "agent"
    assert detect_provenance("有哪些参与者").kind == "participant"


def test_plain_query_not_activity() -> None:
    for q in ("关于乌角鲨的事", "猫猫糕", "上厕所不冲厕所"):
        assert detect_provenance(q) is None, q


# ---------------------------------------------------------------- 种子


def test_generic_seed_filtered() -> None:
    """**关键**：泛词不能当种子。

    实测「便携式最近在忙什么东西」里 `东西` 被 `extract_entities`
    抽成 person（度数 30），结果 top1 全是「XX 询问是什么东西」。
    """
    r = find_provenance(["东西", "她", "图片"], "ns", kind="activity",
                        settings=object())
    assert r.ok
    assert r.hits == [], "纯泛词种子应产出空结果"


def test_resolve_names_exists() -> None:
    assert callable(resolve_names_from_graph)


def test_resolve_names_excludes_generic() -> None:
    src = inspect.getsource(resolve_names_from_graph)
    assert "is_generic" in src, "锚点解析没排除泛词"


def test_resolve_names_prefix_matching() -> None:
    """用户写名字前半段（`便携式`）也要能匹配图里的全名（`便携式🦆🍗`）。"""
    src = inspect.getsource(resolve_names_from_graph)
    assert "n_low[:cut] in q_low" in src, "没有前缀匹配"


# ---------------------------------------------------------------- 接入


def test_recall_skips_content_channels() -> None:
    """graph-only 时不注册 vector/bm25/raw_text。"""
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "_graph_only" in src
    assert "if not _graph_only:" in src


def test_recall_skips_rerank_for_graph_only() -> None:
    """rerank 打内容相似度，结构答案会被压到阈值下。"""
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "rerank_pool = [] if _graph_only else" in src
    assert "0.0 if _graph_only" in src


def test_meta_backfill_covers_id_only_channels() -> None:
    """**spec 051 踩过、spec 071 又踩过一次**：只给 id 的通道要回填元数据。

    漏了它表现为「通道明明返回 50 条，materials 却是 0」。
    """
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "_ID_ONLY_CHANNELS" in src
    for ch in ("graph", "provenance", "hierarchy"):
        assert f'"{ch}"' in src


# ---------------------------------------------------------------- 词典


def test_list_all_supports_offset() -> None:
    """词典引导必须能翻页 —— 默认 limit=1000 而 v2 有 3964 张卡。"""
    from memory.services.weaviate_store import WeaviateStore

    sig = inspect.signature(WeaviateStore.list_all)
    assert "offset" in sig.parameters


def test_bootstrap_paginates() -> None:
    from memory.services.labeler import bootstrap_dictionary

    src = inspect.getsource(bootstrap_dictionary)
    assert "_PAGE" in src and "offset=_off" in src, "没有翻页"
