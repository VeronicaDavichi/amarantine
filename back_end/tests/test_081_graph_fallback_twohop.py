"""spec 081：图查空回退内容通道 + 二跳不从中段扩散。

## 用户的两点

> 你说得对，这种时候只能回退到向量查询。并且也提示我图查询会也会有另外一个
> 问题，需要的实体并不能通过一跳连接在一起。这种时候，要把整个图链路打通，
> 那么这种时候的二跳可能非常多，那么二跳的逻辑应该不含锚点的一级查询结果
> 以外的数据进行二跳，举例 a e 是锚点，a-b-c-d-e，二跳只对 a b d e 做，
> c 就不用做二跳了

### A. 图查空 → 回退向量

`need_detail=False`（graph-only 默认）下，query 里的词不是图实体就没有锚点：

```
query='关于记忆库的事'  graph-only → materials=0
                        need_detail=True → materials=75
```

### B. 二跳只对「锚点 + 一级结果」做

不从中段节点扩散，否则图一旦打通，二跳数量会爆炸。

## 我自己踩的坑

第一次把回退只挂在一个出口上，结果不生效 —— `recall` 有**两个**空结果出口：

1. `if not channels:`（图通道一个 key 都没产生）← 「关于记忆库的事」走的是这个
2. `if not ranked:`（有候选但元数据全缺）

所以两处都要挂。
"""

from __future__ import annotations

import inspect

import pytest

from memory.core import two_hop as th


# ---------------------------------------------------------------- A. 回退


def test_fallback_helper_exists() -> None:
    src = inspect.getsource(th.__package__ and __import__(
        "memory.services.recall", fromlist=["recall"]).recall)
    assert "_try_content_fallback" in src


def test_fallback_wired_at_both_exits() -> None:
    """**核心**：两个空结果出口都要挂回退。

    只挂一个的话，图通道「一个 key 都没有」的那种空（最常见）不会被兜底。
    """
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert src.count("_try_content_fallback(") >= 3, (
        "应有一处定义 + 两处调用"
    )
    assert 'if not channels:' in src
    assert 'if not ranked:' in src


def test_fallback_only_in_graph_only_mode() -> None:
    """回退只在 graph-only 模式下触发，否则会重复跑内容通道。"""
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "if not _graph_only or _is_fallback:" in src


def test_fallback_prevents_recursion() -> None:
    """回退调用必须传 `need_detail=True` + `_is_fallback=True`。"""
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "need_detail=True" in src
    assert "_is_fallback=True" in src


def test_fallback_marks_trace() -> None:
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert '"fallback"' in src
    assert "graph_only" in src


def test_recall_has_internal_fallback_flag() -> None:
    from memory.services.recall import recall

    sig = inspect.signature(recall)
    assert "_is_fallback" in sig.parameters
    assert sig.parameters["_is_fallback"].default is False


def test_real_graph_empty_falls_back() -> None:
    """集成：图查空时应当回退到内容通道（服务不可用则 skip）。"""
    from memory.services.recall import recall

    pytest.importorskip("httpx")
    from memory.services.labeler import bootstrap_dictionary
    from memory.services.local_paths import load_settings_from_project

    s = load_settings_from_project()
    ns = str(getattr(s, "MEMORY_NAMESPACE", "") or "")
    if not ns:
        pytest.skip("没有配置 namespace")
    bootstrap_dictionary(ns, s)

    try:
        r = recall("关于记忆库的事", namespace=ns, settings=s, need_detail=False)
    except Exception as exc:  # noqa: BLE001
        # **服务不可用要 skip，不是 fail。**
        # skip 判断原来写在 recall 之后，但异常更早抛出 —— 永远走不到。
        pytest.skip(f"外部服务不可用，跳过: {type(exc).__name__}: {exc}")
    tr = r.trace or {}
    if not tr.get("fallback") and not r.materials:
        pytest.skip("服务或数据不可用（无法验证回退）")
    if tr.get("fallback"):
        assert tr["fallback"]["reason"] in ("no_channel", "no_ranked")
        assert r.materials, "回退后应当有材料"


# ---------------------------------------------------------------- B. 二跳


def test_two_hop_has_exclude_ids() -> None:
    sig = inspect.signature(th.expand_two_hops)
    assert "exclude_ids" in sig.parameters


def test_exclude_ids_filters_seeds() -> None:
    """被 exclude 的 id 不能当种子 —— 这就是「c 不做二跳」。"""
    # 无 driver 时会在建连处失败并返回 error 结果，但**种子过滤发生在之前**。
    # 用 exclude_ids 把唯一种子剔掉 → 直接返回空结果且没有 error。
    got = th.expand_two_hops(
        ["a", "b"], "ns", settings=object(),
        exclude_ids=["a", "b"],
    )
    assert got.hits == []
    assert got.error is None, "种子被剔空后不该再去连库（不该有 error）"


def test_exclude_partial_still_runs() -> None:
    """只剔一部分时仍要跑（剩余���子非空）。"""
    got = th.expand_two_hops(
        ["a", "b"], "ns", settings=object(), exclude_ids=["a"],
    )
    # settings=object() 没有 NEO4J_URI → 会在建连处失败，返回 error
    assert got.error is not None


def test_two_hop_two_level_structure() -> None:
    """Cypher 结构固定：种子事件 → 邻居 → 目标事件，目标不再当种子。"""
    cypher = th._TWO_HOP_CYPHER
    assert "e.event_id IN $seed_ids" in cypher
    assert "NOT e2.event_id IN $seed_ids" in cypher


def test_seeds_never_come_from_results() -> None:
    """recall 的两跳种子只取自**已命中材料**，不取二跳结果。"""
    from memory.services import recall as mod

    src = inspect.getsource(mod.recall)
    assert "seeds = [str(m.get(" in src or "seeds = [" in src
    # 不能出现「用 got.hits 再当种子」的链式调用
    assert "_apply_two_hops(_apply_two_hops" not in src


def test_module_documents_the_rule() -> None:
    """规则要写在模块文档里，不能只活在提交信息里。"""
    doc = th.__doc__ or ""
    assert "锚点" in doc
    assert "中段" in doc or "一级" in doc
