"""spec 078：延伸关系名归一（有限谓词集）。

## 为什么

实测 9 条延伸边的 relation 是自由文本：

```
主人 / 群身份 / 群内身份 / 拥有/相关的画作 / 归属（家庭或主人）
家人/监护人 / 拥有物/相关物件 / 身份
```

`主人`、`归属（家庭或主人）`、`家人/监护人` 说的是同一件事，
但字符串不同 → **无法聚合查询**（「谁没有主人」写不出来）。

## 归一后

```
OWNS      3  ['扇子','这张画','盆']
OWNER     2  ['家庭／主人','主人']
MEMBER_OF 2  ['群','群成员']
IDENTITY  1  ['AI']
FAMILY    1  ['家人/监护人']
```

「谁没有主人」现在是一条可执行的查询。
"""

from __future__ import annotations

import pytest

from memory.core.satellite import (
    FALLBACK_PREDICATE,
    PREDICATES,
    normalize_predicate,
    parse_facts,
)


# ---------------------------------------------------------------- 谓词集


def test_predicate_set_is_small_and_closed() -> None:
    """有限集：多了就说明在造同义词。"""
    assert 5 <= len(PREDICATES) <= 12


def test_predicate_set_covers_real_data() -> None:
    """实测抽出的 9 种关系名都要有归属（不能全落兜底）。"""
    from_real = ["主人", "群身份", "群内身份", "拥有/相关的画作",
                 "归属（家庭或主人）", "家人/监护人", "拥有物/相关物件",
                 "身份", "拥有的物件"]
    preds = {normalize_predicate(r) for r in from_real}
    assert preds <= PREDICATES
    assert FALLBACK_PREDICATE not in preds, "真实数据不该全落兜底"
    assert len(preds) >= 4, f"应归成少数几类，实际 {preds}"


# ---------------------------------------------------------------- 归一


def test_owner_synonyms_unify() -> None:
    """**核心**：三种说法归成一个谓词，才能聚合。"""
    for r in ("主人", "归属（家庭或主人）", "归属", "领养"):
        assert normalize_predicate(r) == "OWNER", r


def test_family_before_owner() -> None:
    """「家人/监护人」同时含「家人」与「监护」—— 语义是亲属，不是归属。

    匹配顺序必须是 FAMILY 先于 OWNER，否则会被吞成 OWNER。

    **「监护人」单用有歧义**：在养宠语境里常指「主人」，
    但在实测数据里它只以「家人/监护人」的形式出现（亲属义）。
    所以规则把它归 FAMILY，并在这里记下这个取舍 ——
    将来真出现单用且语义是归属的样本，再加一条更具体的规则，
    不要现在凭想象拆。
    """
    assert normalize_predicate("家人/监护人") == "FAMILY"
    assert normalize_predicate("监护人") == "FAMILY", (
        "取实测语义（家人）；如将来出现归属义的样本再细化"
    )


def test_owns_synonyms() -> None:
    for r in ("拥有的物件", "拥有物/相关物件", "拥有/相关的画作", "物品"):
        assert normalize_predicate(r) == "OWNS", r


def test_member_of_synonyms() -> None:
    for r in ("群身份", "群内身份", "所属群", "群成员"):
        assert normalize_predicate(r) == "MEMBER_OF", r


def test_role_before_member_of() -> None:
    """「群内角色」是 ROLE，不是 MEMBER_OF。"""
    assert normalize_predicate("群主") == "ROLE"
    assert normalize_predicate("管理员") == "ROLE"


def test_identity_and_location() -> None:
    assert normalize_predicate("身份") == "IDENTITY"
    assert normalize_predicate("野生 AI") == "IDENTITY"
    assert normalize_predicate("住哪") == "LOCATION"


def test_unknown_falls_back() -> None:
    for r in ("天马行空", "", None, "  "):
        assert normalize_predicate(r) == FALLBACK_PREDICATE, r


def test_result_always_in_set() -> None:
    """任意输入都要返回集合内成员 —— 查询侧只认集合。"""
    for r in ("随便什么", "OWNER", "owner", "🐟", "a" * 100):
        assert normalize_predicate(r) in PREDICATES


# ---------------------------------------------------------------- 解析


def test_parse_uses_llm_predicate() -> None:
    raw = ('{"facts": [{"subject": "a", "predicate": "FAMILY", '
           '"relation": "母亲", "name": "母亲"}]}')
    got = parse_facts(raw, subject="a")
    assert got[0].predicate == "FAMILY"


def test_parse_normalizes_when_missing() -> None:
    """LLM 没给 predicate 时按 relation 归一。"""
    raw = ('{"facts": [{"subject": "a", "relation": "归属（家庭或主人）", '
           '"name": "家庭"}]}')
    got = parse_facts(raw, subject="a")
    assert got[0].predicate == "OWNER"


def test_parse_rejects_out_of_set_predicate() -> None:
    """LLM 幻觉出集合外的谓词 → 按 relation 归一，不当真。"""
    raw = ('{"facts": [{"subject": "a", "predicate": "乱写", '
           '"relation": "群身份", "name": "群成员"}]}')
    got = parse_facts(raw, subject="a")
    assert got[0].predicate == "MEMBER_OF"


def test_parse_lowercase_predicate_accepted() -> None:
    raw = ('{"facts": [{"subject": "a", "predicate": "family", '
           '"relation": "母亲", "name": "母亲"}]}')
    got = parse_facts(raw, subject="a")
    assert got[0].predicate == "FAMILY"


# ---------------------------------------------------------------- 存储


def test_edge_stores_predicate() -> None:
    from memory.services.satellite_graph import MERGE_SATELLITE_CYPHER

    assert "r.predicate" in MERGE_SATELLITE_CYPHER


def test_relation_text_preserved() -> None:
    """`relation` 保留原文（可审计），不是被谓词覆盖。"""
    from memory.services.satellite_graph import MERGE_SATELLITE_CYPHER

    assert "r.relation" in MERGE_SATELLITE_CYPHER


def test_prompt_lists_predicates() -> None:
    from memory.core.satellite import _SATELLITE_SYSTEM

    for p in ("OWNER", "FAMILY", "MEMBER_OF", "OWNS", "IDENTITY"):
        assert p in _SATELLITE_SYSTEM, f"提示词没列 {p}"
