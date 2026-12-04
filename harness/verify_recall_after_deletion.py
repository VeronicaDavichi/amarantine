#!/usr/bin/env python3
"""删掉语义分支后，召回还能正常跑吗？（真库烟测）

要验：
1. 普通查询有结果
2. 图通道仍工作（事件参与边还在）
3. trace 里不再出现被删功能的键
"""
import os
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.labeler import bootstrap_dictionary  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.recall import recall  # noqa: E402

NS = (os.environ.get("MEMORY_NAMESPACE")
      or str(getattr(load_settings_from_project(), "MEMORY_NAMESPACE", ""))
      or "")
s = load_settings_from_project()
bootstrap_dictionary(NS, s)

QUERIES = [
    "乌角鲨最近在忙什么",
    "关于记忆库的事",
    "海嗣说过什么",
]
GONE = ("intersection", "union", "hierarchy", "semantic_expand",
        "hierarchy_direction", "intersection_enabled")

for q in QUERIES:
    r = recall(q, namespace=NS, settings=s, need_detail=False)
    tr = r.trace or {}
    mats = r.materials or []
    keys = sorted(k for k in tr if isinstance(k, str))
    leaked = [k for k in keys if any(g in k for g in GONE)]
    print(f"\nquery={q!r}")
    print(f"  materials={len(mats)}  channels={list((tr.get('channels') or {}).keys())}")
    print(f"  elapsed={float(r.elapsed_ms or 0):.0f}ms")
    if leaked:
        print(f"  ✗ trace 里还有被删功能的键：{leaked}")
    else:
        print("  ✓ trace 无被删功能的键")
    for m in mats[:3]:
        print(f"    [{m.get('score', 0):.3f}] {str(m.get('summary'))[:46]}")
