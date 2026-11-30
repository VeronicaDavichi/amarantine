"""spec 066：两个维度的分工。

## 核心断言

- `emotion_intensity` → `importance`（写入时的编码先验，影响检索排序）
- `attention` → 列表模式的主动呈现（「随口就能说」）
- 两者不混：`emotion` 不参与 event_id 哈希（所以可以安全写入卡）
"""

from __future__ import annotations

import inspect
from datetime import date


def test_emotion_not_in_event_id_hash() -> None:
    """emotion 不参与 event_id —— 这是它能进卡的前提。

    如果它参与哈希，LLM 每次判的分数不同 → id 变 → 幂等破掉
    （与 spec 056 的图片概括是同一个坑）。
    """
    from memory.core.event_id import make_event_id

    params = inspect.signature(make_event_id).parameters
    assert "emotion_intensity" not in params
    assert "importance" not in params


def test_list_mode_prefers_attention() -> None:
    """列表模式用 attention 而不是 importance（spec 066 的核心）。"""
    from memory.services import list_recall

    src = inspect.getsource(list_recall.score_row)
    assert "attention" in src, "score_row 必须支持 attention"
    # attention 给了就必须用，不能被 importance 盖住
    assert "if attention is not None" in src


def test_list_mode_falls_back_to_importance() -> None:
    """没配 attention 时退回 importance（不变差）。"""
    from memory.services import list_recall

    src = inspect.getsource(list_recall.score_row)
    assert "driver = float(row.get(\"importance\")" in src or \
        "driver = float(row.get('importance')" in src


def test_score_row_attention_dominates() -> None:
    """attention 高的卡分更高（同一时间、同一 importance）。"""
    from memory.services.list_recall import score_row

    today = date(2026, 11, 30)
    row = {"date_start": "2026-11-30T00:00:00Z", "importance": 0.5}
    low = score_row(row, today=today, attention=0.0)
    high = score_row(row, today=today, attention=1.0)
    assert high > low
    # attention=1 时权重是 1.0，attention=0 时是 0.5
    assert abs(high / low - 2.0) < 1e-9


def test_score_row_without_attention_uses_importance() -> None:
    from memory.services.list_recall import score_row

    today = date(2026, 11, 30)
    row = {"date_start": "2026-11-30T00:00:00Z", "importance": 1.0}
    with_imp = score_row(row, today=today, attention=None)
    with_att0 = score_row(row, today=today, attention=0.0)
    assert with_imp > with_att0, "attention=0 应该比 importance=1.0 低"


def test_emotion_batch_parses_array() -> None:
    """批量判情绪的数组解析要容错（模型可能包 ```json）。"""
    from memory.services.llm_labeler import _parse_float_array

    assert _parse_float_array("[0.1, 0.7]") == [0.1, 0.7]
    assert _parse_float_array("```json\n[0.2, 0.8]\n```") == [0.2, 0.8]
    assert _parse_float_array("结果如下：[0.3, 0.4]") == [0.3, 0.4]
    assert _parse_float_array("") == []
    assert _parse_float_array("没有数组") == []


def test_emotion_batch_empty_input() -> None:
    from memory.services.llm_labeler import label_emotions_batch

    assert label_emotions_batch([], None) == []
