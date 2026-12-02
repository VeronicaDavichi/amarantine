"""spec 065 复核：`emotion_intensity=0.0` 不能被写成 None。

## Bug

```python
emotion_intensity=decision.emotion_intensity if emotion_intensity else None,
```

`0.0`（平静）是**合法情绪值**，但 `if emotion_intensity` 判它为假
→ 写成 `None` → Weaviate 不写这个字段。

**后果**：「没有情绪（0.0）」和「没有标注（None）」在数据里不可区分。
实测重灌后的 1794 张卡里 848 张是 None，无法判断它们平静还是打标失败
（抽样重打标证明**是失败**，20/20 都 > 0）。
"""

from __future__ import annotations

import inspect

import pytest


def test_remember_passes_zero_through() -> None:
    """源码里不许再出现「按真假决定是否写 emotion」的写法。"""
    from memory.services import remember as mod

    src = inspect.getsource(mod.remember_event)
    # 旧的错误写法
    assert "if emotion_intensity else None" not in src, (
        "0.0 会被当成 falsy 写成 None"
    )
    # 正确写法：按 None/0.0 区分（0.0 保留、None 保留）
    assert ("float(emotion_intensity) if emotion_intensity is not None "
            "else None") in src


def test_guard_decision_keeps_float() -> None:
    """`GuardDecision.emotion_intensity` 必须是 float，0.0 保持 0.0。"""
    from memory.core.guards import apply_directive_guards

    decision = apply_directive_guards(
        pinned=False,
        important=False,
        emotion_intensity=0.0,
        pinned_in_window=0,
        daily_max=10,
        explicit_important_floor=0.9,
        emotion_boost=0.1,
    )
    assert decision.emotion_intensity == 0.0
    assert isinstance(decision.emotion_intensity, float)


def test_card_keeps_zero_emotion() -> None:
    """EventCard 允许 0.0，且 `is not None` 的写入判断会保留它。"""
    from memory.models.event_card import EventCard

    field = EventCard.model_fields["emotion_intensity"]
    assert field.default is None
    # 0.0 通过校验（ge=0）
    card = EventCard.model_construct(emotion_intensity=0.0)
    assert card.emotion_intensity == 0.0
    assert card.emotion_intensity is not None, "0.0 不能被当成 None"


def test_weaviate_writes_zero() -> None:
    """Weaviate 写入判断是 `is not None` —— 0.0 会被写。"""
    from memory.services import weaviate_store

    src = inspect.getsource(weaviate_store.to_properties)
    assert "if card.emotion_intensity is not None:" in src


def test_importance_formula_uses_emotion() -> None:
    """importance = base + boost × emotion，0 情绪时就是 base（0.5）。"""
    from memory.core.guards import apply_directive_guards

    kw = dict(pinned=False, important=False, pinned_in_window=0,
              daily_max=10, explicit_important_floor=0.9,
              emotion_boost=0.1)
    calm = apply_directive_guards(emotion_intensity=0.0, **kw)
    hot = apply_directive_guards(emotion_intensity=0.8, **kw)
    assert hot.importance_boost == pytest.approx(0.08)
    assert calm.importance_boost == pytest.approx(0.0)
    assert hot.importance_boost > calm.importance_boost
