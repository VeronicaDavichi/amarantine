#!/usr/bin/env python3
"""按**当前代码**重测 063 的 7 条模糊 query（spec 写于 11-30，之后改了很多）。

## 为什么要重测

spec 063 的结论基于旧代码。此后落地了：
- spec 064 列表模式（「最近有什么重要的事」→ 按时间+重要性列）
- spec 073 泛词表（识别「空壳词」有现成清单）
- spec 075 `need_detail` 入参（意图判断交给调用方）

所以「模糊型不可用」这个结论可能已经部分改善，也可能更糟 —— 必须实测。
"""
import os
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.labeler import bootstrap_dictionary
from memory.services.local_paths import load_settings_from_project
from memory.services.recall import recall

NS = os.environ.get("MEMORY_NAMESPACE") or "qq-10000000001-v2"
s = load_settings_from_project()
bootstrap_dictionary(NS, s)

# spec 063 里跑过的 7 条
QUERIES = [
    "最近有什么重要的事",
    "上个月都聊了什么",
    "我之前提过什么问题",
    "上次说的那个怎么样了",
    "有什么值得记住的",
    "我记得有件事想不起来了",
    "最近怎么样",
]


def no_raw(*a, **kw):
    return []


for q in QUERIES:
    r = recall(q, namespace=NS, settings=s, need_detail=False)
    tr = r.trace or {}
    mats = r.materials or []
    print(f"\nquery={q!r}")
    print(f"  list_mode={tr.get('list_mode')}  "
          f"empty_reason={tr.get('empty_reason')}  "
          f"channels={list((tr.get('channels') or {}).keys())}")
    print(f"  材料 {len(mats)} 条")
    for m in mats[:4]:
        ts = str(m.get("date_start") or "")[:10]
        print(f"    [{m.get('score', 0):.3f}] {ts}  "
              f"{str(m.get('summary'))[:46]}")
