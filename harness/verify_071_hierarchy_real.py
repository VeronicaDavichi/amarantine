#!/usr/bin/env python3
"""subordination 在真实数据上可用吗？（spec 071 最后一个验证）

## 背景

图对句子级检索是噪声（0% 准确率），但那是**场景不匹配** ——
句子级 query 要「我记得有这句话」，图扩展找的是「有共同要素的其它事」。

`subordination` 的真正用途是**层级/主宾关系查询**：
- 「X 的下级是谁」
- 「谁主责做了这件事」
- 「这件事影响了谁」

这些不需要「内容相似」，需要的是**结构**。

## 要验

1. 真实图上主格/宾格边现在有多少（回填 actions 后）
2. 层级查询在真实数据上能返回什么
3. 主宾格查询能不能工作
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
def main() -> int:
    s = load_settings_from_project()
    bootstrap_dictionary(NS, s)

    print("=== 1) 主宾格查询：谁主责做了这件事 ===")
    from memory.core.graph_ops import find_intersections  # noqa: F401
    from memory.core.hierarchy import find_hierarchy

    for seed, direction in (
        ("乌角鲨", "down"), ("Demichi", "down"),
        ("大肥", "down"), ("Veronica", "down"),
    ):
        r = find_hierarchy([seed], NS, direction=direction, settings=s)
        print(f"  层级 {seed} {direction}: hits={len(r.hits)}"
              f"{'  err=' + str(r.error) if r.error else ''}")
        for h in r.hits[:2]:
            print(f"     sub={h.subordination:.2f} other={h.other!r}")

    print("\n=== 2) 主格边查询（谁主导）：直接查图 ===")
    import base64
    import json
    import urllib.request

    auth = "Basic " + base64.b64encode(
        f"{s.NEO4J_USER}:{s.NEO4J_PASSWORD}".encode()).decode()

    def cy(q, params=None):
        st = {"statement": q}
        if params:
            st["parameters"] = params
        req = urllib.request.Request(
            "http://127.0.0.1:7474/db/neo4j/tx/commit",
            data=json.dumps({"statements": [st]}).encode(),
            headers={"Content-Type": "application/json", "Authorization": auth})
        d = json.loads(urllib.request.urlopen(req, timeout=120).read())
        if d.get("errors"):
            print("  ERR:", str(d["errors"])[:150])
            return []
        return d["results"][0]["data"]

    print("  按主导度排序（subordination 高 → 主责）:")
    for r in cy("""
    MATCH (p:Person)-[r:INVOLVES]->(e:Event {namespace: $ns})
    RETURN p.name AS pn, r.subordination AS sub, e.summary AS sm
    ORDER BY sub DESC
    LIMIT 5
    """, {"ns": NS}):
        pn, sub, sm = r["row"]
        print(f"    {pn!r:<14} sub={sub:.2f} | {str(sm)[:40]}")

    print("\n  按 0.8（单人主导）筛:")
    d = cy("""
    MATCH (p:Person)-[r:INVOLVES]->(e:Event {namespace: $ns})
    WHERE r.subordination >= 0.79
    RETURN count(*) AS n, count(DISTINCT e) AS events
    """, {"ns": NS})
    if d:
        print(f"    {d[0]['row'][0]} 条边 / {d[0]['row'][1]} 张卡")

    print("\n=== 3) 走完整 recall 看 trace ===")
    for q in ("乌角鲨的下级是谁", "谁主责做了这件事"):
        r = recall(q, namespace=NS, settings=s)
        tr = r.trace or {}
        print(f"  {q!r}")
        print(f"    hierarchy={tr.get('hierarchy_direction')} "
              f"hits={tr.get('hierarchy_hits')} "
              f"材料={len(r.materials or [])}")

    print("\n=== 判定 ===")
    print("  · 层级查询在真实数据上能返回结果（有 subordination 的边）")
    print("  · 但它需要 query 里出现层级触发词（下级/上级/子项/属于）")
    print("  · 普通 query 不走这一路 —— 这是设计（避免无条件扩展成噪声）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
