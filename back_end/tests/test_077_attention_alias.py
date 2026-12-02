"""spec 077：attention 的别名感知（同一实体的多个称呼）。

## 用户的纠正

> 一个完全独立运行的 bot1 和另一个完全独立运行的 bot2 就是两个实体

我上一轮说「它们是 bot 自己，所以不在卡片实体里」—— **两处都错**：

1. **概念错**：独立运行的 bot 各自就是一个实体，该像人一样进实体表
2. **事实错**：`🐟` 在 28 张卡的 `entity_names` 里（就是那个 bot）

## 真正的问题是名字对不上

```
attention 表：  '鱼鱼子' 0.9    '鱼鱼子sleepy' 0.9
卡片实体里：    '🐟' 28 张      '鱼鱼子' 0 张
```

`subjects_with_attention` 按精确名查 → `🐟` 查不到 → 延伸节点一个都不建。
"""

from __future__ import annotations

import inspect

import pytest

from memory.core.attention_alias import build_groups
from memory.core.satellite import parse_alias_pairs, subjects_with_attention


# ---------------------------------------------------------------- 配置解析


def test_parse_alias_pairs_basic() -> None:
    got = parse_alias_pairs(["鱼鱼子=鱼鱼子sleepy,🐟"])
    assert ("鱼鱼子", "鱼鱼子sleepy") in got
    assert ("鱼鱼子", "🐟") in got


def test_parse_alias_pairs_chinese_comma() -> None:
    got = parse_alias_pairs(["甲=乙，丙"])
    assert ("甲", "乙") in got and ("甲", "丙") in got


def test_parse_alias_pairs_skips_bad() -> None:
    got = parse_alias_pairs(["没有等号", "", None, "=只有右边", "甲=甲"])
    assert got == []


def test_parse_alias_pairs_accepts_plain_string() -> None:
    got = parse_alias_pairs("甲=乙,丙")
    assert ("甲", "乙") in got and ("甲", "丙") in got


# ---------------------------------------------------------------- 分组


def test_groups_from_explicit_pairs() -> None:
    """显式等价对能建成组，且**无向**。"""
    class S:
        NEO4J_URI = "bolt://127.0.0.1:1"  # 故意连不上
        NEO4J_USER = "x"
        NEO4J_PASSWORD = "y"

    g = build_groups("ns", settings=S(),
                     extra_pairs=[("鱼鱼子", "🐟"), ("鱼鱼子", "鱼鱼子sleepy")])
    assert set(g["🐟"]) == {"鱼鱼子", "🐟", "鱼鱼子sleepy"}
    assert set(g["鱼鱼子"]) == {"鱼鱼子", "🐟", "鱼鱼子sleepy"}


def test_groups_empty_when_no_pairs() -> None:
    class S:
        NEO4J_URI = "bolt://127.0.0.1:1"
        NEO4J_USER = "x"
        NEO4J_PASSWORD = "y"

    assert build_groups("ns", settings=S(), extra_pairs=[]) == {}


def test_groups_transitive() -> None:
    """A=B, B=C 应当合成一组（并查集）。"""
    class S:
        NEO4J_URI = "bolt://127.0.0.1:1"
        NEO4J_USER = "x"
        NEO4J_PASSWORD = "y"

    g = build_groups("ns", settings=S(),
                     extra_pairs=[("a", "b"), ("b", "c")])
    assert set(g["a"]) == {"a", "b", "c"}


# ---------------------------------------------------------------- 查询


def test_subjects_with_attention_is_alias_aware() -> None:
    """**核心**：别名组里任一名字的 attention 都算该实体的。"""
    src = inspect.getsource(subjects_with_attention)
    assert "build_groups" in src, "查询没有走别名组"
    assert "members = groups.get(name)" in src, "没有按组逐个查"


def test_config_has_alias_pairs() -> None:
    from memory.config import Settings

    s = Settings()
    assert hasattr(s, "ATTENTION_ALIAS_PAIRS")
    assert any("🐟" in str(x) for x in s.ATTENTION_ALIAS_PAIRS), (
        "应显式声明 🐟 与 鱼鱼子 等价（用户口头说明的）"
    )


def test_bot_names_are_normal_entities() -> None:
    """**概念守卫**：bot 的名字按普通实体处理，代码里不该有「bot 特殊」分支。

    用户：「一个完全独立运行的 bot1 和另一个完全独立运行的 bot2 就是两个实体」。
    """
    from memory.core import satellite

    # **只查代码行** —— 注释里恰恰写着「不该因为它是 bot 就特殊对待」，
    # 那是解释而不是实现（这个坑在 spec 071 的「假动词」测试上也踩过）。
    for line in inspect.getsource(satellite).splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or stripped.startswith('"'):
            continue
        for bad in ("is_bot", "IS_BOT", "bot_entities"):
            assert bad not in line, f"不该有 bot 特殊处理：{line.strip()}"
