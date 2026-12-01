"""query 类型识别：决定图该升权还是降权（spec 071）。

## 用户的分工

> 查询操作除非要找原文，否则还是尽量查图

| 类型 | 特征 | 图权重 |
|---|---|---|
| `original`（找原文） | 含引号 / 「原文」「原话」「怎么说的」 | 0.5（降） |
| `provenance`（溯源） | 谁参与 / 谁受伤 / 谁做的 | 2.5（升） |
| `normal`（其它） | —— | 1.5（默认升） |

`provenance` 的识别在 `core/provenance.py`，这里只管「是不是找原文」。
"""

from __future__ import annotations

import re
from typing import Iterable

#: 引用符号：用户明确在引述一段话
_QUOTE_PATTERNS = (
    re.compile(r'「[^」]{2,}」'),
    re.compile(r'"[^"]{2,}"'),
    re.compile(r"'[^']{2,}'"),
    re.compile(r"“[^”]{2,}”"),
)

#: 明确的「找原文」措辞
_ORIGINAL_WORDS = (
    "原文", "原话", "怎么说的", "怎么讲的", "说过的那句",
    "我记得有句话", "我记得他说过", "他的原话", "那个句子",
    "搜一下这句话", "这句话是谁说",
)


def is_original_lookup(
    query: str, known_names: Iterable[str] | None = None
) -> tuple[bool, str]:
    """判断是不是「找原文」类 query。

    Args:
        query: 用户 query。
        known_names: 已识别实体名（先挖掉，避免名字里含触发词误判）。

    Returns:
        `(是否找原文, 命中的信号)`。信号用于 trace 诊断。
    """
    q = str(query or "")
    if not q:
        return False, ""

    for name in (known_names or ()):
        n = str(name or "").strip()
        if n and n in q:
            q = q.replace(n, " ")

    for pat in _QUOTE_PATTERNS:
        if pat.search(q):
            return True, f"引用:{pat.pattern[:6]}"
    for w in _ORIGINAL_WORDS:
        if w in q:
            return True, w
    return False, ""

#: 「要细节」的措辞 —— 用户要补充完善某事，需要原文
_DETAIL_WORDS = (
    "具体怎么说", "具体说", "详细", "细节", "展开", "说说看",
    "怎么回事", "经过", "原原本本", "完整地说", "一字不差",
    "原文怎么", "原话怎么", "到底怎么", "前因后果",
)


def needs_detail(
    query: str, known_names: Iterable[str] | None = None
) -> tuple[bool, str]:
    """判断这次要不要把**原文**带进材料。

    ## 用户的分工

    > 查图查出来的广度应该足够……只有需要细节补充完善某事时，
    > 才应当查原文。原文数据量相对较大，也会增加回复时参考的数据量。

    Args:
        query: 用户 query。
        known_names: 已识别实体名（先挖掉，避免名字含触发词误判）。

    Returns:
        `(是否要细节, 命中的信号)`。

    Note:
        **找原文也算要细节** —— 用户要找那句话，当然得把原文给他看。
    """
    hit, sig = is_original_lookup(query, known_names=known_names)
    if hit:
        return True, f"找原文:{sig}"

    q = str(query or "")
    for name in (known_names or ()):
        n = str(name or "").strip()
        if n and n in q:
            q = q.replace(n, " ")
    for w in _DETAIL_WORDS:
        if w in q:
            return True, w
    return False, ""
