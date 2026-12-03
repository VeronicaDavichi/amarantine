# -*- coding: utf-8 -*-
"""定性观察：**无明确指向**的模糊提问，返回什么？（spec 063）

## 为什么只能定性

「最近有什么重要的事」没有 ground truth —— 谁也不知道用户心里想的是哪件事。
所以只能看：
1. 返回几条（会不会空、会不会塞满）
2. 摘要读起来**像不像**在回答这个问题
3. 延迟

## 这是最接近真实用法的一类

真实对话里用户很少说「我记得有句话是……」，更常说
「我之前是不是提过一件事」「最近有什么值得记的」。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.recall import recall  # noqa: E402

# namespace 从环境/配置取（**不要硬编码占位符**）。
# `qq-10000000001-v2` 是脱敏假名，用它查询永远返回 0，
# 看起来像「数据没写进去」——这个坑犯过多次（见 spec 073/075 记录）。
NS = os.environ.get("MEMORY_NAMESPACE") or str(
    getattr(load_settings_from_project(), "MEMORY_NAMESPACE", "")) \
    or "qq-10000000001-v2"
QUERIES = [
    ("纯时间+重要", "最近有什么重要的事"),
    ("纯时间", "上个月都聊了什么"),
    ("行为询问", "我之前提过什么问题"),
    ("纯指代", "上次说的那个怎么样了"),
    ("模糊主题", "有什么值得记住的"),
    ("状态询问", "最近大家在忙什么"),
    ("回忆请求", "我记得有件事想不起来了"),
]


def main() -> int:
    s = load_settings_from_project()
    for tag, q in QUERIES:
        res = recall(q, namespace=NS, settings=s)
        mats = res.materials or []
        tr = res.trace or {}
        ch = tr.get("channels") or {}
        dec = tr.get("top_k_decision") or {}
        print(f"\n{'=' * 70}")
        print(f"[{tag}] {q}")
        print(f"  返回 {len(mats)} 条 | {res.elapsed_ms:.0f}ms | "
              f"通道 {ch} | k={dec.get('k')} ({dec.get('reason')})")
        if not mats:
            print("  （空结果）")
            continue
        for m in mats[:4]:
            print(f"    · [{m.get('score', 0):.2f}] {(m.get('summary') or '')[:56]}")
        if len(mats) > 4:
            print(f"    … 还有 {len(mats) - 4} 条")
    return 0


if __name__ == "__main__":
    sys.exit(main())
