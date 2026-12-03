#!/usr/bin/env python3
"""按用户的澄清，把 attention 设在实际称呼「鱼鱼子」上。

## 用户澄清

> 这个名字实际上我们叫的时候都是鱼鱼子

所以三个形态的关系是：

| 形态 | 用途 | 系统里 |
|---|---|---|
| `鱼鱼子sleepy` | QQ 正式昵称 | 不存在 |
| **`鱼鱼子`** | **群里实际称呼** | **不存在（但 jieba 会切碎）** |
| `索琳` | 系统抽出的另一个人 | 7 张卡（不是她） |

**attention 必须设在「实际称呼」上** —— 将来语料里出现的是「鱼鱼子」，
不是「鱼鱼子sleepy」。

## 两个形态都登记

- `鱼鱼子` = 0.9（主要）
- `鱼鱼子sleepy` = 0.9（万一出现完整昵称）

词典会把两个都灌进去，哪种形态出现都能匹配上。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, "/mnt/e/PycharmProjects/amarantine/back_end/src")
sys.stdout.reconfigure(encoding="utf-8")

from memory.services.entity_attention import AttentionStore  # noqa: E402
from memory.services.local_paths import load_settings_from_project  # noqa: E402
from memory.services.raw_quote import db_path_from_settings  # noqa: E402

# namespace 从环境/配置取（**不要硬编码占位符**）。
# `qq-10000000001-v2` 是脱敏假名，用它查询永远返回 0，
# 看起来像「数据没写进去」——这个坑犯过多次（见 spec 073/075 记录）。
NS = os.environ.get("MEMORY_NAMESPACE") or str(
    getattr(load_settings_from_project(), "MEMORY_NAMESPACE", "")) \
    or "qq-10000000001-v2"
NAMES = [
    ("鱼鱼子", 0.9, "用户澄清：群里实际就这么叫（QQ 2127217808）"),
    ("鱼鱼子sleepy", 0.9, "同一人的 QQ 正式昵称，保留覆盖"),
]


def main() -> int:
    s = load_settings_from_project()
    store = AttentionStore(db_path_from_settings(s))

    print("=== 设置前 ===")
    for a in store.list_all(NS):
        print(f"  {a.name:<16}{a.attention}")

    print("\n=== 设置 ===")
    for name, val, note in NAMES:
        got = store.set(NS, name, val, note=note, decided_by="manual")
        print(f"  ✓ {got.name:<16}{got.attention}")

    print("\n=== 设置后 ===")
    for a in store.list_all(NS):
        print(f"  {a.name:<16}{a.attention}  {a.note[:36]}")

    print("\n=== bootstrap 闭环验证 ===")
    import jieba

    from memory.services.labeler import (
        _extract_with_jieba,
        bootstrap_dictionary,
        reset_dictionary,
    )

    reset_dictionary()
    got_b = bootstrap_dictionary(NS, s)
    print(f"  {got_b}")

    print(f"\n  {'形态':<18}{'切分':<20}{'抽取'}")
    for name in ("鱼鱼子", "鱼鱼子sleepy"):
        cut = "/".join(jieba.cut(name))
        ents = _extract_with_jieba(f"{name}：今天好累啊")
        hit = [(e.name, e.kind) for e in ents if name in e.name]
        print(f"  {name:<18}{cut:<20}{hit or '（空）'}")

    reset_dictionary()
    print("\n（词典已撤，重启后会由 bootstrap 自动灌）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
