"""从属矢量：与关系强度正交的第二个维度（spec 071）。

## 用户定义（2026-12-01）

> 给边增加从属关系数值，从属关系是一个矢量，数字只可以为 0-1。
> 起始方是结束方的：上级或长辈（人人）、所有者（物人）、附属物（物物）、
> 子项（事事）、主格即谁干了什么（事人，物事）
> 结束方是起始方的：下级或晚辈（人人）、组成人员（物人）、包括物（物物）、
> 父项（事事）、宾格即影响了谁（事人，物事）

以及关键澄清：

> 现在的四种谓词只表示现在这种关系的**强度**

所以两个属性**正交**：

| 属性 | 回答什么 | 取值 |
|---|---|---|
| `confidence` | 这个关系有多真（证据） | 0–1 标量 |
| `subordination` | 这层关系里**谁在上**，多深 | 0–1，有方向 |

一条 `OWNS` 边可以是 `confidence=0.8, subordination=1.0` ——
「拥有关系可信度 0.8，且起始方是完全的所有者」。

## 为什么叫「矢量」

`A 是 B 的上级` 与 `B 是 A 的上级` 是两件事，用一个数表达不了。
技术上落在「有向边 + 一个数值」上，语义上是矢量。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Literal

logger = logging.getLogger("memory.subordination")

#: 节点类型（与 Neo4j 标签一致）
NodeKind = Literal["Person", "Entity", "Event"]

#: 两端类型组合 → (起始方角色, 结束方角色)。
#:
#: 用户给的表按「XX关系」命名，这里按 (起, 止) 类型键：
#:
#: - 人人 → 上级/下级
#: - 物人（Entity→Person）→ 所有者/组成人员
#: - 物物（Entity→Entity）→ 附属物/包括物
#: - 事事（Event→Event）→ 子项/父项
#: - 事人（Event→Person）、物事（Entity→Event）→ 主格/宾格
#:
#: 另外补了两项用户表里没列但实际存在的：
#:
#: - `Person→Entity`（现有 `OWNS` / `MAINTAINS` 就是这个方向）
#:   → 主格/宾格。「A 拥有 B」里 A 是施动者、B 是被作用者。
#: - `Person→Event` → 主格/宾格。同理。
SEMANTICS: dict[tuple[str, str], tuple[str, str]] = {
    ("Person", "Person"): ("上级/长辈", "下级/晚辈"),
    ("Entity", "Person"): ("所有者", "组成人员"),
    ("Entity", "Entity"): ("附属物", "包括物"),
    ("Event", "Event"): ("子项", "父项"),
    ("Event", "Person"): ("主格", "宾格"),
    ("Entity", "Event"): ("主格", "宾格"),
    ("Person", "Entity"): ("主格", "宾格"),
    ("Person", "Event"): ("主格", "宾格"),
}

#: 允许 `subordination=0` 表示**平级**的组合。
#:
#: 用户：「人人关系、物物关系、事事关系允许无方向/双方向为 0 的关系，
#: 即是平辈/协作者/平级/并列的概念」。
#:
#: 事人/物事也允许 0 —— 用户没禁止，且「主宾关系很弱」是合法表达。
ZERO_MEANS_PEER: frozenset[tuple[str, str]] = frozenset({
    ("Person", "Person"),
    ("Entity", "Entity"),
    ("Event", "Event"),
})

#: 允许**双向数值不同**的组合（两条独立的有向边各自带值）。
#:
#: 用户：「事人关系，物事关系下允许双方向数值不一样，
#: 即 A人主责做了B事小害了自己，A -0.8-> B -0.2-> A 这样」。
#:
#: 反过来，人人/物物/事事**不允许**双向不同 ——
#: 那会出现「互为上级」的矛盾。
ASYMMETRIC: frozenset[tuple[str, str]] = frozenset({
    ("Event", "Person"),
    ("Person", "Event"),
    ("Entity", "Event"),
    ("Event", "Entity"),
    ("Person", "Entity"),
    ("Entity", "Person"),
})

#: 合法的从属值范围
MIN_SUBORDINATION = 0.0
MAX_SUBORDINATION = 1.0


class SubordinationError(ValueError):
    """从属值或语义组合不合法。"""


@dataclass(frozen=True)
class SubordinationSemantics:
    """一对端点的从属语义。"""

    start_kind: str
    end_kind: str
    #: 起始方扮演的角色（上级/所有者/附属物/子项/主格）
    start_role: str
    #: 结束方扮演的角色（下级/组成人员/包括物/父项/宾格）
    end_role: str
    #: 0 是否表示「平级」
    zero_is_peer: bool
    #: 是否允许反向有不同值
    allows_asymmetric: bool

    @property
    def pair(self) -> tuple[str, str]:
        return (self.start_kind, self.end_kind)

    def describe(self, value: float) -> str:
        """把数值翻译成一句人话（诊断/调试用）。"""
        if self.zero_is_peer and value == 0.0:
            return f"{self.start_kind} 与 {self.end_kind} 平级"
        return (f"{self.start_kind} 是 {self.end_kind} 的 "
                f"{self.start_role}（{value:.2f}）")


def semantics_for(start_kind: str, end_kind: str) -> SubordinationSemantics:
    """查两端类型的从属语义。

    Args:
        start_kind: 起始方节点类型（`Person` / `Entity` / `Event`）。
        end_kind: 结束方节点类型。

    Raises:
        SubordinationError: 组合不在表里（说明这个方向还没定义语义）。
    """
    pair = (str(start_kind), str(end_kind))
    if pair not in SEMANTICS:
        raise SubordinationError(
            f"没有为 {pair[0]} → {pair[1]} 定义从属语义。"
            f"已定义的组合：{sorted(SEMANTICS)}"
        )
    start_role, end_role = SEMANTICS[pair]
    return SubordinationSemantics(
        start_kind=pair[0],
        end_kind=pair[1],
        start_role=start_role,
        end_role=end_role,
        zero_is_peer=pair in ZERO_MEANS_PEER,
        allows_asymmetric=pair in ASYMMETRIC,
    )


def validate_value(value: Any) -> float:
    """校验从属值：必须是 0–1 的实数。

    Raises:
        SubordinationError: 不是数字 / 越界 / NaN。
    """
    try:
        v = float(value)
    except (TypeError, ValueError) as exc:
        raise SubordinationError(f"从属值必须是数字：{value!r}") from exc
    if v != v:  # NaN
        raise SubordinationError("从属值不能是 NaN")
    if v < MIN_SUBORDINATION or v > MAX_SUBORDINATION:
        raise SubordinationError(
            f"从属值必须在 [{MIN_SUBORDINATION}, {MAX_SUBORDINATION}]：{v}"
        )
    return v


def check_edge(
    start_kind: str,
    end_kind: str,
    value: Any,
    *,
    reverse_value: Any | None = None,
) -> tuple[float, SubordinationSemantics]:
    """校验一条边（可选校验反向边），返回规范化后的值 + 语义。

    Args:
        start_kind / end_kind: 两端节点类型。
        value: 本方向的从属值。
        reverse_value: 反方向的从属值（如果同时写了）。传了就检查矛盾。

    Returns:
        `(规范化后的值, 语义对象)`。

    Raises:
        SubordinationError: 值非法 / 语义未定义 / 双向矛盾。
    """
    sem = semantics_for(start_kind, end_kind)
    v = validate_value(value)

    if reverse_value is not None:
        rv = validate_value(reverse_value)
        if not sem.allows_asymmetric and rv > 0.0 and v > 0.0:
            # 人人/物物/事事 不允许双向都有正值 —— 那会出现「互为上级」
            raise SubordinationError(
                f"{start_kind}→{end_kind} 不允许双向都有正从属值"
                f"（{v} 与 {rv}）。这类关系只能单向表达，"
                f"或用 0 表示平级。"
            )
    return v, sem


def merge_value(old: float | None, new: float) -> float:
    """同一方向上多次抽取时怎么合并。

    取**较大值**：从属是「客观层级」，两次抽到 0.6 和 0.9，
    事实更可能是 0.9（低的那次漏了信息）。与 `confidence` 的
    饱和累加不同 —— 那是「可信度」，会随证据变高；这是「事实值」。

    Args:
        old: 已有值（`None` 表示首次写入）。
        new: 本次抽到的值。

    Returns:
        合并后的值。
    """
    v = validate_value(new)
    if old is None:
        return v
    return max(validate_value(old), v)
