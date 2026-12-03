#!/usr/bin/env python3
"""图候选数量对准确率的影响：是不是 limit=50 塞了太多噪声？

## 背景

实测图独有候选 106 条、正确 0 条。怀疑是 `search_by_entities(limit=50)`
返回太多弱相关候选。

## 测什么

用 `graph_searcher` 注入一个「限制条数」的包装，对比：
- limit=50（默认）
- limit=10
- limit=5
- 只用直连（不扩展）

看独有候选的准确率是否随 limit 下降而上升。
"""
from __future__ import annotations

import os
import pathlib
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from eval_recall import load_pairs  # noqa: E402
from memory.services.labeler import bootstrap_dictionary, extract_entities  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.recall import recall  # noqa: E402

# namespace 从环境/配置取（**不要硬编码占位符**）。
# `qq-10000000001-v2` 是脱敏假名，用它查询永远返回 0，
# 看起来像「数据没写进去」——这个坑犯过多次（见 spec 073/075 记录）。
NS = os.environ.get("MEMORY_NAMESPACE") or str(
    getattr(load_settings_from_project(), "MEMORY_NAMESPACE", "")) \
    or "qq-10000000001-v2"
DB = pathlib.Path("/mnt/e/PycharmProjects/amarantine/back_end/data/memory.db")


def empty_graph(*a, **kw):
    from memory.services.graph_search import GraphHits

    return GraphHits(event_ids=[], ok=True)


def limited(cap: int):
    """返回一个把结果截到 limit 条的 graph_searcher。"""

    def fn(entity_names, namespace, *, person_names=None, settings=None,
           limit=None, **kw):
        from memory.services.graph_search import search_by_entities

        # **必须把 limit 传给底层** —— 第一版我写成 limit_，参数名对不上，
        # 底层用默认 50，包装等于没生效（实测独有候选 79 条 > 10 才发现）。
        # 底层 limit 不接受 None（内部会 int(None)）。用包装自己的上限。
        got = search_by_entities(
            entity_names, namespace, person_names=person_names,
            settings=settings, limit=cap)
        return type(got)(event_ids=list(got.event_ids)[:limit], ok=got.ok,
                         error=got.error, routed=got.routed,
                         alias_hits=getattr(got, "alias_hits", ()))

    return fn


def main() -> int:
    s = load_settings_from_project()
    bootstrap_dictionary(NS, s)
    pairs = load_pairs(DB, NS, 200, 7)
    with_ent = [p for p in pairs if extract_entities(p["query"])]
    print(f"含实体的 query：{len(with_ent)} 条\n")

    # 基线（关图）
    off_total = off_hit = 0
    base_ids: dict[str, set[str]] = {}
    for p in with_ent:
        r = recall(p["query"], namespace=NS, settings=s,
                   graph_searcher=empty_graph)
        ids = {str(m.get("event_id")) for m in (r.materials or [])}
        base_ids[p["query"]] = ids
        off_total += len(ids)
        off_hit += len(ids & set(p["targets"]))
    print(f"基线（关图）：候选 {off_total}，正确 {off_hit}"
          f"（{off_hit/max(1,off_total):.1%}）\n")

    print(f"{'配置':<22}{'独有':>8}{'独有对':>8}{'独有准确率':>12}{'Δhit@1':>9}")
    print("-" * 60)

    # 基线 hit@1
    def hit1(searcher=None) -> float:
        n = 0
        for p in with_ent:
            r = recall(p["query"], namespace=NS, settings=s,
                       graph_searcher=searcher)
            ids = [str(m.get("event_id")) for m in (r.materials or [])]
            if ids and ids[0] in set(p["targets"]):
                n += 1
        return n / len(with_ent)

    h1_off = hit1(empty_graph)
    for label, searcher in (
        ("limit=50（默认）", None),
        ("limit=20", limited(20)),
        ("limit=10", limited(10)),
        ("limit=5", limited(5)),
    ):
        only_total = only_hit = 0
        for p in with_ent:
            r = recall(p["query"], namespace=NS, settings=s,
                       graph_searcher=searcher)
            ids = {str(m.get("event_id")) for m in (r.materials or [])}
            only = ids - base_ids[p["query"]]
            only_total += len(only)
            only_hit += len(only & set(p["targets"]))
        h1 = hit1(searcher)
        rate = only_hit / max(1, only_total)
        print(f"{label:<22}{only_total:>8}{only_hit:>8}{rate:>11.1%}"
              f"{h1 - h1_off:>+9.3f}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
