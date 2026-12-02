"""spec 065 复核 ②：打标失败不再伪装成 0。

## 原来的问题

`label_emotions_batch` 任何失败都返回 `[0.0] * len(items)`。
于是「**平静**（真的 0）」和「**打标失败**（不知道）」在数据里完全一样。

实测后果：重灌 1794 张卡，848 张的 `emotion_intensity` 是 None，
`importance` 全钉在 0.5。抽样重打标证明**它们是失败，不是平静**
（20/20 都 > 0）。

## 新约定

| 返回 | 含义 |
|---|---|
| 长度 == 输入 | 成功（元素可能是 0.0，那是真的平静） |
| `[]` | **失败**（LLM 不可用/超时/条数不符） |

这与 `subordination` 的中性值原则一致：

> 判不出来时的中性值。**不是 0**：`subordination=0` 是一条断言……
> 失败时必须返回一个「我不知道」的值，而不是替用户断言一个层级。
"""

from __future__ import annotations

import inspect

import pytest

# **模块级导入**：conftest 的 autouse fixture 会把
# `llm_labeler.label_emotions_batch` patch 成返回 `[]`（避免测试调 LLM）。
# 在函数内 import 会拿到被 patch 的版本，测不到真实现。
from memory.services.llm_labeler import (  # noqa: E402
    label_emotions_batch as _ORIG_LABEL,
)


# ---------------------------------------------------------------- 失败信号


def test_failure_returns_empty_not_zeros() -> None:
    """**核心**：异常路径返回 `[]`，不是 `[0.0]*n`。

    注意：`EMOTION_LABEL_ENABLED=False`（主动关闭）**应当**返回全 0 ——
    那是「功能没开」，与「失败」不同。所以只检查 `except` 分支。
    """
    # 必须用**模块级原始引用** —— 函数内 llm_labeler.label_emotions_batch
    # 已被 conftest patch 成 lambda，getsource 只会拿到那行 lambda。
    src = inspect.getsource(_ORIG_LABEL)
    # 失败分支必须返回 []
    assert src.count("return []") >= 2, "失败分支应返回空列表"
    # `except` 块里不许出现「按 0 处理」
    for block in src.split("except")[1:]:
        head = block[:300]
        assert "return [0.0] * len(items)" not in head, (
            "except 分支又返回全 0 了 —— 会让「平静」和「失败」不可区分"
        )


def test_empty_input_returns_empty() -> None:
    assert _ORIG_LABEL([], None) == []


def test_disabled_returns_zeros_not_empty() -> None:
    """主动关闭 ≠ 失败：关闭时返回全 0（那是「功能没开」）。"""
    class S:
        EMOTION_LABEL_ENABLED = False

    got = _ORIG_LABEL(["a", "b"], S())
    assert got == [0.0, 0.0], "关闭应返回全 0（与失败区分）"


# ---------------------------------------------------------------- 调用方语义


def test_ingest_passes_none_on_failure() -> None:
    """ingest 在打标失败（`emotions` 短）时传 `None`，不是 0.0。"""
    from memory.services import raw_quote as mod

    src = inspect.getsource(mod)
    assert "emotions[idx] if idx < len(emotions) else None" in src


def test_remember_accepts_none() -> None:
    """`remember_event` 的 emotion 参数允许 None（未标注）。"""
    from memory.services.remember import remember_event

    sig = inspect.signature(remember_event)
    ann = sig.parameters["emotion_intensity"].annotation
    assert "None" in str(ann), f"类型应为 float | None，实际 {ann}"
    assert sig.parameters["emotion_intensity"].default is None


def test_remember_distinguishes_zero_from_none() -> None:
    """卡片字段：0.0 保留 0.0，None 保留 None —— 两个方向都不能串。"""
    from memory.services import remember as mod

    src = inspect.getsource(mod.remember_event)
    assert "float(emotion_intensity) if emotion_intensity is not None else None" in src
    # 旧的错误写法
    assert "if emotion_intensity else None" not in src


def test_guards_receive_float_for_importance() -> None:
    """guards 需要数值算加成；None 按 0 加成，但不改卡片字段。"""
    from memory.services import remember as mod

    src = inspect.getsource(mod.remember_event)
    assert "float(emotion_intensity or 0.0)" in src


# ---------------------------------------------------------------- 端到端


def test_zero_emotion_yields_base_importance() -> None:
    """0 情绪 → importance 就是 base（不加成）；高情绪 → 更高。"""
    from memory.core.guards import apply_directive_guards

    kw = dict(pinned=False, important=False, pinned_in_window=0,
              daily_max=10, explicit_important_floor=0.9, emotion_boost=0.1)
    calm = apply_directive_guards(emotion_intensity=0.0, **kw)
    hot = apply_directive_guards(emotion_intensity=0.75, **kw)
    assert calm.importance_boost == pytest.approx(0.0)
    assert hot.importance_boost == pytest.approx(0.075)
