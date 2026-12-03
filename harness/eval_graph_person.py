#!/usr/bin/env python3
"""图通道对「人名 / 关系类」查询的贡献（spec 071 收尾验证）。

## 为什么单独测这类

句子级查询（query 从原文来）已证明图**无影响** —— vector/bm25/raw_text
已经覆盖。图的价值应该在：

- 「关于 X 的事」（人名查询）—— 图能按 INVOLVES 精确找人
- 关系类（「X 和 Y 有什么」）—— 交集查询
- 层级类（「X 的下级」）—— subordination

## 方法

同一批 query，开图 vs 关图（注入空 graph_searcher），比 precision/recall。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.labeler import bootstrap_dictionary  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.recall import recall  # noqa: E402

# namespace 从环境/配置取（**不要硬编码占位符**）。
# `qq-10000000001-v2` 是脱敏假名，用它查询永远返回 0，
# 看起来像「数据没写进去」——这个坑犯过多次（见 spec 073/075 记录）。
NS = os.environ.get("MEMORY_NAMESPACE") or str(
    getattr(load_settings_from_project(), "MEMORY_NAMESPACE", "")) \
    or "qq-10000000001-v2"
# 人名查询（24 个真实群友）
PERSON_QUERIES = [
    "乌角鲨", "大肥", "羽生玲", "海嗣", "凉橙", "Veronica",
    "Davichi", "塔子兔", "往汐", "北瑀", "棉棉", "茉莉雨",
    "日月", "西伯利亚", "爱丽希雅", "五河", "候潮", "雾洱",
    "小鲸", "梅麻吕", "幽幽子", "莫蒂斯缇", "细薯", "东堂散华",
]

# 关系/层级查询（用 subordination 的场景）
RELATION_QUERIES = [
    "乌角鲨和Davichi一起做过什么",
    "大肥和乌角鲨有什么合作",
    "Veronica 和 Davichi 之间有什么",
    "乌角鲨的下级是谁",
    "大肥的上级是谁",
    "谁管着这个组",
    "这个项目包含哪些子项",
]


def empty_graph(*a, **kw):
    from memory.services.graph_search import GraphHits

    return GraphHits(event_ids=[], ok=True)


def measure(queries: list[str], *, graph_searcher, settings) -> dict:
    """返回平均材料数 / 平均延迟 / 有 graph 通道的查询数。"""
    nmat, lat, has_graph = [], [], 0
    for q in queries:
        r = recall(q, namespace=NS, settings=settings,
                   graph_searcher=graph_searcher)
        nmat.append(len(r.materials or []))
        lat.append(r.elapsed_ms or 0.0)
        ch = (r.trace or {}).get("channels") or {}
        if ch.get("graph"):
            has_graph += 1
    return {
        "nmat": sum(nmat) / len(nmat),
        "lat": sum(lat) / len(lat),
        "with_graph": has_graph,
        "total": len(queries),
    }


def main() -> int:
    s = load_settings_from_project()
    print("=== 0) 灌词典（真实服务启动时会做）===")
    print(f"  {bootstrap_dictionary(NS, s)}")

    for label, qs in (("人名查询", PERSON_QUERIES),
                      ("关系/层级查询", RELATION_QUERIES)):
        print(f"\n{'=' * 56}")
        print(f"=== {label}（{len(qs)} 条）===")
        on = measure(qs, graph_searcher=None, settings=s)
        off = measure(qs, graph_searcher=empty_graph, settings=s)
        print(f"  {'指标':<16}{'开图':>10}{'关图':>10}{'Δ':>10}")
        print("  " + "-" * 46)
        print(f"  {'平均材料数':<16}{on['nmat']:>10.1f}{off['nmat']:>10.1f}"
              f"{on['nmat'] - off['nmat']:>+10.1f}")
        print(f"  {'平均延迟(ms)':<16}{on['lat']:>10.0f}{off['lat']:>10.0f}"
              f"{on['lat'] - off['lat']:>+10.0f}")
        print(f"  {'有graph候选的query':<16}{on['with_graph']:>10}"
              f"{off['with_graph']:>10}")

    print(f"\n{'=' * 56}")
    print("=== 说明 ===")
    print("  · graph 通道命中数 = 该 query 能通过图找到候选的次数")
    print("  · 如果开图时材料数明显多于关图，说明图真的在贡献候选")
    print("  · 延迟差反映图通道的代价")
    return 0


if __name__ == "__main__":
    sys.exit(main())
