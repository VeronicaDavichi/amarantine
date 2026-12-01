"""语义边强度：证据饱和公式（spec 069 B 阶段）。

## 为什么不是线性、也不是严格的 `log(n)`

用户 2026-12-01 的原话是「一个**对数**上升公式，最终无限接近于 1」。
严格的对数 `log(n)` 是**无界**的 —— `n` 再大也只会继续涨，不会收敛到 1，
与「无限接近 1」直接矛盾。用户要的其实是三件事：

1. 证据越多越可信（单调上升）
2. 增益递减（第 10 条证据没有第 1 条值钱）
3. 有硬上界（永远 < 1，不能把「可能」变成「确定」）

指数饱和 `1 - (1 - prior) * exp(-(n - 1) / tau)` 同时满足这三条，
而且和「对数」在**意图**上一致（都是增益递减的上凸曲线）。
所以公式选指数，不假装是 log。取舍写在 `specs/069-graph-useful/README.md`。

## 公式里的三个量

| 量 | 含义 | 谁给 |
|---|---|---|
| `prior` | 边**创建时**的初始可信度（LLM 的初判 0.5–0.8） | 边上的 `prior_confidence` |
| `n` | **累计**观测次数（创建那次也算 1 次） | 边上的 `evidence_count` |
| `tau` | 时间常数（默认 2）：`n = tau + 1` 时补足 `1 - 1/e ≈ 63%` 的剩余差距 | `EDGE_EVIDENCE_TAU` |

## 为什么 `prior` 必须落库（`prior_confidence`）

如果每次重算都拿「上一次算出来的 `confidence`」当 `prior`：

    conf(2) = 1 - (1 - conf(1)) * e^(-1/2)
    conf(3) = 1 - (1 - conf(2)) * e^(-1/2)   ← prior 被悄悄换成了上一次的结果

等于同一个 `n` 会算出不同的值（重放不幂等），而且越算越高 —— 自我强化。
所以「初判」必须单独存一个**不可变**的属性，重算只依赖 `(prior, n, tau)`。

## `n` 与 `evidence_count` 的口径

本实现让 `evidence_count` **直接**等于观测次数（创建时写 1，之后每多一条
证据 +1），所以 `n = evidence_count`。任务书里写成 `n = evidence_count + 1`
是「`evidence_count` 只数重复、不含创建」的另一种口径 —— 两者在**存量边**
这一端重合：库里的 `evidence_count` 全是 0 且 `evidence` 全是 `[]`，
意思是「从来没累加过」，而不是「没有发生过」，因此 0 按 1 处理
（`observation_count()`）。于是迁移后 `confidence` 与迁移前**逐位相等**。

## 浮点边界

`n` 大到 `exp()` 下溢成 0 时，`1 - (1-prior) * 0` 会**精确等于 1.0**，
破坏「永远 < 1」。所以返回值钳到 `math.nextafter(1.0, 0.0)`。
`prior == 1.0` 的边（人工确认的别名）本身就在上界，原样返回 1.0 ——
它不是「算出来的确定」，是「人说的确定」。
"""

from __future__ import annotations

import math

#: 时间常数默认值，与 `Settings.EDGE_EVIDENCE_TAU` 一致。
#:
#: `tau = 2` 的效果：`n=3` 补足 63%、`n=5` 补足 86% 的剩余差距。
DEFAULT_TAU: float = 2.0

#: 严格小于 1.0 的最大双精度浮点，用作 `prior < 1` 时的上界。
_MOST_BELOW_ONE: float = math.nextafter(1.0, 0.0)


def observation_count(evidence_count: int | None) -> int:
    """把边上的 `evidence_count` 换算成公式里的 `n`（至少 1）。

    存量边（spec 069 之前写入的）`evidence_count` 是 0 或根本不存在 ——
    那是「从来没累加过」的历史包袱，不是「一次都没发生」。
    一条边存在，就说明它至少被观测到过一次，所以 0 按 1 处理：
    `n = 1 → confidence == prior`，这正是「迁移后 confidence 不变」的依据。
    """
    if evidence_count is None:
        return 1
    try:
        value = int(evidence_count)
    except (TypeError, ValueError):
        return 1
    return value if value >= 1 else 1


def _as_count(n: object) -> int:
    """把 `n` 收敛成整数：接受 `3` 和 `3.0`，拒绝 `3.5` / `"3"` / `True`。

    **不静默取整**：`3.5` 说明调用方在拿比值当次数，那是个口径错误，
    取整只会把它藏起来。
    """
    if isinstance(n, bool):
        raise ValueError(f"n 必须是整数: {n!r}")
    if isinstance(n, int):
        return n
    if isinstance(n, float) and n.is_integer():
        return int(n)
    raise ValueError(f"n 必须是整数: {n!r}")


def saturating_confidence(
    prior: float,
    n: int,
    tau: float = DEFAULT_TAU,
) -> float:
    """证据饱和公式：`1 - (1 - prior) * exp(-(n - 1) / tau)`。

    Args:
        prior: 边创建时的初始可信度，`0 <= prior <= 1`。
        n: 累计观测次数（含创建那次），`n >= 1`。
        tau: 时间常数，`tau > 0`。越小越快饱和。

    Returns:
        `[0, 1]` 内的可信度。性质：

        - `n == 1` 时**精确等于** `prior`（指数项恰好是 `exp(0) == 1.0`）
        - `prior < 1` 时随 `n` 严格单调递增
        - `prior < 1` 时永远 `< 1`；`prior == 1` 时恒为 `1`

    Raises:
        ValueError: 参数越界。**静默夹取会掩盖调用方的口径错误** ——
            比如把 `evidence_count` 直接传进来（存量边是 0），
            夹到 1 是碰巧对的，夹到别的就悄悄算错，所以这里要求
            调用方显式用 `observation_count()` 换算。
    """
    prior = float(prior)
    if not math.isfinite(prior) or not 0.0 <= prior <= 1.0:
        raise ValueError(f"prior 必须在 [0, 1] 内: {prior!r}")

    tau = float(tau)
    if not math.isfinite(tau) or tau <= 0.0:
        raise ValueError(f"tau 必须 > 0: {tau!r}")

    observations = _as_count(n)
    if observations < 1:
        raise ValueError(f"n 必须 >= 1（至少被观测一次）: {n!r}")

    # n == 1 必须**逐位**返回 prior，不能走浮点计算。
    # 反例（真实踩过）：prior=0.3 时 `1 - (1 - 0.3)` = 0.30000000000000004，
    # 差 1 ulp —— 迁移「confidence 不变」就变成了「变了 1 ulp」，
    # 真库上表现为 5 条 SAME_SENSE 里有 3 条 `confidence <> prior_confidence`。
    if observations == 1:
        return prior

    # prior == 1 的边已经在上界，任何 n 都只能是 1 —— 不参与衰减计算，
    # 否则 (1 - 1) * exp(...) = 0.0 之后还要跟浮点误差纠缠。
    if prior == 1.0:
        return 1.0

    remaining = (1.0 - prior) * math.exp(-(observations - 1) / tau)
    confidence = 1.0 - remaining
    # n 极大时 exp() 下溢为 0，这里会被钳在严格小于 1 的最大浮点上。
    return min(confidence, _MOST_BELOW_ONE)
